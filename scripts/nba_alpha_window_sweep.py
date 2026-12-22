#!/usr/bin/env python3
"""Grid sweep of alpha and window for the NBA winner baseline (synthetic only).

The bundled 32-game sample is invented, so any "best" cell here is a pipeline
demonstration, not a tuning result. The point of the sweep is to have a
reproducible number next to every candidate before anyone argues for changing
the defaults, which the model card forbids doing on a single fold's whim.

Prints one line per (alpha, window) cell, or one JSON array with --json. Same
games, same walk-forward code, same metric functions as run_nba_winner.py.
The reference floor is a constant 0.5/0.5 scored on the same games with the
same metric code. No em dash in any output line.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
for entry in (str(ROOT), str(REPO_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from courtpitch.nba.evaluate import evaluate, log_loss  # noqa: E402
from courtpitch.nba.winner import GameError, load_games, walk_forward  # noqa: E402

DEFAULT_DATA = ROOT.parent / "data" / "synthetic_nba_games.csv"

# Grid kept small and honest: a 32-game cohort cannot support a finer search.
ALPHAS = (0.5, 1.0, 2.0, 4.0)
WINDOWS = (None, 10, 20)


def rows(data_path: Path) -> list:
    games = load_games(data_path)
    predictions = walk_forward(games)
    reference_log_loss = sum(
        log_loss({"H": 0.5, "A": 0.5}, prediction.game.result)
        for prediction in predictions
    ) / len(predictions)
    out = []
    for alpha in ALPHAS:
        for window in WINDOWS:
            result = evaluate(games, alpha=alpha, window=window)
            out.append(
                {
                    "alpha": alpha,
                    "window": window,
                    "n": result.n,
                    "log_loss": result.log_loss,
                    "brier": result.brier,
                    "accuracy": result.accuracy,
                    "beats_reference": result.log_loss < reference_log_loss,
                }
            )
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="alpha/window grid sweep for the NBA winner baseline"
    )
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to games CSV")
    parser.add_argument("--json", action="store_true", help="print one JSON array")
    args = parser.parse_args(argv)
    try:
        table = rows(Path(args.data))
    except (OSError, GameError, ValueError) as error:
        print(f"error: {error}")
        return 1

    if args.json:
        print(json.dumps(table, sort_keys=True))
        return 0

    print("alpha/window sweep (SYNTHETIC sample, invented games)")
    print(f"reference log loss floor: {math.log(2):.4f} (constant 0.5)")
    for row in table:
        window = row["window"] if row["window"] is not None else "all"
        print(
            "alpha "
            f"{row['alpha']:<4} window {str(window):<4} "
            f"log_loss {row['log_loss']:.4f} brier {row['brier']:.4f} "
            f"acc {row['accuracy']:.4f} beats_ref {row['beats_reference']}"
        )
    print("invented scores carry no real signal; do not tune on this cohort")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
