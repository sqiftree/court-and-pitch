"""Stretch 1: deterministic lifecycle matrix across edge cases and restarts.

Verifies that historical views remain immutable across:
- fixture rescheduling / postponement seen after cutoff
- multi-step result correction chains (postponed -> won -> lost -> void)
- equivalent UTC instants expressed in distinct timezone offsets
- duplicate revisions (idempotent) vs conflicting revisions (rejected)
- missing quotes preserved across freeze, settlement, and correction
- replay across separate OS subprocesses (process restart persistence)
"""

from __future__ import annotations

import json
import subprocess
import sys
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
from courtpitch.schedule import import_schedule, load_schedule
from courtpitch.settlement import MatchResultRevision
from courtpitch.slip_store import SlipStore, SlipStoreError
from courtpitch.store import ForecastStore

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "run_slip.py"
UPCOMING_PATH = ROOT / "data" / "synthetic_upcoming.json"
SCHEDULE_PATH = ROOT / "data" / "synthetic_schedule.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
BEFORE_KICKOFF = "2025-09-05T10:00:00+00:00"


def _run_cli(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"CLI failed ({proc.returncode}): {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


class DeterministicLifecycleMatrixTest(unittest.TestCase):
    def test_timezone_equivalence_produces_identical_slip_id(self) -> None:
        offsets = [
            "2025-09-01T12:00:00+07:00",
            "2025-09-01T05:00:00+00:00",
            "2025-09-01T01:00:00-04:00",
            "2025-09-01T07:00:00+02:00",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tz.sqlite"
            slip_ids = []
            for idx, cutoff in enumerate(offsets):
                payload = _run_cli(
                    "freeze",
                    "--db", str(db_path),
                    "--as-of", cutoff,
                    "--cutoff", cutoff,
                    "--frozen-at", BEFORE_KICKOFF,
                    "--pick", "SYN-UP-U1=H",
                    "--pick", "SYN-UP-U2=A",
                    "--json",
                )
                slip_ids.append(payload["slip"]["slip_id"])
                self.assertEqual(payload["slip"]["cutoff"], "2025-09-01T05:00:00+00:00")
                if idx == 0:
                    self.assertTrue(payload["inserted"])
                else:
                    self.assertTrue(payload["skipped"])

            self.assertEqual(len(set(slip_ids)), 1)

    def test_rescheduling_after_cutoff_does_not_alter_frozen_cutoff_or_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "reschedule.sqlite"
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
                fres = fstore.freeze(
                    forecast,
                    frozen_at=BEFORE_KICKOFF,
                    schedule_records=schedule_records,
                )
            options = build_fixture_options(
                forecast,
                load_synthetic_quotes(QUOTES_PATH),
                schedule_revisions=fres.schedule_revisions,
            )
            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()

            with SlipStore(db_path) as store:
                frozen = store.freeze_slip(slip, cutoff=AS_OF, frozen_at=BEFORE_KICKOFF)
                # Append revision 3 rescheduling SYN-UP-U1 to a later date, observed after cutoff.
                import_schedule(
                    store.connection,
                    [
                        {
                            "fixture_id": "SYN-UP-U1",
                            "revision": 3,
                            "first_seen_at": "2025-09-04T10:00:00+00:00",
                            "status": "scheduled",
                            "kickoff": "2025-09-12T19:00:00+07:00",
                        }
                    ],
                )
                reloaded = store.load_slip(frozen.slip.slip_id)

            assert reloaded is not None
            self.assertEqual(reloaded.cutoff, "2025-09-01T05:00:00+00:00")
            self.assertEqual(reloaded.legs[0].fixture_revision, 1)
            self.assertEqual(reloaded.legs[0].kickoff, "2025-09-06T12:00:00+00:00")

    def test_multi_step_correction_chain_and_duplicate_revisions_preserve_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chain.sqlite"
            frozen = _run_cli(
                "freeze",
                "--db", str(db_path),
                "--pick", "SYN-UP-U1=H",
                "--pick", "SYN-UP-U2=A",
                "--json",
            )
            slip_id = frozen["slip"]["slip_id"]

            # Chain on U1: v1 postponed -> v2 final H -> v3 final D -> v4 void.
            # On U2: v1 final A (Delta wins).
            with SlipStore(db_path) as store:
                r_u2 = MatchResultRevision(
                    fixture_id="SYN-UP-U2",
                    result_version=1,
                    observed_at="2025-09-07T12:00:00+00:00",
                    status="final",
                    actual_outcome="A",
                    home_goals=0,
                    away_goals=2,
                )
                store.record_result(r_u2)
                # Duplicate result is no-op
                self.assertTrue(store.record_result(r_u2).skipped)

                steps = [
                    (
                        MatchResultRevision(
                            fixture_id="SYN-UP-U1",
                            result_version=1,
                            observed_at="2025-09-06T10:00:00+00:00",
                            status="postponed",
                            actual_outcome=None,
                            note="Rain delay",
                        ),
                        "2025-09-07T12:05:00+00:00",
                        "pending",
                        None,
                    ),
                    (
                        MatchResultRevision(
                            fixture_id="SYN-UP-U1",
                            result_version=2,
                            observed_at="2025-09-08T14:00:00+00:00",
                            status="final",
                            actual_outcome="H",
                            home_goals=2,
                            away_goals=0,
                            supersedes_version=1,
                        ),
                        "2025-09-08T14:05:00+00:00",
                        "won",
                        "3.00",
                    ),
                    (
                        MatchResultRevision(
                            fixture_id="SYN-UP-U1",
                            result_version=3,
                            observed_at="2025-09-09T09:00:00+00:00",
                            status="final",
                            actual_outcome="D",
                            home_goals=1,
                            away_goals=1,
                            supersedes_version=2,
                            note="Corrected scoreline",
                        ),
                        "2025-09-09T09:05:00+00:00",
                        "lost",
                        None,
                    ),
                    (
                        MatchResultRevision(
                            fixture_id="SYN-UP-U1",
                            result_version=4,
                            observed_at="2025-09-10T09:00:00+00:00",
                            status="void",
                            actual_outcome=None,
                            void_reason="Match annulled by league committee",
                            supersedes_version=3,
                        ),
                        "2025-09-10T09:05:00+00:00",
                        "won",
                        "1.50",
                    ),
                ]
                for rev, eval_at, expected_status, expected_sq in steps:
                    store.record_result(rev)
                    outcome = store.settle_slip(slip_id, evaluated_at=eval_at)
                    self.assertEqual(outcome.settlement.status, expected_status)
                    self.assertEqual(outcome.settlement.settled_quote_display, expected_sq)
                    self.assertEqual(outcome.settlement.original_combined_quote_display, "3.00")

                # Conflicting update to historical v2 must fail and leave history untouched.
                with self.assertRaises(SlipStoreError):
                    store.record_result(
                        MatchResultRevision(
                            fixture_id="SYN-UP-U1",
                            result_version=2,
                            observed_at="2025-09-08T14:00:00+00:00",
                            status="final",
                            actual_outcome="A",
                            supersedes_version=1,
                        )
                    )

            # Verify every historical revision across a fresh subprocess (process restart).
            expected_by_ver = {
                1: ("pending", None),
                2: ("won", "3.00"),
                3: ("lost", None),
                4: ("won", "1.50"),
            }
            for ver, (exp_status, exp_sq) in expected_by_ver.items():
                report = _run_cli(
                    "show",
                    "--db", str(db_path),
                    "--slip-id", slip_id,
                    "--version", str(ver),
                    "--json",
                )
                self.assertEqual(report["slip"]["combined_quote_display"], "3.00")
                self.assertEqual(report["current_settlement"]["status"], exp_status)
                self.assertEqual(report["current_settlement"]["settled_quote_display"], exp_sq)

    def test_missing_quote_persists_across_restart_and_void_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            db_path = work / "missing_restart.sqlite"
            quotes_body = json.loads(QUOTES_PATH.read_text(encoding="utf-8"))
            quotes_body["fixtures"][1]["quotes"]["A"] = None
            quotes_file = work / "quotes_missing.json"
            quotes_file.write_text(json.dumps(quotes_body), encoding="utf-8")

            # Process 1: freeze with missing quote on U2.A
            frozen = _run_cli(
                "freeze",
                "--db", str(db_path),
                "--quotes", str(quotes_file),
                "--pick", "SYN-UP-U1=H",
                "--pick", "SYN-UP-U2=A",
                "--json",
            )
            slip_id = frozen["slip"]["slip_id"]
            self.assertIsNone(frozen["slip"]["combined_quote_display"])
            self.assertIsNone(frozen["slip"]["legs"][1]["quote_exact"])

            # Process 2: both legs win -> settled quote remains None (never invented).
            _run_cli(
                "record-result", "--db", str(db_path),
                "--fixture", "SYN-UP-U1", "--version", "1",
                "--observed-at", "2025-09-06T14:00:00+00:00",
                "--status", "final", "--outcome", "H", "--json",
            )
            _run_cli(
                "record-result", "--db", str(db_path),
                "--fixture", "SYN-UP-U2", "--version", "1",
                "--observed-at", "2025-09-07T14:00:00+00:00",
                "--status", "final", "--outcome", "A", "--json",
            )
            s1 = _run_cli(
                "settle", "--db", str(db_path),
                "--slip-id", slip_id,
                "--evaluated-at", "2025-09-07T14:05:00+00:00",
                "--json",
            )
            self.assertEqual(s1["settlement"]["status"], "won")
            self.assertIsNone(s1["settlement"]["settled_quote_display"])

            # Process 3: void the missing-quote leg -> settled quote becomes 2.00; rev 1 stays None.
            _run_cli(
                "record-result", "--db", str(db_path),
                "--fixture", "SYN-UP-U2", "--version", "2", "--supersedes", "1",
                "--observed-at", "2025-09-07T16:00:00+00:00",
                "--status", "void", "--void-reason", "Fixture voided", "--json",
            )
            s2 = _run_cli(
                "settle", "--db", str(db_path),
                "--slip-id", slip_id,
                "--evaluated-at", "2025-09-07T16:05:00+00:00",
                "--json",
            )
            self.assertEqual(s2["settlement"]["status"], "won")
            self.assertEqual(s2["settlement"]["settled_quote_display"], "2.00")

            # Process 4: reload historical rev 1 and verify it is unchanged.
            rev1 = _run_cli("show", "--db", str(db_path), "--slip-id", slip_id, "--version", "1", "--json")
            self.assertIsNone(rev1["current_settlement"]["settled_quote_display"])
            self.assertIsNone(rev1["slip"]["combined_quote_display"])


if __name__ == "__main__":
    unittest.main()
