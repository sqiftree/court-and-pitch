"""Frozen, idempotent storage for forecast results.

``ForecastStore.freeze`` writes a single forecast snapshot to SQLite.
Calling it again with the same snapshot adds no rows and changes no
existing rows. Rows that are already stored are protected by SQLite
triggers, so ``UPDATE`` and ``DELETE`` fail at the database level, not
just in the Python layer.

``freeze`` also enforces time ordering. A snapshot may only be frozen
before the first kickoff; freezing after kickoff is a *replay*, flagged
with ``replay = 1`` on the run row and allowed only for ``synthetic``
data. A snapshot in ``real`` mode that is frozen late is rejected, and an
``as_of`` later than the freeze time is rejected too.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

from courtpitch.forecast import MODE_SYNTHETIC, Forecast, iso_utc
from courtpitch.schedule import import_schedule, schedule_at


class StoreError(RuntimeError):
    """Raised when a snapshot cannot be frozen without breaking immutability."""


@dataclass(frozen=True)
class FreezeResult:
    inserted: int
    skipped: int
    prediction_ids: List[str]
    replay: bool = False
    schedule_revisions: Mapping[str, int] = field(default_factory=dict)
    schedule_imported: Optional[int] = None


SCHEMA = """
CREATE TABLE IF NOT EXISTS forecast_runs (
    snapshot_hash TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    as_of TEXT NOT NULL,
    alpha REAL NOT NULL,
    window_value INTEGER,
    payload TEXT NOT NULL,
    frozen_at TEXT NOT NULL,
    replay INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS predictions (
    prediction_id TEXT PRIMARY KEY,
    snapshot_hash TEXT NOT NULL REFERENCES forecast_runs(snapshot_hash),
    fixture_id TEXT NOT NULL,
    kickoff TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    probs TEXT NOT NULL,
    history_size INTEGER NOT NULL,
    frozen_at TEXT NOT NULL,
    fixture_revision INTEGER
);

CREATE INDEX IF NOT EXISTS predictions_snapshot_idx
    ON predictions(snapshot_hash);

CREATE TRIGGER IF NOT EXISTS forecast_runs_no_update
BEFORE UPDATE ON forecast_runs
BEGIN
    SELECT RAISE(ABORT, 'forecast runs are immutable');
END;

CREATE TRIGGER IF NOT EXISTS forecast_runs_no_delete
BEFORE DELETE ON forecast_runs
BEGIN
    SELECT RAISE(ABORT, 'forecast runs are immutable');
END;

CREATE TRIGGER IF NOT EXISTS predictions_no_update
BEFORE UPDATE ON predictions
BEGIN
    SELECT RAISE(ABORT, 'frozen predictions are immutable');
END;

CREATE TRIGGER IF NOT EXISTS predictions_no_delete
BEFORE DELETE ON predictions
BEGIN
    SELECT RAISE(ABORT, 'frozen predictions are immutable');
END;
"""


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _instant(value: Union[str, datetime], label: str) -> datetime:
    """Read one instant and normalize it to UTC; reject values without an offset."""

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            raise StoreError(f"{label} is not ISO 8601: {value!r}")
    else:
        raise StoreError(f"{label} must be an ISO 8601 timestamp with an offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise StoreError(f"{label} must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def _freeze_order(forecast: Forecast, frozen_at: datetime) -> bool:
    """Validate time ordering and return the ``replay`` flag."""

    if forecast.as_of > frozen_at:
        raise StoreError(
            "as_of {} is later than the freeze time {}; the cutoff must not "
            "lie in the future of the freeze".format(
                iso_utc(forecast.as_of), iso_utc(frozen_at)
            )
        )

    if not forecast.items:
        return False

    earliest = min(item.kickoff for item in forecast.items)
    if frozen_at < earliest:
        return False

    if forecast.mode != MODE_SYNTHETIC:
        raise StoreError(
            "replay rejected: mode {!r} was frozen at {} at or after the first kickoff "
            "{}; only synthetic data may be replayed".format(
                forecast.mode, iso_utc(frozen_at), iso_utc(earliest)
            )
        )
    return True


def _linked_revisions(
    connection: sqlite3.Connection, forecast: Forecast
) -> Dict[str, int]:
    """Resolve the schedule revision visible at ``as_of`` for every prediction.

    The cutoff lookup is what keeps later revisions out: a revision whose
    ``first_seen_at`` is after the forecast cutoff is stored but never linked.
    Resolving the kickoff as well ties the link to the exact schedule state the
    forecast used, so a silently moved fixture cannot inherit an old link.
    """

    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'synthetic_schedule'"
    ).fetchone()
    if exists is None:
        raise StoreError(
            "link_schedule requires an imported schedule ledger; import the "
            "schedule feed into the same database first"
        )

    links: Dict[str, int] = {}
    for item in forecast.items:
        revision = schedule_at(connection, item.fixture_id, forecast.as_of)
        if revision is None:
            raise StoreError(
                "{}: no schedule revision was known at {}; import the schedule "
                "feed before linking".format(item.fixture_id, iso_utc(forecast.as_of))
            )
        if revision["status"] != "scheduled" or revision["kickoff"] is None:
            raise StoreError(
                "{}: schedule revision {} was {} at {}; a prediction cannot link "
                "to a fixture without a confirmed kickoff".format(
                    item.fixture_id,
                    revision["revision"],
                    revision["status"],
                    iso_utc(forecast.as_of),
                )
            )
        linked_kickoff = _instant(revision["kickoff"], "schedule kickoff")
        if linked_kickoff != item.kickoff:
            raise StoreError(
                "{}: schedule revision {} kicks off at {} but the forecast says "
                "{}; link the prediction to the revision it actually used".format(
                    item.fixture_id,
                    revision["revision"],
                    iso_utc(linked_kickoff),
                    iso_utc(item.kickoff),
                )
            )
        links[item.fixture_id] = revision["revision"]
    return links


class ForecastStore:
    """Short-lived SQLite connection for forecast results."""

    def __init__(self, path: Union[str, Path]):
        self.path = Path(path)
        self._connection: Optional[sqlite3.Connection] = None

    def __enter__(self) -> "ForecastStore":
        if self.path.parent != Path(""):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(forecast_runs)")
        }
        if "replay" not in columns:
            connection.execute(
                "ALTER TABLE forecast_runs ADD COLUMN replay INTEGER NOT NULL DEFAULT 0"
            )
        prediction_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(predictions)")
        }
        if "fixture_revision" not in prediction_columns:
            # Databases written before schedule links keep their rows; the new
            # column stays NULL and old predictions are never relinked.
            connection.execute(
                "ALTER TABLE predictions ADD COLUMN fixture_revision INTEGER"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS predictions_fixture_idx "
            "ON predictions(fixture_id, fixture_revision)"
        )
        self._connection = connection
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        return False

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise StoreError("ForecastStore must be used inside a with block")
        return self._connection

    def freeze(
        self,
        forecast: Forecast,
        *,
        frozen_at: Optional[Union[str, datetime]] = None,
        link_schedule: bool = False,
        schedule_records: Optional[List[Mapping[str, Any]]] = None,
    ) -> FreezeResult:
        """Store the snapshot atomically and idempotently.

        ``frozen_at`` defaults to the UTC wall clock. Tests can inject that
        value, but it is still validated against ``as_of`` and the first
        kickoff, so a replay cannot pass itself off as an on-time forecast.

        With ``link_schedule = True`` every prediction is joined to the newest
        schedule revision that was known at ``as_of``. The join fails closed
        when the ledger is missing, the fixture has no revision at the cutoff,
        the revision is postponed, or its kickoff differs from the predicted
        one. Predictions frozen without a link stay unlinked; frozen rows are
        never updated later.
        """

        if not isinstance(forecast, Forecast):
            raise StoreError("freeze requires a Forecast object")

        link_schedule = link_schedule or schedule_records is not None
        if link_schedule and forecast.mode != MODE_SYNTHETIC:
            raise StoreError("real forecasts cannot use the synthetic schedule")

        connection = self.connection
        payload = _canonical(forecast.to_payload())
        inserted = 0
        skipped = 0
        prediction_ids: List[str] = []
        schedule_revisions: Dict[str, int] = {}

        connection.execute("BEGIN IMMEDIATE")
        try:
            frozen = _now() if frozen_at is None else _instant(frozen_at, "frozen_at")
            replay = _freeze_order(forecast, frozen)
            frozen_at = iso_utc(frozen)
            imported = None
            if schedule_records is not None:
                try:
                    imported = import_schedule(connection, schedule_records)
                except ValueError as error:
                    raise StoreError(str(error)) from error
            if link_schedule:
                schedule_revisions = _linked_revisions(connection, forecast)
            run = connection.execute(
                "SELECT payload, replay FROM forecast_runs WHERE snapshot_hash = ?",
                (forecast.snapshot_hash,),
            ).fetchone()
            if run is not None:
                if run["payload"] != payload:
                    raise StoreError(
                        "the same snapshot_hash has different content (immutable)"
                    )
                stored_replay = bool(run["replay"])
                if stored_replay and not replay:
                    raise StoreError(
                        "snapshot was already frozen as a replay; the replay flag "
                        "cannot be downgraded"
                    )
                # The stored status wins: the first freeze determines its origin.
                replay = stored_replay
            else:
                connection.execute(
                    "INSERT INTO forecast_runs "
                    "(snapshot_hash, mode, as_of, alpha, window_value, payload, "
                    "frozen_at, replay) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        forecast.snapshot_hash,
                        forecast.mode,
                        iso_utc(forecast.as_of),
                        forecast.alpha,
                        forecast.window,
                        payload,
                        frozen_at,
                        1 if replay else 0,
                    ),
                )

            for item in forecast.items:
                existing = connection.execute(
                    "SELECT * FROM predictions WHERE prediction_id = ?",
                    (item.prediction_id,),
                ).fetchone()
                if existing is not None:
                    same = (
                        existing["snapshot_hash"] == forecast.snapshot_hash
                        and existing["fixture_id"] == item.fixture_id
                        and existing["kickoff"] == iso_utc(item.kickoff)
                        and existing["home"] == item.home
                        and existing["away"] == item.away
                        and existing["probs"] == _canonical(dict(item.probs))
                        and existing["history_size"] == item.history_size
                    )
                    if not same:
                        raise StoreError(
                            f"{item.prediction_id}: prediction is already frozen with "
                            "different content (immutable)"
                        )
                    if existing["fixture_revision"] != schedule_revisions.get(item.fixture_id):
                        raise StoreError(
                            f"{item.prediction_id}: prediction is already frozen with a "
                            "different schedule link (immutable); freeze a corrected "
                            "forecast under a new cutoff instead"
                        )
                    skipped += 1
                else:
                    connection.execute(
                        "INSERT INTO predictions "
                        "(prediction_id, snapshot_hash, fixture_id, kickoff, home, away, "
                        "probs, history_size, frozen_at, fixture_revision) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            item.prediction_id,
                            forecast.snapshot_hash,
                            item.fixture_id,
                            iso_utc(item.kickoff),
                            item.home,
                            item.away,
                            _canonical(dict(item.probs)),
                            item.history_size,
                            frozen_at,
                            schedule_revisions.get(item.fixture_id),
                        ),
                    )
                    inserted += 1
                prediction_ids.append(item.prediction_id)

            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

        return FreezeResult(
            inserted=inserted,
            skipped=skipped,
            prediction_ids=prediction_ids,
            replay=replay,
            schedule_revisions=schedule_revisions,
            schedule_imported=imported,
        )

    def load_prediction(self, prediction_id: str) -> Optional[Dict[str, Any]]:
        row = self.connection.execute(
            "SELECT p.*, r.mode AS mode, r.as_of AS as_of, r.replay AS replay "
            "FROM predictions AS p "
            "JOIN forecast_runs AS r ON r.snapshot_hash = p.snapshot_hash "
            "WHERE p.prediction_id = ?",
            (prediction_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "prediction_key": row["prediction_id"],
            "prediction_id": row["prediction_id"],
            "snapshot_hash": row["snapshot_hash"],
            "fixture_id": row["fixture_id"],
            "kickoff": row["kickoff"],
            "home": row["home"],
            "away": row["away"],
            "probs": json.loads(row["probs"]),
            "history_size": row["history_size"],
            "fixture_revision": row["fixture_revision"],
            "mode": row["mode"],
            "as_of": row["as_of"],
            "replay": bool(row["replay"]),
            "frozen_at": row["frozen_at"],
        }

    def load_run(self, snapshot_hash: str) -> Optional[Dict[str, Any]]:
        row = self.connection.execute(
            "SELECT * FROM forecast_runs WHERE snapshot_hash = ?",
            (snapshot_hash,),
        ).fetchone()
        if row is None:
            return None
        return {
            "snapshot_hash": row["snapshot_hash"],
            "mode": row["mode"],
            "as_of": row["as_of"],
            "alpha": row["alpha"],
            "window": row["window_value"],
            "payload": json.loads(row["payload"]),
            "replay": bool(row["replay"]),
            "frozen_at": row["frozen_at"],
        }
