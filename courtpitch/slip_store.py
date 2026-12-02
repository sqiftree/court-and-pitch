"""Immutable SQLite ledger for frozen synthetic parlay slips.

Persists reviewed 1X2 draft slips transactionally with SQLite immutability
triggers (rejecting UPDATE and DELETE at the database layer), explicit UTC
clock validation, pre-kickoff cutoff checks, replay labeling for retrospective
reconstructions, and exact decimal quote strings.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from courtpitch.forecast import MODE_SYNTHETIC, iso_utc
from courtpitch.parlay import (
    DEFAULT_RULE_VERSION,
    DraftQuoteDriftError,
    FixtureOption,
    FrozenSlip,
    FrozenSlipLeg,
    ParlaySlip,
    QuoteChange,
    compute_slip_id,
    exact_decimal_quote,
    format_decimal_quote,
)
from courtpitch.schedule import schedule_at


class SlipStoreError(RuntimeError):
    """Raised when a slip cannot be frozen or read without violating ledger rules."""


@dataclass(frozen=True)
class SlipFreezeResult:
    slip: FrozenSlip
    inserted: bool
    skipped: bool


SLIP_SCHEMA = """
CREATE TABLE IF NOT EXISTS frozen_slips (
    slip_id TEXT PRIMARY KEY,
    cutoff TEXT NOT NULL,
    frozen_at TEXT NOT NULL,
    replay INTEGER NOT NULL,
    mode TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    combined_quote_exact TEXT,
    combined_quote_display TEXT,
    joint_probability REAL,
    joint_probability_status TEXT NOT NULL,
    joint_probability_bounds TEXT,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS frozen_slip_legs (
    slip_id TEXT NOT NULL REFERENCES frozen_slips(slip_id),
    leg_index INTEGER NOT NULL,
    fixture_id TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    kickoff TEXT NOT NULL,
    market TEXT NOT NULL,
    outcome TEXT NOT NULL,
    pick_label TEXT NOT NULL,
    prediction_id TEXT NOT NULL,
    fixture_revision INTEGER,
    model_probability REAL NOT NULL,
    quote_exact TEXT,
    quote_display TEXT,
    quote_version TEXT,
    quote_source TEXT,
    quote_observed_at TEXT,
    market_rule TEXT,
    PRIMARY KEY (slip_id, leg_index),
    UNIQUE (slip_id, fixture_id)
);

CREATE INDEX IF NOT EXISTS frozen_slip_legs_fixture_idx
    ON frozen_slip_legs(fixture_id);

CREATE TRIGGER IF NOT EXISTS frozen_slips_no_update
BEFORE UPDATE ON frozen_slips
BEGIN
    SELECT RAISE(ABORT, 'frozen slips are immutable');
END;

CREATE TRIGGER IF NOT EXISTS frozen_slips_no_delete
BEFORE DELETE ON frozen_slips
BEGIN
    SELECT RAISE(ABORT, 'frozen slips are immutable');
END;

CREATE TRIGGER IF NOT EXISTS frozen_slip_legs_no_update
BEFORE UPDATE ON frozen_slip_legs
BEGIN
    SELECT RAISE(ABORT, 'frozen slip legs are immutable');
END;

CREATE TRIGGER IF NOT EXISTS frozen_slip_legs_no_delete
BEFORE DELETE ON frozen_slip_legs
BEGIN
    SELECT RAISE(ABORT, 'frozen slip legs are immutable');
END;
"""


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _instant(value: Union[str, datetime], label: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError as error:
            raise SlipStoreError(f"{label} is not valid ISO 8601: {value!r}") from error
    else:
        raise SlipStoreError(f"{label} must be an ISO 8601 timestamp with an explicit UTC offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SlipStoreError(f"{label} must include an explicit UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def _check_draft_quote_drift(
    slip: ParlaySlip,
    current_options: Optional[Union[Mapping[str, FixtureOption], Iterable[FixtureOption]]],
) -> None:
    if slip.pending_quote_changes:
        raise DraftQuoteDriftError(slip.pending_quote_changes)
    if not slip.is_reviewed:
        raise SlipStoreError("slip must be explicitly reviewed before freezing")
    if current_options is None:
        return

    if isinstance(current_options, Mapping):
        by_id = dict(current_options)
    else:
        by_id = {option.fixture_id: option for option in current_options}

    changes: List[QuoteChange] = []
    for leg in slip.legs:
        option = by_id.get(leg.fixture_id)
        if option is None:
            continue
        new_quote = option.quotes.get(leg.outcome)
        old_exact = (
            exact_decimal_quote(leg.quote.decimal_quote)
            if leg.quote is not None and leg.quote.decimal_quote is not None
            else None
        )
        new_exact = (
            exact_decimal_quote(new_quote.decimal_quote)
            if new_quote is not None and new_quote.decimal_quote is not None
            else None
        )
        old_version = leg.quote.quote_version if leg.quote is not None else None
        new_version = new_quote.quote_version if new_quote is not None else None
        if old_exact != new_exact or old_version != new_version:
            changes.append(
                QuoteChange(
                    fixture_id=leg.fixture_id,
                    outcome=leg.outcome,
                    old_quote=old_exact,
                    new_quote=new_exact,
                    old_quote_version=old_version,
                    new_quote_version=new_version,
                )
            )
    if changes:
        raise DraftQuoteDriftError(tuple(changes))


class SlipStore:
    """Short-lived SQLite connection for immutable frozen slips."""

    def __init__(self, path: Union[str, Path]) -> None:
        self.path = Path(path)
        self._connection: Optional[sqlite3.Connection] = None

    def __enter__(self) -> "SlipStore":
        if self.path.parent != Path(""):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SLIP_SCHEMA)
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
            raise SlipStoreError("SlipStore must be used inside a with block")
        return self._connection

    def _has_table(self, name: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def freeze_slip(
        self,
        slip: ParlaySlip,
        *,
        cutoff: Union[str, datetime],
        frozen_at: Union[str, datetime],
        rule_version: str = DEFAULT_RULE_VERSION,
        mode: Optional[str] = None,
        snapshot_hash: Optional[str] = None,
        current_options: Optional[Union[Mapping[str, FixtureOption], Iterable[FixtureOption]]] = None,
    ) -> SlipFreezeResult:
        """Validate and persist a reviewed draft slip transactionally."""

        if not isinstance(slip, ParlaySlip):
            raise SlipStoreError("freeze_slip requires a ParlaySlip instance")
        if slip.leg_count == 0:
            raise SlipStoreError("cannot freeze an empty slip")
        if not isinstance(rule_version, str) or not rule_version.strip():
            raise SlipStoreError("rule_version must be a non-empty string")

        _check_draft_quote_drift(slip, current_options)

        cutoff_dt = _instant(cutoff, "cutoff")
        frozen_dt = _instant(frozen_at, "frozen_at")
        cutoff_iso = iso_utc(cutoff_dt)
        frozen_iso = iso_utc(frozen_dt)

        if cutoff_dt > frozen_dt:
            raise SlipStoreError(
                f"cutoff {cutoff_iso} is later than frozen_at {frozen_iso}"
            )

        modes = {leg.mode for leg in slip.legs}
        resolved_mode = mode or (next(iter(modes)) if len(modes) == 1 else "")
        if not resolved_mode or (mode is None and len(modes) > 1):
            raise SlipStoreError("all slip legs must share a single mode")
        if resolved_mode != MODE_SYNTHETIC:
            raise SlipStoreError("only synthetic mode slips are supported in this simulator")

        hashes = {leg.snapshot_hash for leg in slip.legs if leg.snapshot_hash}
        resolved_hash = snapshot_hash or (next(iter(hashes)) if len(hashes) == 1 else "")
        if not resolved_hash or (snapshot_hash is None and len(hashes) > 1):
            raise SlipStoreError("all slip legs must share a single snapshot_hash")

        kickoffs = [_instant(leg.kickoff, f"{leg.fixture_id}.kickoff") for leg in slip.legs]
        earliest_kickoff = min(kickoffs)
        if cutoff_dt >= earliest_kickoff:
            raise SlipStoreError(
                f"cutoff {cutoff_iso} must precede earliest kickoff {iso_utc(earliest_kickoff)}"
            )

        replay = frozen_dt >= earliest_kickoff

        connection = self.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            has_schedule = self._has_table("synthetic_schedule")
            has_runs = self._has_table("forecast_runs")
            if has_runs:
                run_row = connection.execute(
                    "SELECT replay FROM forecast_runs WHERE snapshot_hash = ?",
                    (resolved_hash,),
                ).fetchone()
                if run_row is not None and bool(run_row["replay"]):
                    replay = True

            frozen_legs: List[FrozenSlipLeg] = []
            exact_product = Decimal("1")
            any_missing_quote = False

            for leg in slip.legs:
                leg_kickoff = _instant(leg.kickoff, f"{leg.fixture_id}.kickoff")
                if leg.as_of is not None:
                    leg_as_of = _instant(leg.as_of, f"{leg.fixture_id}.as_of")
                    if leg_as_of > cutoff_dt:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: prediction cutoff {iso_utc(leg_as_of)} "
                            f"is after slip cutoff {cutoff_iso}"
                        )

                fixture_revision = leg.schedule_revision
                if has_schedule:
                    sched = schedule_at(connection, leg.fixture_id, cutoff_dt)
                    if sched is None:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: no schedule revision visible at cutoff {cutoff_iso}"
                        )
                    if sched["status"] != "scheduled" or sched["kickoff"] is None:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: schedule revision {sched['revision']} "
                            f"was {sched['status']} at cutoff {cutoff_iso}"
                        )
                    sched_kickoff = _instant(sched["kickoff"], f"{leg.fixture_id}.schedule.kickoff")
                    if sched_kickoff != leg_kickoff:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: schedule revision {sched['revision']} kickoff "
                            f"{iso_utc(sched_kickoff)} differs from leg kickoff {iso_utc(leg_kickoff)}"
                        )
                    if fixture_revision is not None and fixture_revision != sched["revision"]:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: leg revision {fixture_revision} disagrees with "
                            f"schedule revision {sched['revision']} visible at cutoff {cutoff_iso}"
                        )
                    fixture_revision = sched["revision"]

                if leg.quote is not None:
                    quote_obs = _instant(leg.quote.observed_at, f"{leg.fixture_id}.quote.observed_at")
                    if quote_obs > cutoff_dt:
                        raise SlipStoreError(
                            f"{leg.fixture_id}: quote observed at {iso_utc(quote_obs)} "
                            f"is after slip cutoff {cutoff_iso}"
                        )

                if leg.quote is None or leg.quote.decimal_quote is None:
                    any_missing_quote = True
                    q_exact = None
                    q_display = None
                else:
                    exact_product *= leg.quote.decimal_quote
                    q_exact = exact_decimal_quote(leg.quote.decimal_quote)
                    q_display = format_decimal_quote(leg.quote.decimal_quote)

                frozen_legs.append(
                    FrozenSlipLeg(
                        fixture_id=leg.fixture_id,
                        home=leg.home,
                        away=leg.away,
                        kickoff=iso_utc(leg_kickoff),
                        market=leg.market,
                        outcome=leg.outcome,
                        pick_label=leg.pick_label,
                        prediction_id=leg.prediction_id,
                        fixture_revision=fixture_revision,
                        model_probability=leg.model_probability,
                        quote_exact=q_exact,
                        quote_display=q_display,
                        quote_version=leg.quote.quote_version if leg.quote is not None else None,
                        quote_source=leg.quote.source if leg.quote is not None else None,
                        quote_observed_at=leg.quote.observed_at if leg.quote is not None else None,
                        market_rule=leg.quote.market_rule if leg.quote is not None else None,
                    )
                )

            combined_exact = None if any_missing_quote else exact_decimal_quote(exact_product)
            combined_display = None if any_missing_quote else format_decimal_quote(exact_product)

            if len(frozen_legs) == 1:
                joint_prob: Optional[float] = frozen_legs[0].model_probability
                joint_status = "single_marginal"
                joint_bounds = None
            else:
                probs = [item.model_probability for item in frozen_legs]
                joint_prob = None
                joint_status = "not_estimable"
                joint_bounds = (
                    max(0.0, sum(probs) - (len(probs) - 1)),
                    min(probs),
                )

            slip_id = compute_slip_id(
                cutoff=cutoff_iso,
                mode=resolved_mode,
                rule_version=rule_version,
                snapshot_hash=resolved_hash,
                legs=frozen_legs,
            )

            frozen_slip = FrozenSlip(
                slip_id=slip_id,
                cutoff=cutoff_iso,
                frozen_at=frozen_iso,
                replay=replay,
                mode=resolved_mode,
                rule_version=rule_version,
                snapshot_hash=resolved_hash,
                legs=tuple(frozen_legs),
                combined_quote_exact=combined_exact,
                combined_quote_display=combined_display,
                joint_probability=joint_prob,
                joint_probability_status=joint_status,
                joint_probability_bounds=joint_bounds,
            )

            # Canonical content without wall-clock frozen_at/replay so idempotent
            # retries check exact immutable inputs while replay downgrade is guarded.
            content_payload = _canonical(
                {
                    "cutoff": frozen_slip.cutoff,
                    "mode": frozen_slip.mode,
                    "rule_version": frozen_slip.rule_version,
                    "snapshot_hash": frozen_slip.snapshot_hash,
                    "combined_quote_exact": frozen_slip.combined_quote_exact,
                    "combined_quote_display": frozen_slip.combined_quote_display,
                    "joint_probability": frozen_slip.joint_probability,
                    "joint_probability_status": frozen_slip.joint_probability_status,
                    "joint_probability_bounds": (
                        list(frozen_slip.joint_probability_bounds)
                        if frozen_slip.joint_probability_bounds is not None
                        else None
                    ),
                    "legs": [leg.to_payload() for leg in frozen_slip.legs],
                }
            )

            existing = connection.execute(
                "SELECT payload, replay, frozen_at FROM frozen_slips WHERE slip_id = ?",
                (slip_id,),
            ).fetchone()
            if existing is not None:
                if existing["payload"] != content_payload:
                    raise SlipStoreError(
                        f"{slip_id}: slip is already frozen with different content (immutable)"
                    )
                stored_replay = bool(existing["replay"])
                if stored_replay and not replay:
                    raise SlipStoreError(
                        f"{slip_id}: slip was already frozen as a replay and cannot be downgraded"
                    )
                loaded_existing = self._load_slip_in_tx(slip_id)
                assert loaded_existing is not None
                connection.execute("COMMIT")
                return SlipFreezeResult(
                    slip=loaded_existing,
                    inserted=False,
                    skipped=True,
                )

            connection.execute(
                "INSERT INTO frozen_slips ("
                "slip_id, cutoff, frozen_at, replay, mode, rule_version, snapshot_hash, "
                "combined_quote_exact, combined_quote_display, joint_probability, "
                "joint_probability_status, joint_probability_bounds, payload"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    frozen_slip.slip_id,
                    frozen_slip.cutoff,
                    frozen_slip.frozen_at,
                    1 if frozen_slip.replay else 0,
                    frozen_slip.mode,
                    frozen_slip.rule_version,
                    frozen_slip.snapshot_hash,
                    frozen_slip.combined_quote_exact,
                    frozen_slip.combined_quote_display,
                    frozen_slip.joint_probability,
                    frozen_slip.joint_probability_status,
                    _canonical(list(frozen_slip.joint_probability_bounds))
                    if frozen_slip.joint_probability_bounds is not None
                    else None,
                    content_payload,
                ),
            )

            for index, leg in enumerate(frozen_slip.legs):
                connection.execute(
                    "INSERT INTO frozen_slip_legs ("
                    "slip_id, leg_index, fixture_id, home, away, kickoff, market, outcome, "
                    "pick_label, prediction_id, fixture_revision, model_probability, "
                    "quote_exact, quote_display, quote_version, quote_source, "
                    "quote_observed_at, market_rule"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        frozen_slip.slip_id,
                        index,
                        leg.fixture_id,
                        leg.home,
                        leg.away,
                        leg.kickoff,
                        leg.market,
                        leg.outcome,
                        leg.pick_label,
                        leg.prediction_id,
                        leg.fixture_revision,
                        leg.model_probability,
                        leg.quote_exact,
                        leg.quote_display,
                        leg.quote_version,
                        leg.quote_source,
                        leg.quote_observed_at,
                        leg.market_rule,
                    ),
                )

            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

        return SlipFreezeResult(slip=frozen_slip, inserted=True, skipped=False)

    def _load_slip_in_tx(self, slip_id: str) -> Optional[FrozenSlip]:
        row = self.connection.execute(
            "SELECT * FROM frozen_slips WHERE slip_id = ?",
            (slip_id,),
        ).fetchone()
        if row is None:
            return None
        leg_rows = self.connection.execute(
            "SELECT * FROM frozen_slip_legs WHERE slip_id = ? ORDER BY leg_index",
            (slip_id,),
        ).fetchall()
        legs = tuple(
            FrozenSlipLeg(
                fixture_id=leg["fixture_id"],
                home=leg["home"],
                away=leg["away"],
                kickoff=leg["kickoff"],
                market=leg["market"],
                outcome=leg["outcome"],
                pick_label=leg["pick_label"],
                prediction_id=leg["prediction_id"],
                fixture_revision=leg["fixture_revision"],
                model_probability=leg["model_probability"],
                quote_exact=leg["quote_exact"],
                quote_display=leg["quote_display"],
                quote_version=leg["quote_version"],
                quote_source=leg["quote_source"],
                quote_observed_at=leg["quote_observed_at"],
                market_rule=leg["market_rule"],
            )
            for leg in leg_rows
        )
        raw_bounds = row["joint_probability_bounds"]
        bounds = tuple(json.loads(raw_bounds)) if raw_bounds is not None else None
        return FrozenSlip(
            slip_id=row["slip_id"],
            cutoff=row["cutoff"],
            frozen_at=row["frozen_at"],
            replay=bool(row["replay"]),
            mode=row["mode"],
            rule_version=row["rule_version"],
            snapshot_hash=row["snapshot_hash"],
            legs=legs,
            combined_quote_exact=row["combined_quote_exact"],
            combined_quote_display=row["combined_quote_display"],
            joint_probability=row["joint_probability"],
            joint_probability_status=row["joint_probability_status"],
            joint_probability_bounds=bounds,
        )

    def load_slip(self, slip_id: str) -> Optional[FrozenSlip]:
        """Load one frozen slip and its immutable legs by slip ID."""

        return self._load_slip_in_tx(slip_id)

    def list_slips(self) -> List[FrozenSlip]:
        """Return all frozen slips ordered by freeze time and slip ID."""

        rows = self.connection.execute(
            "SELECT slip_id FROM frozen_slips ORDER BY frozen_at, slip_id"
        ).fetchall()
        slips: List[FrozenSlip] = []
        for row in rows:
            loaded = self._load_slip_in_tx(row["slip_id"])
            if loaded is not None:
                slips.append(loaded)
        return slips
