#!/usr/bin/env python3
"""List the static files that may be published from a preview build.

The CI smoke job uses this after running ``build_demo.py``. It prints one
relative path per line and exits 2 with a message on stderr when the build
contains something unsafe. It deliberately has no upload or copy mode.

Usage:
    python3 tools/print_artifact.py --site dist
    python3 tools/print_artifact.py --site dist --match index.html
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.deploy import ArtifactError, collect  # noqa: E402


class Parser(argparse.ArgumentParser):
    def error(self, message):  # pragma: no cover - exercised through the CLI
        self.exit(2, f"{self.prog}: error: unknown argument: {message}\n")


def main(argv=None) -> int:
    parser = Parser(description="Print allowlisted static preview artifacts.")
    parser.add_argument("--site", required=True, help="build output directory")
    parser.add_argument(
        "--match",
        action="append",
        default=[],
        help="list one already-allowlisted relative path (repeatable)",
    )
    args = parser.parse_args(argv)

    try:
        files = collect(args.site, args.match)
    except ArtifactError as exc:
        print(f"print_artifact: {exc}", file=sys.stderr)
        return 2

    for name in files:
        print(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
