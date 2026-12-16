"""Generate data/synthetic_m2_football.json deterministically.

Run from the repository root: python3 tools/gen_m2_dataset.py
Overwrites data/synthetic_m2_football.json; committed output must stay
byte-identical, so any change to this script requires regenerating and
recommitting the dataset together.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "synthetic_m2_football.json"
UTC = timezone.utc
BASE = datetime(2025, 8, 1, 15, 0, tzinfo=UTC)

TEAMS = ["Alpha", "Beta", "Gamma", "Delta", "Echo", "Foxtrot"]
SQUAD = [
    ("gk1", "goalkeeper", 90, True),
    ("def1", "defender", 90, True),
    ("mid1", "midfielder", 85, True),
    ("att1", "attacker", 90, True),
    ("att2", "attacker", 80, True),
    ("sub1", "attacker", 20, False),
]


def main() -> None:
    rng = random.Random(20261206)

    fixtures = []
    appearances = []
    players = []
    for team in TEAMS:
        for slug, role, _, _ in SQUAD:
            players.append({"player_id": f"{team.lower()}_{slug}", "team": team, "role": role})

    pairs = []
    for i in range(len(TEAMS)):
        for j in range(i + 1, len(TEAMS)):
            pairs.append((TEAMS[i], TEAMS[j]))
    # Two legs, home advantage alternates, 30 fixtures total.
    order = []
    for leg in range(2):
        for idx, (a, b) in enumerate(pairs):
            order.append((a, b) if (idx + leg) % 2 == 0 else (b, a))

    for day, (home, away) in enumerate(order, start=1):
        kickoff = BASE + timedelta(days=day - 1)
        observed = kickoff + timedelta(hours=2, minutes=15)
        hg = rng.choice([0, 1, 1, 2, 2, 3])
        ag = rng.choice([0, 1, 1, 2])
        fixtures.append(
            {
                "fixture_id": f"F{day:02d}",
                "kickoff": kickoff.isoformat(),
                "home": home,
                "away": away,
                "home_goals": hg,
                "away_goals": ag,
                "observed_at": observed.isoformat(),
            }
        )
        for team, scored in ((home, hg), (away, ag)):
            first = scored // 2
            second = scored - first
            goals = {"att1": first, "att2": second, "mid1": 0, "gk1": 0, "def1": 0, "sub1": 0}
            assists = {"mid1": 1 if scored >= 2 else 0}
            for slug, role, minutes, starter in SQUAD:
                appearances.append(
                    {
                        "fixture_id": f"F{day:02d}",
                        "kickoff": kickoff.isoformat(),
                        "observed_at": observed.isoformat(),
                        "player_id": f"{team.lower()}_{slug}",
                        "team": team,
                        "role": role,
                        "minutes": minutes,
                        "starter": starter,
                        "goals": goals[slug],
                        "assists": assists.get(slug, 0),
                    }
                )

    payload = {
        "synthetic": True,
        "mode": "synthetic",
        "note": "Deterministic synthetic cohort for M2 goals and player ablation. Not measured data.",
        "fixtures": fixtures,
        "players": players,
        "appearances": appearances,
        "status": {},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} fixtures={len(fixtures)} appearances={len(appearances)} players={len(players)}")


if __name__ == "__main__":
    main()