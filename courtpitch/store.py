"""Penyimpanan hasil prakiraan yang beku dan idempoten.

``ForecastStore.freeze`` menulis satu snapshot prakiraan ke SQLite. Memanggil
fungsi itu lagi dengan snapshot yang sama tidak menambah baris dan tidak
mengubah isi baris lama. Baris yang sudah masuk dilindungi trigger SQLite,
sehingga ``UPDATE`` dan ``DELETE`` gagal di level basis data, bukan hanya di
lapisan Python.

Selain itu ``freeze`` menjaga urutan waktu. Snapshot hanya sah dibekukan
sebelum kickoff pertama; pembekuan setelah kickoff adalah *replay*, ditandai
``replay = 1`` pada baris run dan hanya diizinkan untuk data ``synthetic``.
Snapshot dengan mode ``real`` yang dibekukan terlambat ditolak, dan ``as_of``
yang lebih baru daripada waktu bekukan juga ditolak.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from courtpitch.forecast import MODE_SYNTHETIC, Forecast, iso_utc


class StoreError(RuntimeError):
    """Snapshot tidak dapat dibekukan tanpa melanggar imutabilitas."""


@dataclass(frozen=True)
class FreezeResult:
    inserted: int
    skipped: int
    prediction_ids: List[str]
    replay: bool = False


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
    frozen_at TEXT NOT NULL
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
    """Baca satu instan dan normalkan ke UTC; tolak nilai tanpa offset."""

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
    """Validasi urutan waktu dan kembalikan tanda ``replay``."""

    if forecast.as_of > frozen_at:
        raise StoreError(
            "as_of {} lebih baru daripada waktu bekukan {}; cutoff tidak boleh "
            "berada di masa depan pembekuan".format(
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
            "replay ditolak: mode {!r} dibekukan pada {} saat atau setelah kickoff pertama "
            "{}; hanya data synthetic yang boleh di-replay".format(
                forecast.mode, iso_utc(frozen_at), iso_utc(earliest)
            )
        )
    return True


class ForecastStore:
    """Koneksi SQLite berumur pendek untuk hasil prakiraan."""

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
            raise StoreError("ForecastStore harus dipakai di dalam blok with")
        return self._connection

    def freeze(
        self,
        forecast: Forecast,
        *,
        frozen_at: Optional[Union[str, datetime]] = None,
    ) -> FreezeResult:
        """Simpan snapshot secara atomik dan idempoten.

        ``frozen_at`` default adalah jam dinding UTC. Nilai itu dapat diinjeksi
        pada pengujian, tetapi tetap divalidasi terhadap ``as_of`` dan kickoff
        pertama supaya replay tidak menyamar sebagai prakiraan tepat waktu.
        """

        if not isinstance(forecast, Forecast):
            raise StoreError("freeze membutuhkan objek Forecast")

        connection = self.connection
        payload = _canonical(forecast.to_payload())
        inserted = 0
        skipped = 0
        prediction_ids: List[str] = []

        connection.execute("BEGIN IMMEDIATE")
        try:
            frozen = _now() if frozen_at is None else _instant(frozen_at, "frozen_at")
            replay = _freeze_order(forecast, frozen)
            frozen_at = iso_utc(frozen)
            run = connection.execute(
                "SELECT payload, replay FROM forecast_runs WHERE snapshot_hash = ?",
                (forecast.snapshot_hash,),
            ).fetchone()
            if run is not None:
                if run["payload"] != payload:
                    raise StoreError(
                        "snapshot_hash yang sama memiliki isi berbeda (immutable)"
                    )
                stored_replay = bool(run["replay"])
                if stored_replay and not replay:
                    raise StoreError(
                        "snapshot sudah dibekukan sebagai replay; status replay "
                        "tidak boleh diturunkan"
                    )
                # Status tersimpan yang menang: freeze pertama menentukan asalnya.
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
                            f"{item.prediction_id}: prediksi sudah dibekukan dengan "
                            "isi berbeda (immutable)"
                        )
                    skipped += 1
                else:
                    connection.execute(
                        "INSERT INTO predictions "
                        "(prediction_id, snapshot_hash, fixture_id, kickoff, home, away, "
                        "probs, history_size, frozen_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
