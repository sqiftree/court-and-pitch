#!/usr/bin/env python3
"""Run the chronological home/draw/away baseline over a fixture CSV.

Offline, standard library only.  The bundled dataset in data/ is explicitly
synthetic: invented teams, invented scorelines, no external source.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from courtpitch.data import FixtureError, load_fixtures
from courtpitch.evaluate import evaluate

DEFAULT_DATA = Path(__file__).resolve().parent / "data" / "synthetic_fixtures.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chronological home/draw/away baseline evaluated offline on synthetic fixtures."
    )
    parser.add_argument(
        "--data",
        default=str(DEFAULT_DATA),
        help="fixture CSV (default: bundled synthetic dataset)",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=1.0,
        help="Laplace smoothing added to each outcome count (default: 1.0)",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=None,
        help="only use this many most recent results (default: all history)",
    )
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON instead of a table"
    )
    return parser


def format_text(data_path: Path, fixtures, result) -> str:
    groups = len({fixture.kickoff for fixture in fixtures})
    window = "all" if result.window is None else str(result.window)
    lines = [
        "Court and Pitch - chronological H/D/A baseline",
        f"data: {data_path} (explicitly SYNTHETIC fixtures: invented teams and scorelines)",
        f"fixtures: {result.n} across {groups} kickoff groups; alpha={result.alpha}, window={window}",
        "",
        f"{'kickoff':<22}{'home':<19}{'away':<19}{'score':>7}{'actual':>8}"
        f"{'p(H)':>8}{'p(D)':>8}{'p(A)':>8}",
    ]
    for prediction in result.predictions:
        fixture = prediction.fixture
        probs = prediction.probs
        lines.append(
            f"{fixture.kickoff.strftime('%Y-%m-%d %H:%M%z'):<22}"
            f"{fixture.home:<19}{fixture.away:<19}"
            f"{f'{fixture.home_goals}-{fixture.away_goals}':>7}"
            f"{fixture.result:>8}"
            f"{probs['H']:>8.3f}{probs['D']:>8.3f}{probs['A']:>8.3f}"
        )
    lines += [
        "",
        "metrics (walk-forward: each fixture predicted from earlier kickoffs only)",
        f"  fixtures   {result.n}",
        f"  log loss   {result.log_loss:.4f}",
        f"  brier      {result.brier:.4f}",
        f"  rps        {result.rps:.4f}",
        f"  accuracy   {result.accuracy:.4f}",
    ]
    return "\n".join(lines)


def to_json(data_path: Path, fixtures, result) -> str:
    payload = {
        "data": str(data_path),
        "synthetic": True,
        "alpha": result.alpha,
        "window": result.window,
        "n": result.n,
        "kickoff_groups": len({fixture.kickoff for fixture in fixtures}),
        "log_loss": result.log_loss,
        "brier": result.brier,
        "rps": result.rps,
        "accuracy": result.accuracy,
        "fixtures": [
            {
                "fixture_id": prediction.fixture.fixture_id,
                "kickoff": prediction.fixture.kickoff.isoformat(),
                "home": prediction.fixture.home,
                "away": prediction.fixture.away,
                "score": f"{prediction.fixture.home_goals}-{prediction.fixture.away_goals}",
                "actual": prediction.fixture.result,
                "probs": prediction.probs,
            }
            for prediction in result.predictions
        ],
    }
    return json.dumps(payload, indent=2)


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    data_path = Path(args.data).expanduser()

    if not data_path.is_file():
        print(f"error: data file not found: {data_path}", file=sys.stderr)
        return 2

    try:
        fixtures = load_fixtures(data_path)
        result = evaluate(fixtures, alpha=args.alpha, window=args.window)
    except (FixtureError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(to_json(data_path, fixtures, result) if args.json else format_text(data_path, fixtures, result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
