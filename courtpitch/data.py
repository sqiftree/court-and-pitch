"""Loading and validating match fixtures.

All fixtures must be timezone-aware.  Kickoff times define the chronological
order *and* the simultaneity groups: fixtures that share a kickoff must not
see each other's results.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Union

COLUMNS = ("fixture_id", "kickoff", "home", "away", "home_goals", "away_goals")


class FixtureError(ValueError):
    """Raised when the fixture source cannot be trusted as-is."""


@dataclass(frozen=True)
class Fixture:
    fixture_id: str
    kickoff: datetime
    home: str
    away: str
    home_goals: int
    away_goals: int

    @property
    def result(self) -> str:
        if self.home_goals > self.away_goals:
            return "H"
        if self.home_goals < self.away_goals:
            return "A"
        return "D"


def _parse_int(value: str, column: str, line: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise FixtureError(f"line {line}: {column} must be an integer, got {value!r}")
    if parsed < 0:
        raise FixtureError(f"line {line}: {column} must be >= 0, got {parsed}")
    return parsed


def load_fixtures(path: Union[str, Path]) -> List[Fixture]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise FixtureError(f"missing column(s): {', '.join(missing)}")

        fixtures: List[Fixture] = []
        seen_ids = set()
        for line, row in enumerate(reader, start=2):
            kickoff_text = row["kickoff"].strip()
            try:
                kickoff = datetime.fromisoformat(kickoff_text)
            except ValueError:
                raise FixtureError(f"line {line}: kickoff is not ISO 8601: {kickoff_text!r}")
            if kickoff.tzinfo is None or kickoff.utcoffset() is None:
                raise FixtureError(
                    f"line {line}: kickoff must include a UTC offset, got {kickoff_text!r}"
                )

            fixture_id = row["fixture_id"].strip()
            home = row["home"].strip()
            away = row["away"].strip()
            if not fixture_id:
                raise FixtureError(f"line {line}: fixture_id must not be blank")
            if fixture_id in seen_ids:
                raise FixtureError(f"line {line}: duplicate fixture_id {fixture_id!r}")
            if not home or not away:
                raise FixtureError(f"line {line}: home and away must both be named")
            if home == away:
                raise FixtureError(f"line {line}: home and away are the same team ({home!r})")

            fixture = Fixture(
                fixture_id=fixture_id,
                kickoff=kickoff,
                home=home,
                away=away,
                home_goals=_parse_int(row["home_goals"], "home_goals", line),
                away_goals=_parse_int(row["away_goals"], "away_goals", line),
            )
            seen_ids.add(fixture_id)
            fixtures.append(fixture)
    return fixtures
