"""Scoring and walk-forward evaluation of the outcome baseline.

Metrics are computed per fixture and then averaged, so every match counts once
no matter how many fixtures share a kickoff.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from courtpitch.baseline import OUTCOMES, Prediction, walk_forward
from courtpitch.data import Fixture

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
    """Multiclass Brier score: sum of squared errors across H/D/A."""
    clean = _checked(probs, outcome)
    return sum((clean[o] - (1.0 if o == outcome else 0.0)) ** 2 for o in OUTCOMES)


def rps(probs: Mapping[str, float], outcome: str) -> float:
    """Ordered ranked probability score over H/D/A for three categories.

    Treats home win, then draw, then away win as an ordered scale, the
    convention used for football outcomes. The squared cumulative errors are
    divided by two categories, so a uniform forecast scores 5/18 (0.2778)
    and a perfect forecast scores 0.0.
    """
    clean = _checked(probs, outcome)
    cumulative = 0.0
    error = 0.0
    for o in OUTCOMES:
        cumulative += clean[o] - (1.0 if o == outcome else 0.0)
        if o != OUTCOMES[-1]:
            error += cumulative * cumulative
    return error / (len(OUTCOMES) - 1)


def predicted_outcome(probs: Mapping[str, float]) -> str:
    """Most likely outcome; exact ties fall back to H, then D, then A."""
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
        """empirical rate minus mean probability; None for an empty bin."""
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

    Each fixture contributes its probability once per outcome. Bins include
    their lower edge and exclude their upper edge, except the last bin,
    which includes 1.0. Each nonempty bin reports the mean forecast
    probability and the fraction of fixtures with that outcome. Empty bins
    report None. Invalid probability distributions raise ValueError.
    """
    cells: Dict[str, List[List[Tuple[float, float]]]] = {
        outcome: [[] for _ in range(N_RELIABILITY_BINS)] for outcome in OUTCOMES
    }
    for prediction in predictions:
        outcome = prediction.fixture.result
        probs = _checked(prediction.probs, outcome)
        for outcome_name in OUTCOMES:
            probability = probs[outcome_name]
            cells[outcome_name][_bin_index(probability)].append(
                (probability, 1.0 if outcome == outcome_name else 0.0)
            )
    table: Dict[str, List[ReliabilityBin]] = {}
    for outcome_name in OUTCOMES:
        bins = []
        for index, cell in enumerate(cells[outcome_name]):
            count = len(cell)
            bins.append(
                ReliabilityBin(
                    outcome=outcome_name,
                    low=index / N_RELIABILITY_BINS,
                    high=(index + 1) / N_RELIABILITY_BINS,
                    count=count,
                    mean_prob=(sum(p for p, _ in cell) / count) if count else None,
                    empirical_rate=(sum(hit for _, hit in cell) / count) if count else None,
                )
            )
        table[outcome_name] = bins
    return table


@dataclass(frozen=True)
class Evaluation:
    alpha: float
    window: Optional[int]
    predictions: List[Prediction]
    log_loss: float
    brier: float
    rps: float
    accuracy: float

    @property
    def n(self) -> int:
        return len(self.predictions)


def evaluate(
    fixtures: Iterable[Fixture],
    alpha: float = 1.0,
    window: Optional[int] = None,
) -> Evaluation:
    fixture_list = list(fixtures)
    if not fixture_list:
        raise ValueError("evaluation needs at least one fixture")

    predictions = walk_forward(fixture_list, alpha=alpha, window=window)
    losses: List[Tuple[float, float, float, float]] = []
    for prediction in predictions:
        outcome = prediction.fixture.result
        probs = prediction.probs
        losses.append(
            (
                log_loss(probs, outcome),
                brier(probs, outcome),
                rps(probs, outcome),
                1.0 if predicted_outcome(probs) == outcome else 0.0,
            )
        )

    n = len(losses)
    return Evaluation(
        alpha=alpha,
        window=window,
        predictions=predictions,
        log_loss=sum(row[0] for row in losses) / n,
        brier=sum(row[1] for row in losses) / n,
        rps=sum(row[2] for row in losses) / n,
        accuracy=sum(row[3] for row in losses) / n,
    )
