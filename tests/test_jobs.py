"""Tests for the M5 deterministic job pipeline (courtpitch.jobs and run_job.py).

Covers:
1. SQLite job registry and state transitions (enabled, muted, disabled).
2. Deterministic stage execution: ingest -> snapshot -> predict -> settle -> report.
3. Bounded exponential backoff retries with injected clock and sleeper (0s wall time).
4. Partial-source quarantine guard: one required source failing never freezes or
   publishes a snapshot as if complete, and quarantined snapshots are immutable.
5. Idempotent reruns, conflicting source quarantine, non-leaking result settlement,
   append-only settlement corrections, and CLI subcommands.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

from courtpitch.deploy import collect
from courtpitch.jobs import (
    JOB_STATES,
    PIPELINE_STAGES,
    JobConfig,
    JobDisabledError,
    JobError,
    JobRunner,
    JobSourceError,
    JobStore,
    RetryPolicy,
    SourceSpec,
)

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "run_job.py"
INPUT_PATH = ROOT / "data" / "synthetic_upcoming.json"
SCHEDULE_PATH = ROOT / "data" / "synthetic_schedule.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
PRE_KICKOFF_NOW = "2025-09-05T10:00:00+00:00"
POST_MATCH_EVAL = "2025-09-07T19:00:00+00:00"


class FakeClock:
    """Deterministic UTC clock and sleeper that never blocks wall time."""

    def __init__(self, start_iso: str = PRE_KICKOFF_NOW) -> None:
        self.current = datetime.fromisoformat(start_iso).astimezone(timezone.utc)
        self.sleeps: List[float] = []

    def now(self) -> datetime:
        instant = self.current
        self.current = self.current + timedelta(milliseconds=10)
        return instant

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current = self.current + timedelta(seconds=seconds)


def _sample_results_v1() -> List[Dict[str, Any]]:
    return [
        {
            "fixture_id": "SYN-UP-U1",
            "result_version": 1,
            "observed_at": "2025-09-06T14:00:00+00:00",
            "status": "final",
            "actual_outcome": "H",
            "home_goals": 2,
            "away_goals": 1,
            "note": "Initial full-time report",
        },
        {
            "fixture_id": "SYN-UP-U2",
            "result_version": 1,
            "observed_at": "2025-09-07T11:00:00+00:00",
            "status": "void",
            "actual_outcome": None,
            "void_reason": "Match abandoned due to waterlogged pitch",
        },
    ]


class RetryPolicyTest(unittest.TestCase):
    def test_bounded_exponential_backoff_caps_at_max_delay(self) -> None:
        policy = RetryPolicy(
            max_attempts=5,
            base_delay_seconds=0.5,
            max_delay_seconds=2.0,
            multiplier=2.0,
        )
        delays = [policy.delay_for_retry(idx) for idx in (1, 2, 3, 4)]
        self.assertEqual(delays, [0.5, 1.0, 2.0, 2.0])

    def test_invalid_retry_policy_parameters_rejected(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(max_attempts=0)
        with self.assertRaises(ValueError):
            RetryPolicy(base_delay_seconds=-0.1)
        with self.assertRaises(ValueError):
            RetryPolicy(base_delay_seconds=5.0, max_delay_seconds=2.0)
        with self.assertRaises(ValueError):
            RetryPolicy(multiplier=0.5)


class JobRegistryAndPipelineTest(unittest.TestCase):
    def test_stages_and_states_constants(self) -> None:
        self.assertEqual(
            PIPELINE_STAGES,
            ("ingest", "snapshot", "predict", "settle", "report"),
        )
        self.assertEqual(JOB_STATES, ("enabled", "muted", "disabled"))

    def test_disabled_job_refuses_execution_and_touches_nothing(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            out_dir = Path(tmp) / "site"
            config = JobConfig(
                job_id="epl-synth-match",
                report_kind="match",
                as_of=AS_OF,
                fixture_id="SYN-UP-U1",
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="disabled", now=clock.now(), reason="maintenance")
                info = store.get_job("epl-synth-match")
                self.assertEqual(info["state"], "disabled")

            fetch_calls = 0

            def counting_loader() -> Any:
                nonlocal fetch_calls
                fetch_calls += 1
                return json.loads(INPUT_PATH.read_text(encoding="utf-8"))

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
            with self.assertRaises(JobDisabledError):
                runner.run(
                    "epl-synth-match",
                    output_dir=out_dir,
                    sources_override=[
                        SourceSpec("request", "request", counting_loader, required=True),
                    ],
                )

            self.assertEqual(fetch_calls, 0)
            self.assertFalse(out_dir.exists())
            with JobStore(db_path) as store:
                self.assertEqual(store.list_snapshots("epl-synth-match"), [])

    def test_muted_job_runs_ledger_stages_but_suppresses_report_publication(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            out_dir = Path(tmp) / "site"
            results_path = Path(tmp) / "results.json"
            results_path.write_text(json.dumps(_sample_results_v1()), encoding="utf-8")

            config = JobConfig(
                job_id="synth-muted-check",
                report_kind="match",
                as_of=AS_OF,
                fixture_id="SYN-UP-U1",
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
                results_path=str(results_path),
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="muted", now=clock.now(), reason="shadow dry run")

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
            outcome = runner.run(
                "synth-muted-check",
                output_dir=out_dir,
                evaluated_at=POST_MATCH_EVAL,
            )

            self.assertEqual(outcome.status, "completed_muted")
            self.assertTrue(outcome.snapshot_complete)
            self.assertFalse(outcome.report_published)
            self.assertIsNone(outcome.output_html)
            self.assertFalse(out_dir.exists())
            self.assertEqual(
                [stage["stage"] for stage in outcome.stages],
                list(PIPELINE_STAGES),
            )
            self.assertEqual(outcome.stages[-1]["status"], "suppressed")

            # Re-enable the job and verify report publication now succeeds cleanly.
            with JobStore(db_path) as store:
                store.set_job_state(
                    "synth-muted-check",
                    "enabled",
                    now=clock.now(),
                    reason="promote shadow job to live preview",
                )
                history = store.list_state_events("synth-muted-check")
                self.assertEqual([h["state"] for h in history], ["muted", "enabled"])

            enabled_outcome = runner.run(
                "synth-muted-check",
                output_dir=out_dir,
                evaluated_at=POST_MATCH_EVAL,
            )
            self.assertEqual(enabled_outcome.status, "completed")
            self.assertTrue(enabled_outcome.report_published)
            self.assertTrue((out_dir / "index.html").is_file())
            self.assertEqual(collect(out_dir), ["index.html"])

    def test_transient_source_retries_with_bounded_backoff_then_succeeds(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            out_dir = Path(tmp) / "site"
            policy = RetryPolicy(
                max_attempts=4,
                base_delay_seconds=0.5,
                max_delay_seconds=1.0,
                multiplier=2.0,
            )
            config = JobConfig(
                job_id="flaky-schedule-job",
                report_kind="match",
                as_of=AS_OF,
                fixture_id="SYN-UP-U1",
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
                retry_policy=policy,
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="enabled", now=clock.now())

            schedule_attempts = 0
            schedule_payload = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
            request_payload = json.loads(INPUT_PATH.read_text(encoding="utf-8"))

            def flaky_schedule() -> Any:
                nonlocal schedule_attempts
                schedule_attempts += 1
                if schedule_attempts < 3:
                    raise JobSourceError(f"temporary timeout #{schedule_attempts}", retryable=True)
                return schedule_payload

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
            outcome = runner.run(
                "flaky-schedule-job",
                output_dir=out_dir,
                sources_override=[
                    SourceSpec("request", "request", lambda: request_payload, required=True),
                    SourceSpec("schedule", "schedule", flaky_schedule, required=True),
                ],
            )

            self.assertEqual(outcome.status, "completed")
            self.assertEqual(schedule_attempts, 3)
            self.assertEqual(clock.sleeps, [0.5, 1.0])
            self.assertTrue(outcome.snapshot_complete)
            self.assertTrue(outcome.report_published)
            self.assertEqual(collect(out_dir), ["index.html"])

            with JobStore(db_path) as store:
                attempts = store.list_source_attempts(outcome.run_id, source_id="schedule")
                self.assertEqual(len(attempts), 3)
                self.assertEqual([a["status"] for a in attempts], ["failed", "failed", "succeeded"])
                self.assertEqual([a["backoff_seconds"] for a in attempts], [0.5, 1.0, 0.0])

    def test_one_failing_source_quarantines_run_and_never_publishes_snapshot(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            out_dir = Path(tmp) / "site"
            policy = RetryPolicy(
                max_attempts=3,
                base_delay_seconds=0.25,
                max_delay_seconds=0.5,
                multiplier=2.0,
            )
            config = JobConfig(
                job_id="partial-source-guard",
                report_kind="slip",
                as_of=AS_OF,
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
                quotes_path=str(QUOTES_PATH),
                picks=(("SYN-UP-U1", "H"), ("SYN-UP-U2", "A")),
                retry_policy=policy,
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="enabled", now=clock.now())

            request_payload = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
            schedule_payload = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
            quote_attempts = 0

            def dead_quotes() -> Any:
                nonlocal quote_attempts
                quote_attempts += 1
                raise JobSourceError("upstream quote feed unavailable", retryable=True)

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
            outcome = runner.run(
                "partial-source-guard",
                output_dir=out_dir,
                sources_override=[
                    SourceSpec("request", "request", lambda: request_payload, required=True),
                    SourceSpec("schedule", "schedule", lambda: schedule_payload, required=True),
                    SourceSpec("quotes", "quotes", dead_quotes, required=True),
                ],
            )

            self.assertEqual(quote_attempts, 3)
            self.assertEqual(clock.sleeps, [0.25, 0.5])
            self.assertEqual(outcome.status, "quarantined")
            self.assertFalse(outcome.snapshot_complete)
            self.assertFalse(outcome.report_published)
            self.assertFalse(out_dir.exists())

            # Crucially: forecast_runs, predictions, and frozen_slips must remain empty!
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                tables = {
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if "forecast_runs" in tables:
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM forecast_runs").fetchone()[0], 0
                    )
                if "predictions" in tables:
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0], 0
                    )
                if "frozen_slips" in tables:
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM frozen_slips").fetchone()[0], 0
                    )

                snaps = conn.execute("SELECT * FROM job_snapshots").fetchall()
                self.assertEqual(len(snaps), 1)
                self.assertEqual(snaps[0]["status"], "quarantined")
                self.assertEqual(snaps[0]["is_complete"], 0)
                failed = json.loads(snaps[0]["failed_sources"])
                self.assertIn("quotes", failed)
                from courtpitch.webapp import App, Ledger
                app = App(ledger=Ledger(path=db_path), jobs_ledger=Ledger(path=db_path))
                for url in ("/jobs", "/jobs/partial-source-guard"):
                    page = app.respond("GET", url)[2].decode()
                    self.assertTrue("quotes" in page and "quarantined" in page, url)
                raw = app.respond("GET", "/api/jobs/partial-source-guard")[2]
                self.assertEqual(json.loads(raw)["snapshots"][0]["failed_sources"], ["quotes"])

                # Quarantined snapshots cannot be mutated to complete via SQL.
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE job_snapshots SET is_complete = 1, status = 'complete'")
            finally:
                conn.close()

    def test_non_retryable_source_error_quarantines_without_extra_retries(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            config = JobConfig(
                job_id="corrupt-feed-job",
                report_kind="match",
                as_of=AS_OF,
                fixture_id="SYN-UP-U1",
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
                retry_policy=RetryPolicy(max_attempts=4, base_delay_seconds=1.0, max_delay_seconds=4.0),
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="enabled", now=clock.now())

            calls = 0

            def corrupt_schedule() -> Any:
                nonlocal calls
                calls += 1
                raise JobSourceError("schema mismatch: missing kickoff", retryable=False)

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
            outcome = runner.run(
                "corrupt-feed-job",
                sources_override=[
                    SourceSpec(
                        "request",
                        "request",
                        lambda: json.loads(INPUT_PATH.read_text(encoding="utf-8")),
                        required=True,
                    ),
                    SourceSpec("schedule", "schedule", corrupt_schedule, required=True),
                ],
            )
            self.assertEqual(outcome.status, "quarantined")
            self.assertEqual(calls, 1)
            self.assertEqual(clock.sleeps, [])

    def test_slip_pipeline_settlement_respects_cutoff_and_appends_corrections(self) -> None:
        clock = FakeClock(PRE_KICKOFF_NOW)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.sqlite"
            out_dir = Path(tmp) / "slip-site"
            results_path = Path(tmp) / "results.json"

            # Initially include a result observed AFTER early_eval to verify no leakage.
            results_path.write_text(json.dumps(_sample_results_v1()), encoding="utf-8")

            config = JobConfig(
                job_id="parlay-lifecycle-job",
                report_kind="slip",
                as_of=AS_OF,
                input_path=str(INPUT_PATH),
                schedule_path=str(SCHEDULE_PATH),
                quotes_path=str(QUOTES_PATH),
                results_path=str(results_path),
                picks=(("SYN-UP-U1", "H"), ("SYN-UP-U2", "A")),
            )
            with JobStore(db_path) as store:
                store.register_job(config, state="enabled", now=clock.now())

            runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)

            # Run 1: evaluated at 2025-09-06T15:00Z (U1 final H observed at 14:00Z, U2 void not until Sep 7 11:00Z).
            run1 = runner.run(
                "parlay-lifecycle-job",
                output_dir=out_dir,
                evaluated_at="2025-09-06T15:00:00+00:00",
            )
            self.assertEqual(run1.status, "completed")
            self.assertEqual(run1.settlement_summary["slip_status"], "pending")
            self.assertEqual(collect(out_dir), ["index.html"])

            # Run 2: evaluated at 2025-09-07T12:00Z (U2 void now observed -> slip won at 2.00!).
            run2 = runner.run(
                "parlay-lifecycle-job",
                output_dir=out_dir,
                evaluated_at="2025-09-07T12:00:00+00:00",
            )
            self.assertEqual(run2.status, "completed")
            self.assertEqual(run2.settlement_summary["slip_status"], "won")
            self.assertEqual(run2.settlement_summary["settled_quote"], "2.00")

            # Run 3: append a result correction (U1 v2 -> A, supersedes v1 -> slip flips to lost).
            corrected = _sample_results_v1() + [
                {
                    "fixture_id": "SYN-UP-U1",
                    "result_version": 2,
                    "observed_at": "2025-09-07T18:00:00+00:00",
                    "status": "final",
                    "actual_outcome": "A",
                    "home_goals": 1,
                    "away_goals": 2,
                    "supersedes_version": 1,
                    "note": "Official correction",
                }
            ]
            results_path.write_text(json.dumps(corrected), encoding="utf-8")
            run3 = runner.run(
                "parlay-lifecycle-job",
                output_dir=out_dir,
                evaluated_at=POST_MATCH_EVAL,
            )
            self.assertEqual(run3.status, "completed")
            self.assertEqual(run3.settlement_summary["slip_status"], "lost")

            # Prediction settlements are append-only and preserve v1 and v2.
            with JobStore(db_path) as store:
                pred_hist = store.list_prediction_settlements(fixture_id="SYN-UP-U1")
                self.assertEqual([p["settlement_version"] for p in pred_hist], [1, 2])
                self.assertEqual([p["actual_outcome"] for p in pred_hist], ["H", "A"])
                self.assertEqual(pred_hist[1]["supersedes_version"], 1)

            conn = sqlite3.connect(str(db_path))
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM prediction_settlements")
            finally:
                conn.close()


class RunJobCliTest(unittest.TestCase):
    def _cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )

    def test_cli_register_mute_disable_enable_and_demo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.sqlite"
            out_dir = Path(tmp) / "report"

            reg = self._cli(
                "register",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--kind",
                "match",
                "--fixture",
                "SYN-UP-U1",
                "--state",
                "disabled",
                "--json",
            )
            self.assertEqual(reg.returncode, 0, reg.stderr)
            self.assertEqual(json.loads(reg.stdout)["state"], "disabled")

            refused = self._cli(
                "run",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--output-dir",
                str(out_dir),
            )
            self.assertEqual(refused.returncode, 2)
            self.assertIn("disabled", refused.stderr.lower())
            self.assertFalse(out_dir.exists())

            mute = self._cli(
                "set-state",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--state",
                "muted",
                "--reason",
                "quiet mode",
                "--json",
            )
            self.assertEqual(mute.returncode, 0, mute.stderr)

            muted_run = self._cli(
                "run",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--output-dir",
                str(out_dir),
                "--now",
                PRE_KICKOFF_NOW,
                "--json",
            )
            self.assertEqual(muted_run.returncode, 0, muted_run.stderr)
            muted_payload = json.loads(muted_run.stdout)
            self.assertEqual(muted_payload["status"], "completed_muted")
            self.assertFalse(muted_payload["report_published"])
            self.assertFalse(out_dir.exists())

            enable = self._cli(
                "set-state",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--state",
                "enabled",
                "--reason",
                "ready to publish",
            )
            self.assertEqual(enable.returncode, 0, enable.stderr)

            live_run = self._cli(
                "run",
                "--db",
                str(db_path),
                "--job-id",
                "daily-match",
                "--output-dir",
                str(out_dir),
                "--now",
                PRE_KICKOFF_NOW,
                "--json",
            )
            self.assertEqual(live_run.returncode, 0, live_run.stderr)
            live_payload = json.loads(live_run.stdout)
            self.assertEqual(live_payload["status"], "completed")
            self.assertTrue(live_payload["report_published"])
            self.assertEqual(collect(out_dir), ["index.html"])

            # End-to-end demo command
            demo_db = Path(tmp) / "demo.sqlite"
            demo_out = Path(tmp) / "demo-site"
            demo = self._cli(
                "demo",
                "--db",
                str(demo_db),
                "--output-dir",
                str(demo_out),
                "--json",
            )
            self.assertEqual(demo.returncode, 0, demo.stderr)
            demo_payload = json.loads(demo.stdout)
            self.assertEqual(demo_payload["published_run"]["status"], "completed")
            self.assertEqual(demo_payload["muted_run"]["status"], "completed_muted")
            self.assertEqual(collect(demo_out), ["index.html"])

            # Strict owner rule: zero em-dashes in CLI output or HTML
            html = (demo_out / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("\u2014", demo.stdout)
            self.assertNotIn("\u2014", html)


if __name__ == "__main__":
    unittest.main()
