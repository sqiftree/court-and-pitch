"""Gate A tests: review invalidation, UTC cutoffs, and immutable SQLite slip freezing.

Covers the M4 Freeze requirements and offline acceptance example:
- Alpha 2.00 + Delta 1.50 frozen before both kickoffs with explicit UTC clocks
- rejection of naive timestamps, cutoff >= earliest kickoff, cutoff > frozen_at,
  and inputs observed after cutoff
- schedule revisions after cutoff never advance cutoff or change linked revision
- retrospective reconstruction after kickoff is labeled replay, never live
- draft quote change invalidates review, surfaces old and new values, requires
  explicit acknowledgement, and never reprices an already frozen slip
- missing quotes remain None/NULL (never 0 or 1)
- transactional SQLite persistence, idempotency, conflict refusal, immutability
  triggers, forced write-failure rollback, and close/reopen retrieval by ID
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.parlay import (
    DEFAULT_RULE_VERSION,
    DraftQuoteDriftError,
    ParlayError,
    ParlaySlip,
    SyntheticQuote,
    build_fixture_options,
    load_synthetic_quotes,
)
from courtpitch.schedule import load_schedule
from courtpitch.slip_store import SlipStore, SlipStoreError
from courtpitch.store import ForecastStore

ROOT = Path(__file__).resolve().parents[1]
UPCOMING_PATH = ROOT / "data" / "synthetic_upcoming.json"
SCHEDULE_PATH = ROOT / "data" / "synthetic_schedule.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
CUTOFF_UTC = "2025-09-01T05:00:00+00:00"
BEFORE_KICKOFF = "2025-09-05T10:00:00+00:00"
AFTER_KICKOFF = "2025-09-08T10:00:00+00:00"


def _prepare_sample(db_path: Path, *, frozen_at: str = BEFORE_KICKOFF):
    request = load_forecast_request(UPCOMING_PATH, as_of=AS_OF)
    forecast = forecast_upcoming(
        request.history,
        request.upcoming,
        AS_OF,
        alpha=request.alpha,
        window=request.window,
        mode=request.mode,
    )
    schedule_records = load_schedule(SCHEDULE_PATH)
    with ForecastStore(db_path) as fstore:
        fresult = fstore.freeze(
            forecast,
            frozen_at=frozen_at,
            schedule_records=schedule_records,
        )
    quotes = load_synthetic_quotes(QUOTES_PATH)
    options = build_fixture_options(
        forecast,
        quotes,
        schedule_revisions=fresult.schedule_revisions,
    )
    return forecast, options, quotes


class SlipFreezeTest(unittest.TestCase):
    def test_freeze_alpha_delta_before_kickoffs_and_reopen_by_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            forecast, options, _quotes = _prepare_sample(db_path)

            slip = ParlaySlip()
            slip.select(options[0], "H")  # Alpha win @ 2.00
            slip.select(options[1], "A")  # Delta win @ 1.50
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                result = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=BEFORE_KICKOFF,
                )

            self.assertTrue(result.inserted)
            self.assertFalse(result.skipped)
            self.assertFalse(result.slip.replay)
            self.assertEqual(result.slip.cutoff, CUTOFF_UTC)
            self.assertEqual(result.slip.frozen_at, BEFORE_KICKOFF)
            self.assertEqual(result.slip.mode, "synthetic")
            self.assertEqual(result.slip.rule_version, DEFAULT_RULE_VERSION)
            self.assertEqual(result.slip.combined_quote_display, "3.00")
            self.assertEqual(Decimal(result.slip.combined_quote_exact), Decimal("3.00"))
            self.assertIsNone(result.slip.joint_probability)
            self.assertEqual(result.slip.joint_probability_status, "not_estimable")
            self.assertEqual(result.slip.legs[0].fixture_revision, 1)
            self.assertEqual(result.slip.legs[1].fixture_revision, 1)
            self.assertEqual(result.slip.legs[0].prediction_id, options[0].prediction_id)
            self.assertEqual(result.slip.legs[1].prediction_id, options[1].prediction_id)

            # Mutate the draft slip quotes after freezing; frozen slip must stay at 3.00.
            reprice_u1 = replace(
                options[0],
                quotes={
                    **options[0].quotes,
                    "H": replace(
                        options[0].quotes["H"],
                        decimal_quote=Decimal("2.60"),
                        quote_version="v2",
                    ),
                },
            )
            changes = slip.refresh_quotes([reprice_u1, options[1]])
            self.assertEqual(len(changes), 1)
            self.assertEqual(slip.review().to_payload()["combined_decimal_quote"], "3.90")

            # Close and reopen SQLite; retrieve by slip ID and verify original 3.00.
            with SlipStore(db_path) as reopened:
                loaded = reopened.load_slip(result.slip.slip_id)

            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.slip_id, result.slip.slip_id)
            self.assertEqual(loaded.combined_quote_display, "3.00")
            self.assertEqual(Decimal(loaded.combined_quote_exact), Decimal("3.00"))
            self.assertIsNone(loaded.joint_probability)
            self.assertEqual(loaded.joint_probability_status, "not_estimable")
            self.assertEqual(loaded.legs[0].quote_exact, "2.00")
            self.assertEqual(loaded.legs[1].quote_exact, "1.50")

    def test_retrospective_reconstruction_after_kickoff_is_labeled_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path, frozen_at=AFTER_KICKOFF)

            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                result = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=AFTER_KICKOFF,
                )

            self.assertTrue(result.slip.replay)
            self.assertEqual(result.slip.cutoff, CUTOFF_UTC)
            self.assertEqual(result.slip.frozen_at, AFTER_KICKOFF)
            # Later postponement revision 2 (seen 2025-09-03) did not move cutoff or link.
            self.assertEqual(result.slip.legs[0].fixture_revision, 1)

    def test_rejects_naive_timestamps_and_post_kickoff_or_post_cutoff_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path)

            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                # Naive cutoff
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        slip,
                        cutoff="2025-09-01T12:00:00",
                        frozen_at=BEFORE_KICKOFF,
                    )
                # Naive frozen_at
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        slip,
                        cutoff=AS_OF,
                        frozen_at="2025-09-05T10:00:00",
                    )
                # Cutoff equal to earliest kickoff (2025-09-06T12:00:00+00:00)
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        slip,
                        cutoff="2025-09-06T12:00:00+00:00",
                        frozen_at="2025-09-06T12:00:00+00:00",
                    )
                # Cutoff after earliest kickoff
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        slip,
                        cutoff="2025-09-06T13:00:00+00:00",
                        frozen_at=AFTER_KICKOFF,
                    )
                # Cutoff in the future of frozen_at
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        slip,
                        cutoff="2025-09-05T12:00:00+00:00",
                        frozen_at=BEFORE_KICKOFF,
                    )

            # Quote observed after cutoff must be rejected
            late_quote = replace(
                options[0].quotes["H"],
                observed_at="2025-09-01T06:00:00+00:00",
            )
            late_option = replace(
                options[0],
                quotes={**options[0].quotes, "H": late_quote},
            )
            late_slip = ParlaySlip()
            late_slip.select(late_option, "H")
            late_slip.select(options[1], "A")
            late_slip.mark_reviewed()

            with SlipStore(db_path) as store:
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(
                        late_slip,
                        cutoff=CUTOFF_UTC,
                        frozen_at=BEFORE_KICKOFF,
                    )

    def test_draft_quote_change_invalidates_review_and_requires_acknowledgement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path)

            slip = ParlaySlip()
            slip.select(options[0], "H")  # 2.00
            slip.select(options[1], "A")  # 1.50
            slip.mark_reviewed()
            self.assertTrue(slip.is_reviewed)
            self.assertFalse(slip.requires_review)

            updated_u1 = replace(
                options[0],
                quotes={
                    **options[0].quotes,
                    "H": replace(
                        options[0].quotes["H"],
                        decimal_quote=Decimal("2.25"),
                        quote_version="v2",
                    ),
                },
            )
            changes = slip.refresh_quotes([updated_u1, options[1]])
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0].fixture_id, "SYN-UP-U1")
            self.assertEqual(changes[0].old_quote, "2.00")
            self.assertEqual(changes[0].new_quote, "2.25")
            self.assertTrue(slip.requires_review)
            self.assertFalse(slip.is_reviewed)

            with SlipStore(db_path) as store:
                with self.assertRaises(DraftQuoteDriftError) as ctx:
                    store.freeze_slip(
                        slip,
                        cutoff=AS_OF,
                        frozen_at=BEFORE_KICKOFF,
                    )
                self.assertEqual(len(ctx.exception.changes), 1)
                self.assertEqual(ctx.exception.changes[0].old_quote, "2.00")
                self.assertEqual(ctx.exception.changes[0].new_quote, "2.25")

            # Explicitly acknowledge the surfaced quote change, then freeze succeeds.
            slip.acknowledge_quote_changes()
            self.assertTrue(slip.is_reviewed)
            self.assertFalse(slip.requires_review)

            with SlipStore(db_path) as store:
                frozen = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=BEFORE_KICKOFF,
                )
            self.assertEqual(frozen.slip.combined_quote_display, "3.38")
            self.assertEqual(frozen.slip.legs[0].quote_exact, "2.25")
            self.assertEqual(frozen.slip.legs[0].quote_version, "v2")

    def test_missing_quote_preserved_as_null_never_zero_or_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path)

            missing_u2 = replace(
                options[1],
                quotes={
                    **options[1].quotes,
                    "A": SyntheticQuote(
                        fixture_id="SYN-UP-U2",
                        outcome="A",
                        decimal_quote=None,
                        source="synthetic-sample",
                        observed_at="2025-09-01T04:55:00+00:00",
                        market_rule="Football 1X2 normal time plus injury time",
                        synthetic=True,
                        quote_version="v1-missing",
                    ),
                },
            )
            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(missing_u2, "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                frozen = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=BEFORE_KICKOFF,
                )
                loaded = store.load_slip(frozen.slip.slip_id)

            assert loaded is not None
            self.assertIsNone(loaded.combined_quote_exact)
            self.assertIsNone(loaded.combined_quote_display)
            self.assertEqual(loaded.legs[0].quote_exact, "2.00")
            self.assertIsNone(loaded.legs[1].quote_exact)
            self.assertIsNone(loaded.legs[1].quote_display)

            conn = sqlite3.connect(str(db_path))
            try:
                row = conn.execute(
                    "SELECT quote_exact, quote_display FROM frozen_slip_legs WHERE fixture_id = 'SYN-UP-U2'"
                ).fetchone()
                self.assertEqual(row, (None, None))
            finally:
                conn.close()

    def test_idempotent_freeze_conflict_refusal_immutability_and_atomic_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "slips.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path)

            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                first = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=BEFORE_KICKOFF,
                )
                # Same instant expressed in UTC (+00:00) yields identical slip_id and no-op.
                second = store.freeze_slip(
                    slip,
                    cutoff=CUTOFF_UTC,
                    frozen_at=BEFORE_KICKOFF,
                )

            self.assertTrue(first.inserted)
            self.assertFalse(second.inserted)
            self.assertTrue(second.skipped)
            self.assertEqual(first.slip.slip_id, second.slip.slip_id)

            # SQLite triggers must reject UPDATE and DELETE on frozen tables.
            conn = sqlite3.connect(str(db_path))
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("UPDATE frozen_slips SET combined_quote_display = '9.99'")
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("DELETE FROM frozen_slip_legs")
            finally:
                conn.close()

            # Force a write failure on the second leg insert in a fresh DB and prove
            # that NO partial frozen_slips or frozen_slip_legs row survives rollback.
            fail_db = Path(tmp) / "fail.sqlite"
            _forecast2, options2, _quotes2 = _prepare_sample(fail_db)
            slip2 = ParlaySlip()
            slip2.select(options2[0], "H")
            slip2.select(options2[1], "A")
            slip2.mark_reviewed()

            with SlipStore(fail_db) as store:
                store.connection.execute(
                    "CREATE TRIGGER fail_second_leg BEFORE INSERT ON frozen_slip_legs "
                    "WHEN NEW.leg_index = 1 "
                    "BEGIN SELECT RAISE(ABORT, 'simulated disk fault'); END;"
                )
                with self.assertRaises(sqlite3.DatabaseError):
                    store.freeze_slip(
                        slip2,
                        cutoff=AS_OF,
                        frozen_at=BEFORE_KICKOFF,
                    )

            conn = sqlite3.connect(str(fail_db))
            try:
                slip_count = conn.execute("SELECT COUNT(*) FROM frozen_slips").fetchone()[0]
                leg_count = conn.execute("SELECT COUNT(*) FROM frozen_slip_legs").fetchone()[0]
                self.assertEqual(slip_count, 0)
                self.assertEqual(leg_count, 0)
            finally:
                conn.close()

    def test_exact_three_decimal_quotes_preserved_in_frozen_slip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "exact.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path)

            u1 = replace(
                options[0],
                quotes={
                    **options[0].quotes,
                    "H": replace(options[0].quotes["H"], decimal_quote=Decimal("1.235")),
                },
            )
            u2 = replace(
                options[1],
                quotes={
                    **options[1].quotes,
                    "A": replace(options[1].quotes["A"], decimal_quote=Decimal("1.235")),
                },
            )
            slip = ParlaySlip()
            slip.select(u1, "H")
            slip.select(u2, "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                frozen = store.freeze_slip(
                    slip,
                    cutoff=AS_OF,
                    frozen_at=BEFORE_KICKOFF,
                )
                loaded = store.load_slip(frozen.slip.slip_id)

            assert loaded is not None
            self.assertEqual(loaded.legs[0].quote_exact, "1.235")
            self.assertEqual(loaded.legs[0].quote_display, "1.24")
            self.assertEqual(loaded.combined_quote_exact, "1.525225")
            self.assertEqual(loaded.combined_quote_display, "1.53")

    def test_freeze_rejects_current_options_drift_and_replay_downgrade_or_content_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "conflicts.sqlite"
            _forecast, options, _quotes = _prepare_sample(db_path, frozen_at=AFTER_KICKOFF)

            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()

            drifted_u1 = replace(
                options[0],
                quotes={
                    **options[0].quotes,
                    "H": replace(options[0].quotes["H"], decimal_quote=Decimal("2.10"), quote_version="v2"),
                },
            )

            with SlipStore(db_path) as store:
                with self.assertRaises(DraftQuoteDriftError) as drift_ctx:
                    store.freeze_slip(
                        slip,
                        cutoff=AS_OF,
                        frozen_at=AFTER_KICKOFF,
                        current_options=[drifted_u1, options[1]],
                    )
                self.assertEqual(drift_ctx.exception.changes[0].old_quote, "2.00")
                self.assertEqual(drift_ctx.exception.changes[0].new_quote, "2.10")
                self.assertEqual(store.list_slips(), [])

                # Freeze as replay first
                frozen = store.freeze_slip(slip, cutoff=AS_OF, frozen_at=AFTER_KICKOFF)
                self.assertTrue(frozen.slip.replay)

                # Same slip_id with conflicting content (tampered model_probability) must fail.
                tampered_u1 = replace(
                    options[0],
                    probs={"H": 0.50, "D": 0.25, "A": 0.25},
                )
                tampered_slip = ParlaySlip()
                tampered_slip.select(tampered_u1, "H")
                tampered_slip.select(options[1], "A")
                tampered_slip.mark_reviewed()
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(tampered_slip, cutoff=AS_OF, frozen_at=AFTER_KICKOFF)

            # Separate DB without forecast_runs replay flag to test direct replay downgrade refusal.
            replay_db = Path(tmp) / "downgrade.sqlite"
            with SlipStore(replay_db) as store:
                first = store.freeze_slip(slip, cutoff=AS_OF, frozen_at=AFTER_KICKOFF)
                self.assertTrue(first.slip.replay)
                with self.assertRaises(SlipStoreError):
                    store.freeze_slip(slip, cutoff=AS_OF, frozen_at=BEFORE_KICKOFF)


if __name__ == "__main__":
    unittest.main()
