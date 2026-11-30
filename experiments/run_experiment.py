"""Chronological learning-curve experiment on real Premier League seasons.

Every candidate is a (method, history length) pair.  All candidates are scored
on exactly one validation cohort -- the 380 matches of ``VALIDATION_SEASON`` --
and the winner is the candidate with the lowest mean validation log loss.  Only
after that choice is fixed do we touch the separate holdout season.  The holdout
numbers are reported for every candidate, including the losers, so the selection
cannot be mistaken for a holdout-tuned result.

Raw openfootball JSON stays in the local cache outside the repository; only
aggregate metrics and provenance are written out.  Nothing here feeds the M0
package or the forecast CLI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Protocol, Sequence, Tuple

from courtpitch.evaluate import brier, log_loss

from . import epldata
from .epldata import Match, load_seasons
from .models import DixonColesPoisson, LeagueFrequency, ModelError, PoissonStrength, TeamFrequency
from .splits import HOLDOUT_SEASON, SEASONS, VALIDATION_SEASON, split_matches

HISTORIES: Tuple[int, ...] = (1, 2, 4)

class Predictor(Protocol):
    def fit(self, matches: Sequence[Match]) -> "Predictor": ...

    def predict(self, home: str, away: str) -> Dict[str, float]: ...


ModelFactory = Callable[[], Predictor]

# Baselines first so the report reads from simplest to most complex.
MODEL_FACTORIES: Dict[str, ModelFactory] = {
    LeagueFrequency.name: LeagueFrequency,
    TeamFrequency.name: TeamFrequency,
    PoissonStrength.name: PoissonStrength,
    DixonColesPoisson.name: DixonColesPoisson,
}

REPRODUCTION_COMMAND = "python3 -m experiments.run_experiment --output artifacts/epl_experiment.json"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "artifacts" / "epl_experiment.json"


class ExperimentError(RuntimeError):
    """Raised when the experiment setup would make the comparison invalid."""


@dataclass(frozen=True)
class Score:
    log_loss: float
    brier: float
    n: int

    def as_dict(self) -> Dict[str, float]:
        return {
            "log_loss": round(self.log_loss, 6),
            "brier": round(self.brier, 6),
            "n": self.n,
        }


@dataclass
class Candidate:
    model: str
    history: int
    train_seasons: List[str]
    validation: Score
    holdout: Score
    iterations: Dict[str, int] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.model}/h{self.history}"


def fixture_key(match: Match) -> Tuple[str, object, str, str]:
    return (match.season, match.kickoff, match.home, match.away)


def score_predictions(probs: Sequence[Mapping[str, float]], fixtures: Sequence[Match]) -> Score:
    if len(probs) != len(fixtures):
        raise ExperimentError("prediction count does not match fixture count")
    if not fixtures:
        raise ExperimentError("cannot score an empty fixture list")
    losses = [log_loss(p, m.outcome) for p, m in zip(probs, fixtures)]
    briers = [brier(p, m.outcome) for p, m in zip(probs, fixtures)]
    return Score(
        log_loss=sum(losses) / len(losses),
        brier=sum(briers) / len(briers),
        n=len(fixtures),
    )


def fit_and_score(factory: ModelFactory, train: Sequence[Match], fixtures: Sequence[Match]) -> Tuple[Score, int]:
    model = factory()
    model.fit(train)
    probs = [model.predict(m.home, m.away) for m in fixtures]
    iterations = int(getattr(getattr(model, "params", None), "iterations", 0) or 0)
    return score_predictions(probs, fixtures), iterations


def _validate_history(histories: Iterable[int]) -> Tuple[int, ...]:
    ordered = tuple(histories)
    if not ordered:
        raise ExperimentError("at least one history length is required")
    if len(set(ordered)) != len(ordered):
        raise ExperimentError(f"duplicate history lengths: {ordered!r}")
    if any(h < 1 for h in ordered):
        raise ExperimentError(f"history lengths must be >= 1 season: {ordered!r}")
    return ordered


def run_study(
    all_matches: Sequence[Match],
    histories: Iterable[int] = HISTORIES,
    model_factories: Mapping[str, ModelFactory] | None = None,
    validation_season: str = VALIDATION_SEASON,
    holdout_season: str = HOLDOUT_SEASON,
    seasons: Sequence[str] = SEASONS,
) -> dict:
    """Fit every candidate twice and return metrics plus provenance fields.

    The validation cohort is the same 380 fixtures for every candidate; the
    holdout cohort is likewise shared.  Selection uses validation log loss only.
    """
    histories = _validate_history(histories)
    factories = dict(model_factories or MODEL_FACTORIES)
    if not factories:
        raise ExperimentError("no model factories supplied")
    if validation_season not in seasons or holdout_season not in seasons:
        raise ExperimentError("validation and holdout seasons must be in the season list")
    if seasons.index(validation_season) >= seasons.index(holdout_season):
        raise ExperimentError("validation season must precede the holdout season")

    # Build and check the shared cohorts once, before any fitting.
    validation_fixtures: List[Match] | None = None
    holdout_fixtures: List[Match] | None = None
    validation_keys: set | None = None
    holdout_keys: set | None = None

    candidates: List[Candidate] = []
    for model_name, factory in factories.items():
        for history in histories:
            vtrain, veval = split_matches(all_matches, validation_season, history)
            ttrain, teval = split_matches(all_matches, holdout_season, history)

            vkeys = [fixture_key(m) for m in veval]
            tkeys = [fixture_key(m) for m in teval]
            if validation_keys is None:
                validation_keys, holdout_keys = set(vkeys), set(tkeys)
                validation_fixtures, holdout_fixtures = veval, teval
            elif set(vkeys) != validation_keys or set(tkeys) != holdout_keys:
                raise ExperimentError("candidates were compared on different fixtures")

            validation, v_iterations = fit_and_score(factory, vtrain, veval)
            holdout, t_iterations = fit_and_score(factory, ttrain, teval)
            train_seasons = [s for s in seasons if any(m.season == s for m in vtrain)]
            candidates.append(
                Candidate(
                    model=model_name,
                    history=history,
                    train_seasons=train_seasons,
                    validation=validation,
                    holdout=holdout,
                    iterations={"validation": v_iterations, "holdout": t_iterations},
                )
            )

    if validation_fixtures is None or holdout_fixtures is None:
        raise ExperimentError("no candidates were evaluated")

    selected = min(
        candidates,
        key=lambda c: (c.validation.log_loss, c.validation.brier, c.model, c.history),
    )

    return {
        "experiment": "epl-history-learning-curve",
        "selection_rule": (
            "lowest mean log loss on the shared validation cohort; "
            "ties broken by Brier, then model name, then shorter history"
        ),
        "validation_season": validation_season,
        "holdout_season": holdout_season,
        "histories": list(histories),
        "seasons_used": list(seasons),
        "n_validation": len(validation_fixtures),
        "n_holdout": len(holdout_fixtures),
        "selected": f"{selected.model}/h{selected.history}",
        "candidates": [
            {
                "model": c.model,
                "history": c.history,
                "key": c.key,
                "train_seasons_validation": c.train_seasons,
                "validation": c.validation.as_dict(),
                "holdout": c.holdout.as_dict(),
                "optimizer_iterations": c.iterations,
            }
            for c in candidates
        ],
    }


def provenance(output: Dict[str, object]) -> Dict[str, object]:
    return {
        "experiment": output["experiment"],
        "command": REPRODUCTION_COMMAND,
        "python": platform.python_version(),
        "source": {
            "repo": epldata.SOURCE_REPO,
            "commit": epldata.SOURCE_COMMIT,
            "commit_date": epldata.SOURCE_COMMIT_DATE,
            "seasons_sha256": dict(epldata.SEASON_SHA256),
            "cache_dir": str(epldata.cache_dir()),
            "raw_data_committed": False,
        },
    }


def format_table(output: Mapping[str, object]) -> str:
    rows: List[str] = [
        "Court and Pitch - EPL history learning curve",
        f"validation {output['validation_season']} (n={output['n_validation']}), "
        f"holdout {output['holdout_season']} (n={output['n_holdout']})",
        "selection: lowest validation log loss (holdout never used to choose)",
        "",
        f"{'model':<18}{'hist':>5}{'val logloss':>13}{'val brier':>11}"
        f"{'test logloss':>14}{'test brier':>12}{'test n':>8}  selected",
    ]
    for row in output["candidates"]:  # type: ignore[index]
        mark = "<-" if row["key"] == output["selected"] else ""
        rows.append(
            f"{row['model']:<18}{row['history']:>5}"
            f"{row['validation']['log_loss']:>13.4f}{row['validation']['brier']:>11.4f}"
            f"{row['holdout']['log_loss']:>14.4f}{row['holdout']['brier']:>12.4f}"
            f"{row['holdout']['n']:>8}  {mark}"
        )
    return "\n".join(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chronological EPL learning-curve experiment (offline, local cache only at runtime)."
    )
    parser.add_argument(
        "--histories",
        default=",".join(str(h) for h in HISTORIES),
        help="comma-separated history lengths in seasons (default: 1,2,4)",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="where to write the JSON result (default: artifacts/epl_experiment.json)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="use only the local cache and fail if a pinned season is missing",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        histories = [int(part) for part in args.histories.split(",") if part.strip()]
    except ValueError:
        print("error: --histories must be a comma-separated list of integers", file=sys.stderr)
        return 2
    try:
        matches = load_seasons(list(SEASONS), allow_download=not args.no_download)
        result = run_study(matches, histories=histories)
    except (epldata.SourceError, ExperimentError, ModelError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    payload = provenance(result)
    payload.update(result)
    payload["provenance_sha256"] = hashlib.sha256(
        json.dumps(result, sort_keys=True).encode("utf-8")
    ).hexdigest()
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(format_table(result))
        print(f"\nwrote {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
