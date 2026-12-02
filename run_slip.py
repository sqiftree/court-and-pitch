#!/usr/bin/env python3
"""Offline CLI for freezing, settling, correcting, and replaying synthetic 1X2 slips.

All persistence happens locally in SQLite via ``ForecastStore`` and ``SlipStore``.
No network access, no credentials, no staking, and no payout calculations.

Examples::

    python3 run_slip.py demo-lifecycle --db /tmp/slip-demo.sqlite --output-dir /tmp/slip-site
    python3 run_slip.py freeze --db /tmp/slip.sqlite --pick SYN-UP-U1=H --pick SYN-UP-U2=A
    python3 run_slip.py show --db /tmp/slip.sqlite --slip-id <SLIP_ID> --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.forecast import (  # noqa: E402
    ForecastError,
    forecast_upcoming,
    load_forecast_request,
)
from courtpitch.parlay import (  # noqa: E402
    DEFAULT_RULE_VERSION,
    OUTCOMES,
    ParlayError,
    ParlaySlip,
    build_fixture_options,
    load_synthetic_quotes,
)
from courtpitch.schedule import load_schedule  # noqa: E402
from courtpitch.settlement import MatchResultRevision, SettlementError  # noqa: E402
from courtpitch.slip_store import SlipStore, SlipStoreError  # noqa: E402
from courtpitch.store import ForecastStore, StoreError  # noqa: E402

DEFAULT_INPUT = ROOT / "data" / "synthetic_upcoming.json"
DEFAULT_SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
DEFAULT_QUOTES = ROOT / "data" / "synthetic_quotes.json"
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"
DEFAULT_BEFORE_KICKOFF = "2025-09-05T10:00:00+00:00"


def _parse_pick(raw: str) -> Tuple[str, str]:
    if "=" not in raw:
        raise ParlayError(f"invalid --pick {raw!r}; expected FIXTURE_ID=H|D|A")
    fixture_id, outcome = raw.split("=", 1)
    fixture_id = fixture_id.strip()
    outcome = outcome.strip().upper()
    if not fixture_id or outcome not in OUTCOMES:
        raise ParlayError(f"invalid --pick {raw!r}; expected FIXTURE_ID=H|D|A")
    return fixture_id, outcome


def _cmd_freeze(args: argparse.Namespace) -> Dict[str, Any]:
    input_path = Path(args.input).resolve()
    schedule_path = Path(args.schedule).resolve()
    quotes_path = Path(args.quotes).resolve()
    db_path = Path(args.db).resolve()

    request = load_forecast_request(input_path, as_of=args.as_of)
    forecast = forecast_upcoming(
        request.history,
        request.upcoming,
        args.as_of,
        alpha=request.alpha,
        window=request.window,
        mode=request.mode,
    )
    schedule_records = load_schedule(schedule_path)
    quotes = load_synthetic_quotes(quotes_path)

    with ForecastStore(db_path) as fstore:
        fresult = fstore.freeze(
            forecast,
            frozen_at=args.frozen_at,
            schedule_records=schedule_records,
        )

    options = build_fixture_options(
        forecast,
        quotes,
        schedule_revisions=fresult.schedule_revisions,
    )
    options_by_id = {option.fixture_id: option for option in options}

    picks = [_parse_pick(item) for item in args.pick]
    slip = ParlaySlip()
    for fixture_id, outcome in picks:
        if fixture_id not in options_by_id:
            raise ParlayError(f"fixture {fixture_id!r} not found in forecast upcoming list")
        slip.select(options_by_id[fixture_id], outcome)
    slip.mark_reviewed()

    with SlipStore(db_path) as store:
        result = store.freeze_slip(
            slip,
            cutoff=args.cutoff,
            frozen_at=args.frozen_at,
            rule_version=args.rule_version,
        )

    return {
        "db": str(db_path),
        "inserted": result.inserted,
        "skipped": result.skipped,
        "slip": result.slip.to_payload(),
    }


def _cmd_record_result(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    revision = MatchResultRevision(
        fixture_id=args.fixture,
        result_version=args.version,
        observed_at=args.observed_at,
        status=args.status,
        actual_outcome=args.outcome,
        home_goals=args.home_goals,
        away_goals=args.away_goals,
        void_reason=args.void_reason,
        supersedes_version=args.supersedes,
        note=args.note,
    )
    with SlipStore(db_path) as store:
        outcome = store.record_result(revision)
    return {
        "db": str(db_path),
        "inserted": outcome.inserted,
        "skipped": outcome.skipped,
        "revision": outcome.revision.to_payload(),
    }


def _cmd_settle(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    with SlipStore(db_path) as store:
        outcome = store.settle_slip(
            args.slip_id,
            evaluated_at=args.evaluated_at,
        )
    return {
        "db": str(db_path),
        "settlement_version": outcome.settlement_version,
        "supersedes_version": outcome.supersedes_version,
        "evaluated_at": outcome.evaluated_at,
        "inserted": outcome.inserted,
        "skipped": outcome.skipped,
        "settlement": outcome.settlement.to_payload(),
    }


def _cmd_show(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    with SlipStore(db_path) as store:
        report = store.load_replay_report(
            args.slip_id,
            settlement_version=args.version,
        )
    return {"db": str(db_path), **report}


def _cmd_demo_lifecycle(args: argparse.Namespace) -> Dict[str, Any]:
    db_path = Path(args.db).resolve()
    input_path = Path(args.input).resolve()
    schedule_path = Path(args.schedule).resolve()
    quotes_path = Path(args.quotes).resolve()

    # 1. Freeze Alpha (H, 2.00) + Delta (A, 1.50) before both kickoffs.
    request = load_forecast_request(input_path, as_of=DEFAULT_AS_OF)
    forecast = forecast_upcoming(
        request.history,
        request.upcoming,
        DEFAULT_AS_OF,
        alpha=request.alpha,
        window=request.window,
        mode=request.mode,
    )
    schedule_records = load_schedule(schedule_path)
    quotes = load_synthetic_quotes(quotes_path)

    with ForecastStore(db_path) as fstore:
        fresult = fstore.freeze(
            forecast,
            frozen_at=DEFAULT_BEFORE_KICKOFF,
            schedule_records=schedule_records,
        )

    options = build_fixture_options(
        forecast,
        quotes,
        schedule_revisions=fresult.schedule_revisions,
    )
    by_id = {option.fixture_id: option for option in options}
    slip = ParlaySlip()
    slip.select(by_id["SYN-UP-U1"], "H")
    slip.select(by_id["SYN-UP-U2"], "A")
    slip.mark_reviewed()

    with SlipStore(db_path) as store:
        frozen = store.freeze_slip(
            slip,
            cutoff=DEFAULT_AS_OF,
            frozen_at=DEFAULT_BEFORE_KICKOFF,
        )
        slip_id = frozen.slip.slip_id

        # 2. Delta void, Alpha still pending -> settlement rev 1: pending.
        store.record_result(
            MatchResultRevision(
                fixture_id="SYN-UP-U2",
                result_version=1,
                observed_at="2025-09-07T11:00:00+00:00",
                status="void",
                actual_outcome=None,
                void_reason="Match abandoned due to waterlogged pitch",
            )
        )
        s1 = store.settle_slip(slip_id, evaluated_at="2025-09-07T11:05:00+00:00")

        # 3. Alpha wins (v1) -> settlement rev 2: won (settled 2.00, original 3.00).
        store.record_result(
            MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="final",
                actual_outcome="H",
                home_goals=2,
                away_goals=1,
                note="Initial full-time report",
            )
        )
        s2 = store.settle_slip(slip_id, evaluated_at="2025-09-07T14:05:00+00:00")

        # 4. Alpha corrected (v2 supersedes v1 -> away win) -> settlement rev 3: lost.
        store.record_result(
            MatchResultRevision(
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
        )
        s3 = store.settle_slip(slip_id, evaluated_at="2025-09-07T18:05:00+00:00")

    output_html: Optional[str] = None
    if args.output_dir:
        out_dir = Path(args.output_dir).resolve()
        built = subprocess.run(
            [
                sys.executable,
                str(ROOT / "build_slip_demo.py"),
                "--output-dir", str(out_dir),
                "--db", str(db_path),
                "--slip-id", slip_id,
                "--input", str(input_path),
                "--schedule", str(schedule_path),
                "--quotes", str(quotes_path),
                "--as-of", DEFAULT_AS_OF,
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if built.returncode != 0:
            raise SlipStoreError(built.stderr.strip() or built.stdout.strip())
        output_html = str(out_dir / "index.html")

    return {
        "db": str(db_path),
        "slip_id": slip_id,
        "cutoff": frozen.slip.cutoff,
        "frozen_at": frozen.slip.frozen_at,
        "replay": frozen.slip.replay,
        "original_quote": frozen.slip.combined_quote_display,
        "revisions": [
            {
                "version": s1.settlement_version,
                "status": s1.settlement.status,
                "settled_quote": s1.settlement.settled_quote_display,
            },
            {
                "version": s2.settlement_version,
                "status": s2.settlement.status,
                "settled_quote": s2.settlement.settled_quote_display,
            },
            {
                "version": s3.settlement_version,
                "status": s3.settlement.status,
                "settled_quote": s3.settlement.settled_quote_display,
            },
        ],
        "output_html": output_html,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline synthetic 1X2 parlay slip lifecycle CLI (SQLite ledger)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_freeze = sub.add_parser("freeze", help="Freeze a reviewed 1X2 slip to SQLite.")
    p_freeze.add_argument("--db", required=True, help="SQLite ledger path.")
    p_freeze.add_argument("--pick", action="append", required=True, help="FIXTURE_ID=H|D|A (repeatable).")
    p_freeze.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    p_freeze.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    p_freeze.add_argument("--quotes", default=str(DEFAULT_QUOTES), help="Synthetic quotes JSON.")
    p_freeze.add_argument("--as-of", default=DEFAULT_AS_OF, dest="as_of", help="Forecast cutoff (ISO 8601 with offset).")
    p_freeze.add_argument("--cutoff", default=DEFAULT_AS_OF, help="Slip freeze cutoff (ISO 8601 with offset).")
    p_freeze.add_argument("--frozen-at", default=DEFAULT_BEFORE_KICKOFF, dest="frozen_at", help="Explicit UTC freeze clock.")
    p_freeze.add_argument("--rule-version", default=DEFAULT_RULE_VERSION, dest="rule_version", help="Settlement rule version.")
    p_freeze.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_res = sub.add_parser("record-result", help="Append a match result or correction revision.")
    p_res.add_argument("--db", required=True, help="SQLite ledger path.")
    p_res.add_argument("--fixture", required=True, help="Fixture ID.")
    p_res.add_argument("--version", type=int, required=True, help="Positive result version integer.")
    p_res.add_argument("--observed-at", required=True, dest="observed_at", help="Observation time (ISO 8601 with offset).")
    p_res.add_argument("--status", required=True, choices=("pending", "postponed", "final", "void"))
    p_res.add_argument("--outcome", default=None, choices=("H", "D", "A"))
    p_res.add_argument("--home-goals", type=int, default=None, dest="home_goals")
    p_res.add_argument("--away-goals", type=int, default=None, dest="away_goals")
    p_res.add_argument("--void-reason", default=None, dest="void_reason")
    p_res.add_argument("--supersedes", type=int, default=None)
    p_res.add_argument("--note", default=None)
    p_res.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_settle = sub.add_parser("settle", help="Evaluate and append a settlement revision for a frozen slip.")
    p_settle.add_argument("--db", required=True, help="SQLite ledger path.")
    p_settle.add_argument("--slip-id", required=True, dest="slip_id", help="Frozen slip ID.")
    p_settle.add_argument("--evaluated-at", required=True, dest="evaluated_at", help="Evaluation timestamp (ISO 8601 with offset).")
    p_settle.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_show = sub.add_parser("show", help="Load a frozen slip and its settlement history by slip ID.")
    p_show.add_argument("--db", required=True, help="SQLite ledger path.")
    p_show.add_argument("--slip-id", required=True, dest="slip_id", help="Frozen slip ID.")
    p_show.add_argument("--version", type=int, default=None, help="Specific settlement revision to inspect.")
    p_show.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_demo = sub.add_parser(
        "demo-lifecycle",
        help="Run the Alpha 2.00 + Delta 1.50 offline acceptance story end-to-end.",
    )
    p_demo.add_argument("--db", required=True, help="SQLite ledger path.")
    p_demo.add_argument("--output-dir", default=None, dest="output_dir", help="Optional standalone HTML output directory.")
    p_demo.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    p_demo.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    p_demo.add_argument("--quotes", default=str(DEFAULT_QUOTES), help="Synthetic quotes JSON.")
    p_demo.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "freeze":
            payload = _cmd_freeze(args)
        elif args.command == "record-result":
            payload = _cmd_record_result(args)
        elif args.command == "settle":
            payload = _cmd_settle(args)
        elif args.command == "show":
            payload = _cmd_show(args)
        elif args.command == "demo-lifecycle":
            payload = _cmd_demo_lifecycle(args)
        else:  # pragma: no cover
            raise SlipStoreError(f"unknown command: {args.command}")
    except (
        ForecastError,
        ParlayError,
        SettlementError,
        StoreError,
        SlipStoreError,
        ValueError,
        OSError,
        sqlite3.Error,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if args.command == "demo-lifecycle":
            print(f"slip_id: {payload['slip_id']}")
            print(f"db: {payload['db']}")
            print(f"cutoff (UTC): {payload['cutoff']}")
            print(f"original combined quote: {payload['original_quote']}")
            for rev in payload["revisions"]:
                sq = rev["settled_quote"] or "not shown"
                print(f"  settlement rev {rev['version']}: {rev['status']} (settled quote: {sq})")
            if payload["output_html"]:
                print(f"html report: {payload['output_html']}")
        elif args.command == "freeze":
            slip = payload["slip"]
            print(
                f"slip_id: {slip['slip_id']} (combined quote: {slip['combined_quote_display'] or 'none'}, "
                f"replay={slip['replay']}, inserted={payload['inserted']})"
            )
        elif args.command == "settle":
            s = payload["settlement"]
            print(
                f"settlement rev {payload['settlement_version']}: {s['status']} "
                f"(original={s['original_combined_quote_display'] or 'none'}, "
                f"settled={s['settled_quote_display'] or 'none'})"
            )
        elif args.command == "show":
            slip = payload["slip"]
            cur = payload["current_settlement"]
            print(
                f"slip_id: {slip['slip_id']} | status: {cur['status']} | "
                f"original: {slip['combined_quote_display'] or 'none'} | "
                f"settled: {cur['settled_quote_display'] or 'none'} | "
                f"revisions: {len(payload['settlement_history'])}"
            )
        else:
            rev = payload["revision"]
            print(
                f"recorded {rev['fixture_id']} v{rev['result_version']} "
                f"({rev['status']}, inserted={payload['inserted']})"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
