"""Scoring and walk-forward evaluation of the NBA winner baseline.

Metrics are computed per game and then averaged, so every game counts once
no matter how many games share a tipoff. Outcomes are home win or away win
only; there is no draw class.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from courtpitch.nba.winner import OUTCOMES, Game, Prediction, walk_forward

PROB_SUM_TOLERANCE = 1e-9


def _checked(probs: Mapping[str, float], outcome: str) -> Dict[str, float]:
    missing = [o for o in OUTCOMES if o not in probs]
    if missing:
        raise ValueError(f"probabilities missing outcome(s): {', '.join(missing)}")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    clean = {o: float(probs[o]) for o in OUTCOMES}
    if any(not math.isfinite(p) for p in clean.values()):
        raise ValueError(f"probabilities must be finite numbers, got {clean}")
    if any(p < 0 for p in clean.values()):
        raise ValueError(f"probabilities must be >= 0, got {clean}")
    total = sum(clean.values())
    if abs(total - 1.0) > PROB_SUM_TOLERANCE:
        raise ValueError(f"probabilities must sum to 1, got {total!r}")
    return clean


def log_loss(probs: Mapping[str, float], outcome: str, eps: float = 1e-15) -> float:
    """Negative log likelihood of the observed outcome, clipped at ``eps``."""
    if not 0 < eps < 1:
        raise ValueError(f"eps must be in (0, 1), got {eps!r}")
    clean = _checked(probs, outcome)
    return -math.log(max(clean[outcome], eps))


def brier(probs: Mapping[str, float], outcome: str) -> float:
    """Binary Brier score: sum of squared errors across home win and away win."""
    clean = _checked(probs, outcome)
    return sum((clean[o] - (1.0 if o == outcome else 0.0)) ** 2 for o in OUTCOMES)


def predicted_outcome(probs: Mapping[str, float]) -> str:
    """Most likely outcome; an exact tie falls back to H."""
    clean = _checked(probs, OUTCOMES[0])
    return max(OUTCOMES, key=lambda outcome: (clean[outcome], -OUTCOMES.index(outcome)))


@dataclass(frozen=True)
class ReliabilityBin:
    """One calibration bin: mean forecast probability vs empirical rate."""

    outcome: str
    low: float
    high: float
    count: int
    mean_prob: Optional[float]
    empirical_rate: Optional[float]

    @property
    def calibration_gap(self) -> Optional[float]:
        """Empirical rate minus mean probability; None for an empty bin."""
        if self.mean_prob is None or self.empirical_rate is None:
            return None
        return self.empirical_rate - self.mean_prob


N_RELIABILITY_BINS = 10


def _bin_index(probability: float) -> int:
    return min(int(probability * N_RELIABILITY_BINS), N_RELIABILITY_BINS - 1)


def reliability_table(
    predictions: Iterable[Prediction],
) -> Dict[str, List[ReliabilityBin]]:
    """Calibration bins per outcome across walk-forward predictions.

    Bins include their lower edge and exclude their upper edge, except the
    last bin, which includes 1.0. Empty bins report None. Invalid
    probability distributions raise ValueError.
    """
    cells: Dict[str, List[List[Tuple[float, float]]]] = {
        outcome: [[] for _ in range(N_RELIABILITY_BINS)] for outcome in OUTCOMES
    }
    for prediction in predictions:
        outcome = prediction.game.result
        probs = _checked(prediction.probs, outcome)
        for outcome_name in OUTCOMES:
            probability = probs[outcome_name]
            cells[outcome_name][_bin_index(probability)].append(
                (probability, 1.0 if outcome == outcome_name else 0.0)
            )

    table: Dict[str, List[ReliabilityBin]] = {}
    for outcome_name in OUTCOMES:
        table[outcome_name] = []
        for index, cell in enumerate(cells[outcome_name]):
            low = index / N_RELIABILITY_BINS
            high = (index + 1) / N_RELIABILITY_BINS
            if cell:
                count = len(cell)
                mean_prob = sum(p for p, _ in cell) / count
                empirical_rate = sum(y for _, y in cell) / count
            else:
                count, mean_prob, empirical_rate = 0, None, None
            table[outcome_name].append(
                ReliabilityBin(
                    outcome=outcome_name,
                    low=low,
                    high=high,
                    count=count,
                    mean_prob=mean_prob,
                    empirical_rate=empirical_rate,
                )
            )
    return table


CONSTANT_PROBABILITY = 0.5


def constant_probs(probability: float = CONSTANT_PROBABILITY) -> Dict[str, float]:
    """Reference forecast that ignores history: the same number for both sides."""
    if not 0 < probability < 1:
        raise ValueError(f"probability must be in (0, 1), got {probability!r}")
    return {outcome: probability for outcome in OUTCOMES}


@dataclass(frozen=True)
class ReferenceMetrics:
    """Scores of a forecast that carries no information, for comparison only."""

    probability: float
    n: int
    log_loss: float
    brier: float
    accuracy: float


def reference_metrics(
    predictions: Iterable[Prediction],
    probability: float = CONSTANT_PROBABILITY,
) -> ReferenceMetrics:
    """Score a constant forecast on the same games the model was scored on.

    Same games, same metric code, so the comparison is like for like. This is
    a floor, not a target: a model that cannot beat it has no signal on this
    cohort, and the CLI says so instead of only asserting it in prose.
    """
    probs = constant_probs(probability)
    predictions = list(predictions)
    if not predictions:
        raise ValueError("no predictions to compare against")
    n = len(predictions)
    outcomes = [prediction.game.result for prediction in predictions]
    return ReferenceMetrics(
        probability=probability,
        n=n,
        log_loss=sum(log_loss(probs, outcome) for outcome in outcomes) / n,
        brier=sum(brier(probs, outcome) for outcome in outcomes) / n,
        accuracy=sum(
            1.0 if predicted_outcome(probs) == outcome else 0.0 for outcome in outcomes
        )
        / n,
    )


@dataclass(frozen=True)
class Evaluation:
    alpha: float
    window: Optional[int]
    n: int
    log_loss: float
    brier: float
    accuracy: float
    home_rate: float
    predictions: Tuple[Prediction, ...]
    reference: Optional[ReferenceMetrics] = None


def evaluate(
    games: Iterable[Game],
    alpha: float = 1.0,
    window: Optional[int] = None,
) -> Evaluation:
    games = list(games)
    if not games:
        raise ValueError("no games to evaluate")
    predictions = walk_forward(games, alpha=alpha, window=window)
    n = len(predictions)
    actuals = [prediction.game.result for prediction in predictions]
    return Evaluation(
        alpha=alpha,
        window=window,
        n=n,
        log_loss=sum(
            log_loss(prediction.probs, actual)
            for prediction, actual in zip(predictions, actuals)
        )
        / n,
        brier=sum(
            brier(prediction.probs, actual)
            for prediction, actual in zip(predictions, actuals)
        )
        / n,
        accuracy=sum(
            1.0 if predicted_outcome(prediction.probs) == actual else 0.0
            for prediction, actual in zip(predictions, actuals)
        )
        / n,
        home_rate=sum(1 for actual in actuals if actual == "H") / n,
        predictions=tuple(predictions),
        reference=reference_metrics(predictions),
    )
