"""Chronological (walk-forward) home/draw/away frequency baseline.

The model only ever sees results of fixtures that kicked off strictly before
the fixture it is predicting.  Fixtures sharing one kickoff form a simultaneity
group: they all receive the same probabilities, computed from earlier groups
alone, and only then are their results added to the history.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from typing import Deque, Dict, Iterable, List, Mapping, Optional, Sequence

from courtpitch.data import Fixture

OUTCOMES = ("H", "D", "A")


@dataclass(frozen=True)
class Prediction:
    fixture: Fixture
    probs: Dict[str, float]
    history_size: int


def probabilities(counts: Mapping[str, int], alpha: float = 1.0) -> Dict[str, float]:
    """Additive (Laplace) smoothed outcome frequencies."""
    if not 0 < alpha < float('inf'):
        raise ValueError(f"alpha must be finite and > 0, got {alpha!r}")
    unknown = set(counts) - set(OUTCOMES)
    if unknown:
        raise ValueError(f"unknown outcome(s) in counts: {sorted(unknown)}")
    total = sum(counts.get(outcome, 0) for outcome in OUTCOMES) + alpha * len(OUTCOMES)
    return {
        outcome: (counts.get(outcome, 0) + alpha) / total for outcome in OUTCOMES
    }


def _chronological(fixtures: Iterable[Fixture]) -> List[Fixture]:
    return sorted(fixtures, key=lambda fixture: (fixture.kickoff, fixture.fixture_id))


def _simultaneity_groups(ordered: Sequence[Fixture]) -> List[List[Fixture]]:
    groups: List[List[Fixture]] = []
    for fixture in ordered:
        if groups and groups[-1][0].kickoff == fixture.kickoff:
            groups[-1].append(fixture)
        else:
            groups.append([fixture])
    return groups


def walk_forward(
    fixtures: Iterable[Fixture],
    alpha: float = 1.0,
    window: Optional[int] = None,
) -> List[Prediction]:
    """Predict every fixture from earlier results only.

    ``window=None`` uses the whole past; an integer keeps only that many most
    recent results.  Predictions are returned in chronological order.
    """
    if window is not None and window < 1:
        raise ValueError(f"window must be None or >= 1, got {window!r}")

    history: Deque[str] = deque(maxlen=window)
    predictions: List[Prediction] = []

    for group in _simultaneity_groups(_chronological(fixtures)):
        counts = Counter(history)
        group_probs = probabilities(counts, alpha=alpha)
        for fixture in group:
            predictions.append(
                Prediction(fixture=fixture, probs=dict(group_probs), history_size=len(history))
            )
        for fixture in group:
            history.append(fixture.result)

    return predictions