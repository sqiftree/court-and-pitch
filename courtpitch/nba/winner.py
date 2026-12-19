"""NBA winner baseline: chronological home/away class frequencies.

Overtime is part of the final result, so an overtime game counts as a normal
home win or away win. The model never predicts point totals: football goal
distributions are not reused here (docs/PRD.md, M3).

The model only ever sees finals of games that tipped off strictly before the
game it is predicting. Games sharing one tipoff form a simultaneity group:
they all receive the same probabilities, computed from earlier games alone,
and only then are their results added to the history.
"""

from __future__ import annotations

import csv
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Deque, Dict, Iterable, List, Mapping, Optional, Sequence, Union

OUTCOMES = ("H", "A")
REGULATION_PERIODS = 4
GAME_COLUMNS = (
    "game_id",
    "tipoff",
    "home",
    "away",
    "home_points",
    "away_points",
    "periods",
)


class GameError(ValueError):
    """Raised when the game source cannot be trusted as-is."""


@dataclass(frozen=True)
class Game:
    game_id: str
    tipoff: datetime
    home: str
    away: str
    home_points: int
    away_points: int
    periods: int = REGULATION_PERIODS

    @property
    def went_to_overtime(self) -> bool:
        return self.periods > REGULATION_PERIODS

    @property
    def result(self) -> str:
        if self.home_points == self.away_points:
            raise GameError(f"game {self.game_id!r}: final score must not be tied")
        return "H" if self.home_points > self.away_points else "A"


def _parse_int(value: str, column: str, line: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise GameError(f"line {line}: {column} must be an integer, got {value!r}")
    if parsed < 0:
        raise GameError(f"line {line}: {column} must be >= 0, got {parsed}")
    return parsed


def load_games(path: Union[str, Path]) -> List[Game]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in GAME_COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise GameError(f"missing column(s): {', '.join(missing)}")

        games: List[Game] = []
        seen_ids = set()
        for line, row in enumerate(reader, start=2):
            tipoff_text = row["tipoff"].strip()
            try:
                tipoff = datetime.fromisoformat(tipoff_text)
            except ValueError:
                raise GameError(f"line {line}: tipoff is not ISO 8601: {tipoff_text!r}")
            if tipoff.tzinfo is None or tipoff.utcoffset() is None:
                raise GameError(
                    f"line {line}: tipoff must include a UTC offset, got {tipoff_text!r}"
                )

            game_id = row["game_id"].strip()
            home = row["home"].strip()
            away = row["away"].strip()
            if not game_id:
                raise GameError(f"line {line}: game_id must not be blank")
            if game_id in seen_ids:
                raise GameError(f"line {line}: duplicate game_id {game_id!r}")
            if not home or not away:
                raise GameError(f"line {line}: home and away must both be named")
            if home == away:
                raise GameError(f"line {line}: home and away are the same team ({home!r})")

            home_points = _parse_int(row["home_points"], "home_points", line)
            away_points = _parse_int(row["away_points"], "away_points", line)
            if home_points == away_points:
                raise GameError(f"line {line}: final score must not be tied (NBA has no draws)")
            periods = _parse_int(row["periods"], "periods", line)
            if periods < REGULATION_PERIODS:
                raise GameError(
                    f"line {line}: periods must be >= {REGULATION_PERIODS}, got {periods}"
                )

            game = Game(
                game_id=game_id,
                tipoff=tipoff,
                home=home,
                away=away,
                home_points=home_points,
                away_points=away_points,
                periods=periods,
            )
            seen_ids.add(game_id)
            games.append(game)
    return games


@dataclass(frozen=True)
class Prediction:
    game: Game
    probs: Dict[str, float]
    history_size: int


def probabilities(counts: Mapping[str, int], alpha: float = 1.0) -> Dict[str, float]:
    """Additive (Laplace) smoothed home/away frequencies with a positive prior."""
    if not 0 < alpha < float("inf"):
        raise ValueError(f"alpha must be finite and > 0, got {alpha!r}")
    unknown = set(counts) - set(OUTCOMES)
    if unknown:
        raise ValueError(f"unknown outcome(s) in counts: {sorted(unknown)}")
    total = sum(counts.get(outcome, 0) for outcome in OUTCOMES) + alpha * len(OUTCOMES)
    return {outcome: (counts.get(outcome, 0) + alpha) / total for outcome in OUTCOMES}


def _chronological(games: Iterable[Game]) -> List[Game]:
    return sorted(games, key=lambda game: (game.tipoff, game.game_id))


def _simultaneity_groups(ordered: Sequence[Game]) -> List[List[Game]]:
    groups: List[List[Game]] = []
    for game in ordered:
        if groups and groups[-1][0].tipoff == game.tipoff:
            groups[-1].append(game)
        else:
            groups.append([game])
    return groups


def walk_forward(
    games: Iterable[Game],
    alpha: float = 1.0,
    window: Optional[int] = None,
) -> List[Prediction]:
    """Predict every game from earlier tipoffs only.

    ``window=None`` uses the whole past; an integer keeps only that many most
    recent results. Predictions are returned in chronological order.
    """
    if window is not None and window < 1:
        raise ValueError(f"window must be None or >= 1, got {window!r}")

    history: Deque[str] = deque(maxlen=window)
    predictions: List[Prediction] = []

    for group in _simultaneity_groups(_chronological(games)):
        counts = Counter(history)
        group_probs = probabilities(counts, alpha=alpha)
        for game in group:
            predictions.append(
                Prediction(game=game, probs=dict(group_probs), history_size=len(history))
            )
        for game in group:
            history.append(game.result)

    return predictions
