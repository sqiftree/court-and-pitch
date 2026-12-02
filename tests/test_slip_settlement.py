"""Gate B tests: pure settlement rules and append-only correction history.

Covers:
- Pure domain settlement in ``courtpitch.settlement`` independent of SQLite/HTML
- Precedence: any loss beats pending; active pending keeps slip pending;
  all void means void; all remaining active won means won
- Postponement alone is never a loss (keeps leg pending)
- PRD offline acceptance example: Delta void + Alpha pending -> pending;
  Alpha wins -> won with settled quote 2.00 and original quote 3.00 intact
- Exact arithmetic (1.235 x 1.235 -> 1.53, 1.235 won + void -> 1.24)
- Missing quotes never invent a numeric settled quote
- Append-only result revisions with supersedes reference, duplicate no-op,
  conflicting same-version rejection, immutability triggers, and DB reopen
  retrieving both original (won) and corrected (lost) reports with frozen picks
  and original 3.00 quote untouched
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.parlay import (
    ParlaySlip,
    SyntheticQuote,
    build_fixture_options,
    load_synthetic_quotes,
)
from courtpitch.schedule import load_schedule
from courtpitch.settlement import (
    MatchResultRevision,
    SettlementError,
    settle_leg,
    settle_slip,
)
from courtpitch.slip_store import SlipStore, SlipStoreError
from courtpitch.store import ForecastStore

ROOT = Path(__file__).resolve().parents[1]
UPCOMING_PATH = ROOT / "data" / "synthetic_upcoming.json"
SCHEDULE_PATH = ROOT / "data" / "synthetic_schedule.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
BEFORE_KICKOFF = "2025-09-05T10:00:00+00:00"


def _freeze_alpha_delta(db_path: Path, *, quote_u1: Decimal = Decimal("2.00"), quote_u2: Decimal | None = Decimal("1.50")):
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
            frozen_at=BEFORE_KICKOFF,
            schedule_records=schedule_records,
        )
    quotes = load_synthetic_quotes(QUOTES_PATH)
    quotes["SYN-UP-U1"]["H"] = replace(quotes["SYN-UP-U1"]["H"], decimal_quote=quote_u1)
    quotes["SYN-UP-U2"]["A"] = SyntheticQuote(
        fixture_id="SYN-UP-U2",
        outcome="A",
        decimal_quote=quote_u2,
        source="synthetic-sample",
        observed_at="2025-09-01T04:55:00+00:00",
        market_rule="Football 1X2 normal time plus injury time",
        synthetic=True,
    )
    options = build_fixture_options(forecast, quotes, schedule_revisions=fresult.schedule_revisions)
    slip = ParlaySlip()
    slip.select(options[0], "H")
    slip.select(options[1], "A")
    slip.mark_reviewed()
    with SlipStore(db_path) as store:
        frozen = store.freeze_slip(slip, cutoff=AS_OF, frozen_at=BEFORE_KICKOFF)
    return frozen.slip


class PureSettlementRulesTest(unittest.TestCase):
    def test_prd_example_delta_void_alpha_pending_then_alpha_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frozen = _freeze_alpha_delta(Path(tmp) / "s.sqlite")

        delta_void = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=1,
            observed_at="2025-09-07T11:00:00+00:00",
            status="void",
            actual_outcome=None,
            void_reason="Match abandoned due to waterlogged pitch",
        )
        # Step 1: Delta void, Alpha still pending -> slip stays pending.
        pending_eval = settle_slip(frozen, {"SYN-UP-U2": delta_void})
        self.assertEqual(pending_eval.status, "pending")
        self.assertEqual(pending_eval.original_combined_quote_display, "3.00")
        self.assertIsNone(pending_eval.settled_quote_display)
        self.assertEqual(pending_eval.legs[0].status, "pending")
        self.assertEqual(pending_eval.legs[1].status, "void")
        self.assertEqual(pending_eval.legs[1].void_reason, "Match abandoned due to waterlogged pitch")
        self.assertEqual(pending_eval.legs[1].settlement_factor_exact, "1")

        # Step 2: Alpha wins -> slip is won with settled quote 2.00 and original 3.00.
        alpha_win = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=1,
            observed_at="2025-09-06T14:00:00+00:00",
            status="final",
            actual_outcome="H",
            home_goals=2,
            away_goals=1,
        )
        won_eval = settle_slip(frozen, {"SYN-UP-U1": alpha_win, "SYN-UP-U2": delta_void})
        self.assertEqual(won_eval.status, "won")
        self.assertEqual(won_eval.original_combined_quote_display, "3.00")
        self.assertEqual(won_eval.settled_quote_display, "2.00")
        self.assertEqual(Decimal(won_eval.settled_quote_exact), Decimal("2.00"))
        self.assertEqual(won_eval.won_leg_count, 1)
        self.assertEqual(won_eval.void_leg_count, 1)

    def test_any_loss_beats_pending_and_postponement_is_not_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frozen = _freeze_alpha_delta(Path(tmp) / "s.sqlite")

        # Postponement alone keeps leg and slip pending (never lost).
        postponed = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=1,
            observed_at="2025-09-03T03:00:00+00:00",
            status="postponed",
            actual_outcome=None,
            note="Postponed pending new kickoff date",
        )
        post_eval = settle_slip(frozen, {"SYN-UP-U1": postponed})
        self.assertEqual(post_eval.status, "pending")
        self.assertEqual(post_eval.legs[0].status, "pending")

        # Any lost leg immediately settles the whole slip as lost even while other leg is pending.
        alpha_loss = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=2,
            observed_at="2025-09-06T14:00:00+00:00",
            status="final",
            actual_outcome="D",
            home_goals=1,
            away_goals=1,
            supersedes_version=1,
        )
        lost_eval = settle_slip(frozen, {"SYN-UP-U1": alpha_loss})
        self.assertEqual(lost_eval.status, "lost")
        self.assertEqual(lost_eval.legs[0].status, "lost")
        self.assertEqual(lost_eval.legs[1].status, "pending")
        self.assertEqual(lost_eval.original_combined_quote_display, "3.00")
        self.assertIsNone(lost_eval.settled_quote_display)

    def test_all_void_means_void_with_factor_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frozen = _freeze_alpha_delta(Path(tmp) / "s.sqlite")

        r1 = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=1,
            observed_at="2025-09-06T14:00:00+00:00",
            status="void",
            actual_outcome=None,
            void_reason="Fixture cancelled",
        )
        r2 = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=1,
            observed_at="2025-09-07T14:00:00+00:00",
            status="void",
            actual_outcome=None,
            void_reason="Abandoned in 12th minute",
        )
        void_eval = settle_slip(frozen, {"SYN-UP-U1": r1, "SYN-UP-U2": r2})
        self.assertEqual(void_eval.status, "void")
        self.assertEqual(void_eval.original_combined_quote_display, "3.00")
        self.assertEqual(void_eval.settled_quote_exact, "1")
        self.assertEqual(void_eval.settled_quote_display, "1.00")
        self.assertEqual(void_eval.void_leg_count, 2)

    def test_exact_three_decimal_settlement_rounds_once_at_display(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frozen = _freeze_alpha_delta(
                Path(tmp) / "exact.sqlite",
                quote_u1=Decimal("1.235"),
                quote_u2=Decimal("1.235"),
            )

        r1 = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=1,
            observed_at="2025-09-06T14:00:00+00:00",
            status="final",
            actual_outcome="H",
        )
        r2 = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=1,
            observed_at="2025-09-07T14:00:00+00:00",
            status="final",
            actual_outcome="A",
        )
        won_both = settle_slip(frozen, {"SYN-UP-U1": r1, "SYN-UP-U2": r2})
        self.assertEqual(won_both.status, "won")
        self.assertEqual(won_both.settled_quote_exact, "1.525225")
        self.assertEqual(won_both.settled_quote_display, "1.53")

        r2_void = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=2,
            observed_at="2025-09-07T15:00:00+00:00",
            status="void",
            actual_outcome=None,
            void_reason="Voided after referee report",
            supersedes_version=1,
        )
        won_one_void_one = settle_slip(frozen, {"SYN-UP-U1": r1, "SYN-UP-U2": r2_void})
        self.assertEqual(won_one_void_one.status, "won")
        self.assertEqual(won_one_void_one.settled_quote_exact, "1.235")
        self.assertEqual(won_one_void_one.settled_quote_display, "1.24")

    def test_missing_quote_never_invents_settled_quote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frozen = _freeze_alpha_delta(
                Path(tmp) / "missing.sqlite",
                quote_u1=Decimal("2.00"),
                quote_u2=None,
            )

        r1 = MatchResultRevision(
            fixture_id="SYN-UP-U1",
            result_version=1,
            observed_at="2025-09-06T14:00:00+00:00",
            status="final",
            actual_outcome="H",
        )
        r2 = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=1,
            observed_at="2025-09-07T14:00:00+00:00",
            status="final",
            actual_outcome="A",
        )
        won_missing = settle_slip(frozen, {"SYN-UP-U1": r1, "SYN-UP-U2": r2})
        self.assertEqual(won_missing.status, "won")
        self.assertIsNone(won_missing.original_combined_quote_display)
        self.assertIsNone(won_missing.settled_quote_exact)
        self.assertIsNone(won_missing.settled_quote_display)

        # If the missing-quote leg is voided, remaining won leg has quote 2.00.
        r2_void = MatchResultRevision(
            fixture_id="SYN-UP-U2",
            result_version=2,
            observed_at="2025-09-07T15:00:00+00:00",
            status="void",
            actual_outcome=None,
            void_reason="Abandoned",
            supersedes_version=1,
        )
        won_after_void = settle_slip(frozen, {"SYN-UP-U1": r1, "SYN-UP-U2": r2_void})
        self.assertEqual(won_after_void.status, "won")
        self.assertIsNone(won_after_void.original_combined_quote_display)
        self.assertEqual(won_after_void.settled_quote_display, "2.00")

    def test_invalid_result_revisions_rejected(self) -> None:
        # Void without reason
        with self.assertRaises(SettlementError):
            MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="void",
                actual_outcome=None,
                void_reason="",
            )
        # Final without outcome
        with self.assertRaises(SettlementError):
            MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="final",
                actual_outcome=None,
            )
        # Score disagrees with actual_outcome
        with self.assertRaises(SettlementError):
            MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="final",
                actual_outcome="H",
                home_goals=0,
                away_goals=2,
            )


class SettlementStoreCorrectionTest(unittest.TestCase):
    def test_append_corrections_preserve_history_and_flip_won_to_lost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "history.sqlite"
            frozen = _freeze_alpha_delta(db_path)

            delta_void = MatchResultRevision(
                fixture_id="SYN-UP-U2",
                result_version=1,
                observed_at="2025-09-07T11:00:00+00:00",
                status="void",
                actual_outcome=None,
                void_reason="Match postponed beyond sandbox window",
            )
            alpha_win_v1 = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="final",
                actual_outcome="H",
                home_goals=2,
                away_goals=1,
            )
            alpha_corrected_v2 = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=2,
                observed_at="2025-09-07T18:00:00+00:00",
                status="final",
                actual_outcome="A",
                home_goals=1,
                away_goals=2,
                supersedes_version=1,
                note="Official match sheet corrected disallowed home goal",
            )

            with SlipStore(db_path) as store:
                # Duplicate result submission is a no-op.
                first_res = store.record_result(delta_void)
                dup_res = store.record_result(delta_void)
                self.assertTrue(first_res.inserted)
                self.assertFalse(dup_res.inserted)
                self.assertTrue(dup_res.skipped)

                # Conflicting same-version result must fail and never overwrite.
                conflicting_delta = replace(delta_void, void_reason="Different reason")
                with self.assertRaises(SlipStoreError):
                    store.record_result(conflicting_delta)

                # Settlement rev 1: pending (Delta void, Alpha pending)
                s1 = store.settle_slip(
                    frozen.slip_id,
                    evaluated_at="2025-09-07T11:05:00+00:00",
                )
                self.assertEqual(s1.settlement_version, 1)
                self.assertEqual(s1.settlement.status, "pending")

                # Settlement rev 2: won (Alpha wins -> settled 2.00, original 3.00)
                store.record_result(alpha_win_v1)
                s2 = store.settle_slip(
                    frozen.slip_id,
                    evaluated_at="2025-09-07T14:05:00+00:00",
                )
                self.assertEqual(s2.settlement_version, 2)
                self.assertEqual(s2.supersedes_version, 1)
                self.assertEqual(s2.settlement.status, "won")
                self.assertEqual(s2.settlement.settled_quote_display, "2.00")
                self.assertEqual(s2.settlement.original_combined_quote_display, "3.00")

                # Re-running settle with identical result versions is idempotent.
                s2_again = store.settle_slip(
                    frozen.slip_id,
                    evaluated_at="2025-09-07T14:10:00+00:00",
                )
                self.assertTrue(s2_again.skipped)
                self.assertEqual(s2_again.settlement_version, 2)

                # Correction rev 2 for Alpha -> settlement rev 3 flips won to lost!
                store.record_result(alpha_corrected_v2)
                s3 = store.settle_slip(
                    frozen.slip_id,
                    evaluated_at="2025-09-07T18:05:00+00:00",
                )
                self.assertEqual(s3.settlement_version, 3)
                self.assertEqual(s3.supersedes_version, 2)
                self.assertEqual(s3.settlement.status, "lost")
                self.assertEqual(s3.settlement.original_combined_quote_display, "3.00")
                self.assertIsNone(s3.settlement.settled_quote_display)

            # Close and reopen DB: both original won (v2) and corrected lost (v3) reports survive!
            with SlipStore(db_path) as reopened:
                history = reopened.load_settlement_history(frozen.slip_id)
                self.assertEqual([item["settlement_version"] for item in history], [1, 2, 3])
                self.assertEqual([item["status"] for item in history], ["pending", "won", "lost"])
                self.assertEqual(history[1]["settled_quote_display"], "2.00")
                self.assertEqual(history[2]["supersedes_version"], 2)

                original_report = reopened.load_replay_report(frozen.slip_id, settlement_version=2)
                corrected_report = reopened.load_replay_report(frozen.slip_id)
                self.assertEqual(original_report["current_settlement"]["status"], "won")
                self.assertEqual(original_report["current_settlement"]["settled_quote_display"], "2.00")
                self.assertEqual(corrected_report["current_settlement"]["status"], "lost")
                self.assertEqual(corrected_report["slip"]["combined_quote_display"], "3.00")
                self.assertEqual(corrected_report["slip"]["legs"][0]["outcome"], "H")
                self.assertEqual(corrected_report["slip"]["legs"][1]["outcome"], "A")

            # Immutability triggers reject UPDATE/DELETE on result and settlement revisions.
            conn = sqlite3.connect(str(db_path))
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("UPDATE result_revisions SET status = 'void'")
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("DELETE FROM settlement_revisions")
            finally:
                conn.close()

    def test_missing_supersedes_target_is_rejected_and_domain_has_no_sqlite(self) -> None:
        import courtpitch.settlement as settlement_mod

        self.assertNotIn("sqlite3", settlement_mod.__dict__)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "supersedes.sqlite"
            orphan = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=2,
                observed_at="2025-09-07T18:00:00+00:00",
                status="final",
                actual_outcome="H",
                supersedes_version=1,
            )
            with SlipStore(db_path) as store:
                with self.assertRaises(SlipStoreError):
                    store.record_result(orphan)
                self.assertEqual(store.load_results("SYN-UP-U1"), [])


if __name__ == "__main__":
    unittest.main()
