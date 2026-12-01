#!/usr/bin/env python3
"""Offline CLI for forecasting upcoming fixtures.

Example:

    python run_forecast.py --input data/synthetic_upcoming.json \
        --as-of 2025-09-01T12:00:00+07:00 --db results.sqlite --json

No network access. All data comes from the JSON file and the frozen results
are written to the SQLite file named by the caller.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from typing import List, Optional

from courtpitch.forecast import (
    ForecastError,
    forecast_upcoming,
    load_forecast_request,
    render_text,
)
from courtpitch.schedule import import_schedule, load_schedule
from courtpitch.store import ForecastStore, StoreError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline forecast of upcoming fixtures from already observed history."
    )
    parser.add_argument(
        "--input",
        required=True,
        help="JSON file containing as_of, history and upcoming.",
    )
    parser.add_argument(
        "--as-of",
        required=True,
        dest="as_of",
        help=(
            "Explicit cutoff time, ISO 8601 with an offset, for example "
            "2025-09-01T12:00:00+07:00."
        ),
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite file for the frozen results. Optional.",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=None,
        help="Laplace smoothing. Defaults to the JSON value or 1.0.",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=None,
        help="Number of most recent fixtures to use. Defaults to the JSON value or all.",
    )
    parser.add_argument(
        "--mode",
        default=None,
        help="Data mode label, for example synthetic. Defaults to the JSON value.",
    )
    parser.add_argument(
        "--schedule",
        default=None,
        help=(
            "JSON list of synthetic schedule revisions. Every prediction is "
            "linked to the newest revision known at --as-of. Requires --db."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print JSON output for agent integration.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        records = None
        if args.schedule:
            if not args.db:
                raise ForecastError(
                    "--schedule requires --db: schedule links are stored in the "
                    "frozen ledger"
                )
            try:
                records = load_schedule(args.schedule)
            except ValueError as error:
                raise ForecastError(str(error)) from error

        request = load_forecast_request(args.input, as_of=args.as_of)
        alpha = args.alpha if args.alpha is not None else request.alpha
        window = args.window if args.window is not None else request.window
        mode = args.mode if args.mode is not None else request.mode

        forecast = forecast_upcoming(
            request.history,
            request.upcoming,
            args.as_of,
            alpha=alpha,
            window=window,
            mode=mode,
        )

        freeze_info = None
        if args.db:
            with ForecastStore(args.db) as store:
                imported = None
                if records is not None:
                    try:
                        imported = import_schedule(store.connection, records)
                    except ValueError as error:
                        raise StoreError(str(error)) from error
                result = store.freeze(forecast, link_schedule=records is not None)
                freeze_info = {
                    "db": args.db,
                    "inserted": result.inserted,
                    "skipped": result.skipped,
                    "prediction_ids": list(result.prediction_ids),
                    "replay": result.replay,
                }
                if imported is not None:
                    freeze_info["schedule"] = {
                        "file": args.schedule,
                        "imported": imported,
                        "revisions": dict(sorted(result.schedule_revisions.items())),
                    }

        if args.as_json:
            payload = forecast.to_payload()
            payload["freeze"] = freeze_info
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(render_text(forecast))
            if freeze_info is not None:
                print(
                    "frozen: inserted={inserted} skipped={skipped} "
                    "replay={replay} db={db}".format(**freeze_info)
                )
                if "schedule" in freeze_info:
                    links = freeze_info["schedule"]
                    print(
                        "schedule: imported={imported} revisions={revisions}".format(
                            imported=links["imported"],
                            revisions=",".join(
                                f"{fixture}={revision}"
                                for fixture, revision in links["revisions"].items()
                            ),
                        )
                    )
        return 0
    except (ForecastError, StoreError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
