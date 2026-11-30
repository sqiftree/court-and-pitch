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


def predicted_outcome(probs: Mapping[str, float]) -> str:
    """Most likely outcome; exact ties fall back to H, then D, then A."""
    clean = _checked(probs, OUTCOMES[0])
    return max(OUTCOMES, key=lambda outcome: (clean[outcome], -OUTCOMES.index(outcome)))


@dataclass(frozen=True)
class Evaluation:
    alpha: float
    window: Optional[int]
    predictions: List[Prediction]
    log_loss: float
    brier: float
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
    losses: List[Tuple[float, float, float]] = []
    for prediction in predictions:
        outcome = prediction.fixture.result
        probs = prediction.probs
        losses.append(
            (
                log_loss(probs, outcome),
                brier(probs, outcome),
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
        accuracy=sum(row[2] for row in losses) / n,
    )
