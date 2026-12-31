"""Serve the Court and Pitch read only app on loopback.

    python3 run_app.py
    python3 run_app.py --port 9000 --db results.sqlite

The ledger must exist before the app has anything to show. Build one with
``run_forecast.py --db results.sqlite``. The server never writes, never
opens a network connection, and refuses a non loopback bind unless asked.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from courtpitch.webapp import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    App,
    Ledger,
    WebAppError,
    check_bind,
    make_server,
)


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="run_app.py",
        description="Serve the read only Court and Pitch app on loopback.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind host. Loopback only by default.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port. 0 picks a free one.")
    parser.add_argument("--db", default="results.sqlite", help="SQLite ledger to read.")
    parser.add_argument(
        "--jobs-db",
        default=None,
        help="SQLite job ledger written by jobs.py. Omit to show an empty jobs screen.",
    )
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Permit binding a public interface. Prints a warning first.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        check_bind(args.host, args.allow_non_loopback)
    except WebAppError as error:
        print(f"refused: {error.message}", file=sys.stderr)
        return 2
    if args.host not in {"127.0.0.1", "::1", "localhost"} and args.allow_non_loopback:
        print(
            "warning: the ledger has no authentication; anyone who can reach this port can read it",
            file=sys.stderr,
        )

    db = Path(args.db)
    app = App(
        ledger=Ledger(path=db),
        jobs_ledger=Ledger(path=Path(args.jobs_db)) if args.jobs_db else None,
    )
    try:
        server = make_server(app, host=args.host, port=args.port, allow_non_loopback=args.allow_non_loopback)
    except OSError as error:
        print(f"cannot bind {args.host}:{args.port}: {error}", file=sys.stderr)
        return 2

    host, port = server.server_address[0], server.server_address[1]
    print(f"Court and Pitch {app.version}")
    print(f"ledger   {db}{'' if db.exists() else ' (missing, screens render an empty state)'}")
    if args.jobs_db:
        jobs_db = Path(args.jobs_db)
        print(f"jobs     {jobs_db}{'' if jobs_db.exists() else ' (missing, jobs screen is empty)'}")
    print(f"serving  http://{host}:{port}/")
    print("read only. press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
