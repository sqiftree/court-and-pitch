"""Deterministic independent Poisson match model for lab experiments.

The model reads completed results only. It uses the league home and away
scoring baselines together with smoothed home and away team attack and
concession rates, then builds an independent Poisson score distribution for
the requested pairing.
"""

from __future__ import annotations

import math
from typing import List, Sequence, Tuple, TypedDict

MIN_FIXTURES = 5
SMOOTHING_MATCHES = 8.0
MAX_GOALS = 5
PROBABILITY_CUTOFF = 40

Result = Tuple[str, str, str, int, int]


def _poisson(mean: float, goals: int) -> float:
    return math.exp(-mean) * mean ** goals / math.factorial(goals)


def _smooth_rate(goals: float, fixtures: int, baseline: float) -> float:
    """Shrink a team rate toward 1.0 with a league baseline prior."""
    return (goals + SMOOTHING_MATCHES * baseline) / (
        (fixtures + SMOOTHING_MATCHES) * baseline
    )


class Prediction(TypedDict):
    home_goals: float
    away_goals: float
    probabilities: Tuple[float, float, float]
    scores: List[Tuple[int, int, float]]
    grid: List[List[float]]


def predict(
    results: Sequence[Result], home: str, away: str
) -> Prediction:
    """Predict the match between ``home`` and ``away``.

    ``results`` contains completed fixtures as
    ``(iso_day, home, away, home_goals, away_goals)`` and is expected to be
    already filtered for the prediction cutoff. Raises ``ValueError`` when
    the home team has fewer than five home fixtures or the visitor has fewer
    than five away fixtures.
    """
    if not results:
        raise ValueError("Insufficient data: results list is empty")

    fixtures: List[Tuple[str, str, float, float]] = []
    for row in results:
        if len(row) != 5:
            raise ValueError("Each result must have five fields")
        _, row_home, row_away, hg, ag = row
        if hg is None or ag is None:
            continue
        fixtures.append((str(row_home), str(row_away), float(hg), float(ag)))

    if not fixtures:
        raise ValueError("Insufficient data: no completed results")

    league_home = math.fsum(fx[2] for fx in fixtures) / len(fixtures)
    league_away = math.fsum(fx[3] for fx in fixtures) / len(fixtures)
    if league_home <= 0.0 or league_away <= 0.0:
        raise ValueError("Insufficient data: league scoring baseline must be positive")

    home_fixtures = [fx for fx in fixtures if fx[0] == home]
    away_fixtures = [fx for fx in fixtures if fx[1] == away]

    if len(home_fixtures) < MIN_FIXTURES:
        raise ValueError(
            f"Insufficient data: {home} has {len(home_fixtures)} home fixtures, "
            f"need at least {MIN_FIXTURES}"
        )
    if len(away_fixtures) < MIN_FIXTURES:
        raise ValueError(
            f"Insufficient data: {away} has {len(away_fixtures)} away fixtures, "
            f"need at least {MIN_FIXTURES}"
        )

    home_scored = math.fsum(fx[2] for fx in home_fixtures)
    home_conceded = math.fsum(fx[3] for fx in home_fixtures)
    away_scored = math.fsum(fx[3] for fx in away_fixtures)
    away_conceded = math.fsum(fx[2] for fx in away_fixtures)

    home_attack = _smooth_rate(home_scored, len(home_fixtures), league_home)
    home_concession = _smooth_rate(home_conceded, len(home_fixtures), league_away)
    away_attack = _smooth_rate(away_scored, len(away_fixtures), league_away)
    away_concession = _smooth_rate(away_conceded, len(away_fixtures), league_home)

    home_goals = league_home * home_attack * away_concession
    away_goals = league_away * away_attack * home_concession

    grid = [
        [
            _poisson(home_goals, i) * _poisson(away_goals, j)
            for j in range(MAX_GOALS + 1)
        ]
        for i in range(MAX_GOALS + 1)
    ]

    home_win: List[float] = []
    draw: List[float] = []
    away_win: List[float] = []
    for i in range(PROBABILITY_CUTOFF):
        for j in range(PROBABILITY_CUTOFF):
            prob = _poisson(home_goals, i) * _poisson(away_goals, j)
            if i > j:
                home_win.append(prob)
            elif i == j:
                draw.append(prob)
            else:
                away_win.append(prob)
    raw = (math.fsum(home_win), math.fsum(draw), math.fsum(away_win))
    total = math.fsum(raw)
    probabilities = (raw[0] / total, raw[1] / total, raw[2] / total)

    ranked = sorted(
        (
            (i, j, grid[i][j])
            for i in range(MAX_GOALS + 1)
            for j in range(MAX_GOALS + 1)
        ),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    scores = [(i, j, prob) for i, j, prob in ranked[:5]]

    return {
        "home_goals": float(home_goals),
        "away_goals": float(away_goals),
        "probabilities": probabilities,
        "scores": scores,
        "grid": grid,
    }
