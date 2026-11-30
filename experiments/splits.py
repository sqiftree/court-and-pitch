"""Chronological splits for the Premier League learning-curve experiment.

The split is by season label, not by a hand-picked date.  A window is always
the last N *available* seasons strictly before the evaluation season, so a
promoted club cannot appear in training with its future results and no
evaluation fixture can ever enter a fit.
"""

from __future__ import annotations

from typing import Dict, List, Sequence

from .epldata import SEASON_SHA256, Match

# Chronological order of the usable seasons.  2019-20 is absent because the
# pinned upstream file has contradictory dates and one missing halftime score;
# see epldata.py and the report's limitations section.
SEASONS: List[str] = [
    "2016-17",
    "2017-18",
    "2018-19",
    "2020-21",
    "2021-22",
    "2022-23",
    "2023-24",
    "2024-25",
]

VALIDATION_SEASON = "2023-24"
HOLDOUT_SEASON = "2024-25"
WINDOWS = (1, 2, 4, 6)


class SplitError(ValueError):
    pass


def seasons_before(eval_season: str, seasons: Sequence[str] = SEASONS) -> List[str]:
    if eval_season not in seasons:
        raise SplitError(f"unknown evaluation season {eval_season!r}")
    index = seasons.index(eval_season)
    return list(seasons[:index])


def window_seasons(eval_season: str, n_seasons: int, seasons: Sequence[str] = SEASONS) -> List[str]:
    """Last ``n_seasons`` available seasons strictly before ``eval_season``."""
    if n_seasons < 1:
        raise SplitError(f"window must be >= 1 season, got {n_seasons!r}")
    pool = seasons_before(eval_season, seasons)
    if len(pool) < n_seasons:
        raise SplitError(
            f"{eval_season}: need {n_seasons} prior seasons, only {len(pool)} available"
        )
    return pool[-n_seasons:]


def split_matches(
    all_matches: Sequence[Match], eval_season: str, n_seasons: int
) -> tuple[List[Match], List[Match]]:
    train_seasons = window_seasons(eval_season, n_seasons)
    train = [m for m in all_matches if m.season in train_seasons]
    evaluation = [m for m in all_matches if m.season == eval_season]
    if not train:
        raise SplitError(f"{eval_season}: empty training window")
    if len(evaluation) != 380:
        raise SplitError(f"{eval_season}: expected 380 evaluation matches, got {len(evaluation)}")
    train_ids = {(m.season, m.kickoff, m.home, m.away) for m in train}
    overlap = [m for m in evaluation if (m.season, m.kickoff, m.home, m.away) in train_ids]
    if overlap:
        raise SplitError(f"{eval_season}: {len(overlap)} evaluation matches leaked into training")
    if max(m.kickoff for m in train) >= min(m.kickoff for m in evaluation):
        raise SplitError(
            f"{eval_season}: training kickoff is not strictly before the evaluation season"
        )
    return train, evaluation


def window_summary(eval_season: str) -> Dict[int, List[str]]:
    return {n: window_seasons(eval_season, n) for n in WINDOWS}
