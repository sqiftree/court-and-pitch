#!/usr/bin/env python3
"""Offline CLI for the M5 deterministic job pipeline.

A job is a registered, replayable unit of work that walks the five pipeline
stages (ingest, snapshot, predict, settle, report) against local fixtures.
Every run is recorded in SQLite: registry state, one row per source attempt,
the snapshot outcome, and append only settlement history.

No network access, no credentials, no staking, and no payout calculations.

Examples::

    python3 run_job.py register --db /tmp/jobs.sqlite --job-id daily-match \
        --kind match --fixture SYN-UP-U1 --state enabled --json
    python3 run_job.py set-state --db /tmp/jobs.sqlite --job-id daily-match \
        --state muted --reason "quiet mode" --json
    python3 run_job.py run --db /tmp/jobs.sqlite --job-id daily-match \
        --output-dir /tmp/site --now 2025-09-05T10:00:00+00:00 --json
    python3 run_job.py demo --db /tmp/jobs.sqlite --output-dir /tmp/site --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.forecast import ForecastError, parse_as_of  # noqa: E402
from courtpitch.jobs import (  # noqa: E402
    JOB_STATES,
    JobConfig,
    JobDisabledError,
    JobError,
    JobRunner,
    JobStore,
    RetryPolicy,
)
from courtpitch.parlay import OUTCOMES  # noqa: E402
from courtpitch.slip_store import SlipStoreError  # noqa: E402
from courtpitch.store import StoreError  # noqa: E402

DEFAULT_INPUT = ROOT / "data" / "synthetic_upcoming.json"
DEFAULT_SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
DEFAULT_QUOTES = ROOT / "data" / "synthetic_quotes.json"
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"
DEFAULT_FIXTURE = "SYN-UP-U1"
DEFAULT_CLOCK = "2025-09-05T10:00:00+00:00"
DEMO_PUBLISHED_JOB = "demo-match-published"
DEMO_MUTED_JOB = "demo-match-muted"


class FixedClock:
    """Deterministic clock that advances a little on every reading.

    A pinned ``--now`` keeps job runs reproducible, while the small tick makes
    ordering visible in the ledger without depending on the wall clock.
    """

    def __init__(self, start: Optional[str]) -> None:
        if start is None:
            self.current = datetime.now(timezone.utc)
            self.ticking = False
        else:
            self.current = parse_as_of(start)
            self.ticking = True

    def now(self) -> datetime:
        instant = self.current
        if self.ticking:
            self.current = self.current + timedelta(milliseconds=10)
        return instant

    def sleep(self, seconds: float) -> None:
        if self.ticking:
            self.current = self.current + timedelta(seconds=float(seconds))


def _parse_pick(raw: str) -> List[str]:
    if "=" not in raw:
        raise JobError(f"invalid --pick {raw!r}; expected FIXTURE_ID=H|D|A")
    fixture_id, outcome = raw.split("=", 1)
    fixture_id = fixture_id.strip()
    outcome = outcome.strip().upper()
    if not fixture_id or outcome not in OUTCOMES:
        raise JobError(f"invalid --pick {raw!r}; expected FIXTURE_ID=H|D|A")
    return [fixture_id, outcome]


def _build_config(args: argparse.Namespace) -> JobConfig:
    input_path = Path(args.input).resolve()
    schedule_path = Path(args.schedule).resolve()
    quotes_path = Path(args.quotes).resolve() if args.quotes else None
    if args.quotes is None and args.kind == "slip":
        quotes_path = DEFAULT_QUOTES.resolve()
    results_path = Path(args.results).resolve() if args.results else None
    picks = tuple(tuple(_parse_pick(raw)) for raw in (args.pick or ()))
    if args.kind == "slip" and not picks:
        raise JobError("a slip job needs at least one --pick FIXTURE_ID=H|D|A")
    return JobConfig(
        job_id=args.job_id,
        report_kind=args.kind,
        as_of=args.as_of,
        fixture_id=args.fixture,
        input_path=str(input_path),
        schedule_path=str(schedule_path),
        quotes_path=str(quotes_path) if quotes_path else None,
        results_path=str(results_path) if results_path else None,
        picks=picks,
        retry_policy=RetryPolicy(
            max_attempts=args.max_attempts,
            base_delay_seconds=args.base_delay,
            max_delay_seconds=args.max_delay,
            multiplier=args.multiplier,
        ),
    )


def _outcome_payload(outcome: Any) -> Dict[str, Any]:
    return {
        "job_id": outcome.job_id,
        "run_id": outcome.run_id,
        "status": outcome.status,
        "snapshot_complete": outcome.snapshot_complete,
        "report_published": outcome.report_published,
        "output_html": outcome.output_html,
        "snapshot_hash": outcome.snapshot_hash,
        "stages": list(outcome.stages),
        "settlement_summary": outcome.settlement_summary,
        "failed_sources": list(outcome.failed_sources),
    }


def _execute(
    db_path: Path,
    job_id: str,
    *,
    output_dir: Optional[Path],
    now: Optional[str],
) -> Dict[str, Any]:
    clock = FixedClock(now)
    runner = JobRunner(db_path, clock=clock.now, sleeper=clock.sleep)
    outcome = runner.run(
        job_id,
        output_dir=output_dir,
        evaluated_at=now,
    )
    return _outcome_payload(outcome)


def _json_payload(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True)


# Commands ----------------------------------------------------------------


def _cmd_register(args: argparse.Namespace) -> Dict[str, Any]:
    config = _build_config(args)
    db_path = Path(args.db).resolve()
    with JobStore(db_path) as store:
        info = store.register_job(
            config,
            state=args.state,
            now=parse_as_of(args.now) if args.now else None,
            reason=args.reason,
        )
        history = store.list_state_events(config.job_id)
    return {
        "action": "registered",
        "job_id": info["job_id"],
        "report_kind": info["report_kind"],
        "state": info["state"],
        "reason": info["reason"],
        "updated_at": info["updated_at"],
        "state_events": [event["state"] for event in history],
    }


def _cmd_set_state(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    with JobStore(db_path) as store:
        info = store.set_job_state(
            args.job_id,
            args.state,
            now=parse_as_of(args.now) if args.now else None,
            reason=args.reason,
        )
        history = store.list_state_events(args.job_id)
    return {
        "action": "state-changed",
        "job_id": info["job_id"],
        "state": info["state"],
        "reason": info["reason"],
        "changed": info["changed"],
        "updated_at": info["updated_at"],
        "state_events": [event["state"] for event in history],
    }


def _cmd_run(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    output_dir = Path(args.output_dir).resolve() if args.output_dir else None
    return _execute(db_path, args.job_id, output_dir=output_dir, now=args.now)


def _cmd_demo(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    output_dir = Path(args.output_dir).resolve()
    now = args.now or DEFAULT_CLOCK

    published_config = JobConfig(
        job_id=DEMO_PUBLISHED_JOB,
        report_kind="match",
        as_of=DEFAULT_AS_OF,
        fixture_id=DEFAULT_FIXTURE,
        input_path=str(DEFAULT_INPUT),
        schedule_path=str(DEFAULT_SCHEDULE),
    )
    muted_config = JobConfig(
        job_id=DEMO_MUTED_JOB,
        report_kind="match",
        as_of=DEFAULT_AS_OF,
        fixture_id=DEFAULT_FIXTURE,
        input_path=str(DEFAULT_INPUT),
        schedule_path=str(DEFAULT_SCHEDULE),
    )

    with JobStore(db_path) as store:
        store.register_job(
            published_config,
            state="enabled",
            now=parse_as_of(now),
            reason="demo: live preview",
        )
        store.register_job(
            muted_config,
            state="muted",
            now=parse_as_of(now),
            reason="demo: shadow dry run",
        )

    published = _execute(db_path, DEMO_PUBLISHED_JOB, output_dir=output_dir, now=now)
    muted = _execute(db_path, DEMO_MUTED_JOB, output_dir=output_dir, now=now)
    return {
        "action": "demo",
        "db": str(db_path),
        "output_dir": str(output_dir),
        "published_run": published,
        "muted_run": muted,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline deterministic job pipeline for synthetic 1X2 forecasts."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    register = sub.add_parser("register", help="Register or update a job.")
    register.add_argument("--db", required=True, help="SQLite job ledger path.")
    register.add_argument("--job-id", required=True, dest="job_id", help="Job identifier.")
    register.add_argument(
        "--kind", choices=("match", "slip"), default="match", help="Report kind."
    )
    register.add_argument("--fixture", default=DEFAULT_FIXTURE, help="Match report fixture.")
    register.add_argument(
        "--state", choices=JOB_STATES, default="enabled", help="Initial registry state."
    )
    register.add_argument("--reason", default=None, help="Reason recorded with the state.")
    register.add_argument("--as-of", default=DEFAULT_AS_OF, dest="as_of", help="Cutoff, ISO 8601 with offset.")
    register.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    register.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    register.add_argument("--quotes", default=None, help="Synthetic quotes JSON.")
    register.add_argument("--results", default=None, help="Result revisions JSON.")
    register.add_argument(
        "--pick",
        action="append",
        default=None,
        metavar="FIXTURE_ID=H|D|A",
        help="Slip pick; repeat for a parlay.",
    )
    register.add_argument("--max-attempts", type=int, default=3, dest="max_attempts")
    register.add_argument("--base-delay", type=float, default=0.5, dest="base_delay")
    register.add_argument("--max-delay", type=float, default=8.0, dest="max_delay")
    register.add_argument("--multiplier", type=float, default=2.0)
    register.add_argument("--now", default=None, help="Registry timestamp, ISO 8601 with offset.")
    register.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    set_state = sub.add_parser("set-state", help="Change a job registry state.")
    set_state.add_argument("--db", required=True, help="SQLite job ledger path.")
    set_state.add_argument("--job-id", required=True, dest="job_id", help="Job identifier.")
    set_state.add_argument("--state", required=True, choices=JOB_STATES, help="New state.")
    set_state.add_argument("--reason", default=None, help="Reason recorded with the state.")
    set_state.add_argument("--now", default=None, help="Timestamp, ISO 8601 with offset.")
    set_state.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    run = sub.add_parser("run", help="Run one registered job.")
    run.add_argument("--db", required=True, help="SQLite job ledger path.")
    run.add_argument("--job-id", required=True, dest="job_id", help="Job identifier.")
    run.add_argument("--output-dir", default=None, dest="output_dir", help="Directory for index.html.")
    run.add_argument("--now", default=None, help="Evaluation instant, ISO 8601 with offset.")
    run.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    demo = sub.add_parser("demo", help="End to end published plus muted demo.")
    demo.add_argument("--db", required=True, help="SQLite job ledger path.")
    demo.add_argument("--output-dir", required=True, dest="output_dir", help="Directory for index.html.")
    demo.add_argument("--now", default=None, help="Evaluation instant, ISO 8601 with offset.")
    demo.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    return parser


def _emit(payload: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(_json_payload(payload))
        return
    if payload.get("action") == "demo":
        print(
            "published {published} into {out}; muted {muted} (no report published)".format(
                published=payload["published_run"]["status"],
                out=payload["output_dir"],
                muted=payload["muted_run"]["status"],
            )
        )
        return
    if "status" in payload:
        print(
            "{job} {status}: snapshot_complete={snap} report_published={pub}".format(
                job=payload["job_id"],
                status=payload["status"],
                snap=payload["snapshot_complete"],
                pub=payload["report_published"],
            )
        )
        return
    print(
        "{job} {state}: {reason}".format(
            job=payload["job_id"],
            state=payload["state"],
            reason=payload.get("reason") or "no reason recorded",
        )
    )


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    handler = {
        "register": _cmd_register,
        "set-state": _cmd_set_state,
        "run": _cmd_run,
        "demo": _cmd_demo,
    }[args.command]
    try:
        payload = handler(args)
    except JobDisabledError as error:
        print(f"error: job is disabled: {error}", file=sys.stderr)
        return 2
    except (JobError, StoreError, SlipStoreError, ForecastError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    _emit(payload, getattr(args, "json", False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
