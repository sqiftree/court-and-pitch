#!/usr/bin/env python3
"""NBA winner baseline on the bundled synthetic sample.

The bundled games are invented (SYNTHETIC). Real results need a licensed
source, so do not quote these numbers as evidence about NBA games. The same
command works with a real CSV that follows the header in
data/synthetic_nba_games.csv.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from courtpitch.nba.evaluate import evaluate
from courtpitch.nba.winner import GameError, load_games

DEFAULT_DATA = Path(__file__).resolve().parent / "data" / "synthetic_nba_games.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="NBA winner baseline (synthetic sample)")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to games CSV")
    parser.add_argument("--alpha", type=float, default=1.0, help="Laplace prior strength")
    parser.add_argument("--window", type=int, default=None, help="use only the last N results")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def payload(args: argparse.Namespace) -> dict:
    games = load_games(args.data)
    result = evaluate(games, alpha=args.alpha, window=args.window)
    reference = result.reference
    if reference is None:  # evaluate() always fills this; guards manual construction
        raise ValueError("evaluation has no reference metrics")
    return {
        "synthetic": True,
        "data": str(args.data),
        "n": result.n,
        "alpha": result.alpha,
        "window": result.window,
        "log_loss": result.log_loss,
        "brier": result.brier,
        "accuracy": result.accuracy,
        "home_rate": result.home_rate,
        "overtime_games": sum(1 for game in games if game.went_to_overtime),
        "reference_probability": reference.probability,
        "reference_log_loss": reference.log_loss,
        "reference_brier": reference.brier,
        "beats_reference": result.log_loss < reference.log_loss,
    }


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = payload(args)
    except (OSError, GameError, ValueError) as error:
        print(f"error: {error}")
        return 1

    if args.json:
        print(json.dumps(data, sort_keys=True))
        return 0

    print("NBA winner baseline (SYNTHETIC sample, invented games)")
    print(f"data: {data['data']}")
    print(f"games: {data['n']} (overtime: {data['overtime_games']})")
    print(f"alpha: {data['alpha']}")
    print(f"window: {data['window'] if data['window'] is not None else 'all history'}")
    print(f"log loss: {data['log_loss']:.4f}")
    print(f"brier: {data['brier']:.4f}")
    print(f"accuracy: {data['accuracy']:.4f}")
    print(f"home win rate: {data['home_rate']:.4f}")
    print(
        "reference (constant "
        f"{data['reference_probability']:.4f} each side): "
        f"log loss {data['reference_log_loss']:.4f}, "
        f"brier {data['reference_brier']:.4f}"
    )
    if not data["beats_reference"]:
        print("this cohort has no signal over the constant reference")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
