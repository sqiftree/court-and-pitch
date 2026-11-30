"""Fetch pinned Premier League seasons from openfootball and normalise them.

Raw JSON is never committed to this repo.  It is downloaded once into a cache
directory outside the working tree and every file is verified against a pinned
SHA-256 before use, so the experiment is reproducible without redistributing
the source data.

Upstream source: https://github.com/openfootball/football.json
Pinned commit:   e6744429ee395bc86f247348c6184bb08d4eb361 (2026-09-22)
Season file:     <season>/en.1.json (Premier League only)

The 2019-20 file is deliberately not used.  Its matchdays 32-38 carry stale
July, 2019 dates and one match lacks a halftime score.  Full-time scores are
present, but a source whose published dates contradict its own season is not a
safe basis for a temporal experiment, so we skip that season and say so in the
report instead of silently repairing it.
"""

from __future__ import annotations

import hashlib
import json
import os
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List
from urllib.request import urlopen
from zoneinfo import ZoneInfo

SOURCE_COMMIT = "e6744429ee395bc86f247348c6184bb08d4eb361"
SOURCE_COMMIT_DATE = "2026-09-22"
SOURCE_REPO = "https://github.com/openfootball/football.json"
URL_TEMPLATE = "https://raw.githubusercontent.com/openfootball/football.json/{sha}/{season}/en.1.json"
UK_TZ = ZoneInfo("Europe/London")

# season -> SHA-256 of <season>/en.1.json at SOURCE_COMMIT
SEASON_SHA256: Dict[str, str] = {
    "2016-17": "9c8cdb27355678ab81aacbbabc34a08d00b399aacc28ef4b733da4954a344f17",
    "2017-18": "b635f2442a94aa91d85f282fc5e8f7f5dc4f0d04e3e30c4472102f5708d7548c",
    "2018-19": "e2224d86f0605a5a1b5b019c845cdecb13aca1d88035686d4159b875250d4730",
    "2020-21": "21ddf26b48469da530c51ccc4857bf1a534bda3aed08766b55185efb142e9a20",
    "2021-22": "fbdfd426fa18fa2f8630b77de87c082734da495ac4668d6d72f29f76b73b9564",
    "2022-23": "8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b",
    "2023-24": "03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0",
    "2024-25": "c3d18f552d83382cd4b6b21127adbbfe38e7f8618ddc979fb5404f2df07d0a75",
}

DEFAULT_CACHE = Path(
    os.environ.get(
        "COURT_AND_PITCH_CACHE",
        str(Path.home() / ".cache" / "courtpitch-openfootball"),
    )
)

OFFICIAL_MATCHES_PER_SEASON = 380


class SourceError(RuntimeError):
    """Raised when the pinned source cannot be trusted as-is."""


def cache_dir() -> Path:
    return DEFAULT_CACHE


def season_path(season: str) -> Path:
    return cache_dir() / f"{season}.en.1.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch_season(season: str, allow_download: bool = True) -> Path:
    """Return the cached path for one season, downloading and verifying once."""
    if season not in SEASON_SHA256:
        raise SourceError(f"season {season!r} is not in the pinned manifest")
    expected = SEASON_SHA256[season]
    path = season_path(season)
    if path.is_file():
        actual = _sha256(path)
        if actual != expected:
            raise SourceError(
                f"{path}: cached file hash mismatch (expected {expected}, got {actual}); "
                "delete it and rerun with downloads enabled"
            )
        return path
    if not allow_download:
        raise SourceError(f"{path} missing and downloads are disabled")
    url = URL_TEMPLATE.format(sha=SOURCE_COMMIT, season=season)
    path.parent.mkdir(parents=True, exist_ok=True)
    with urlopen(url, timeout=60) as response:  # noqa: S310 - pinned https URL
        payload = response.read()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise SourceError(
            f"{season}: upstream bytes at pinned commit do not match recorded sha256 "
            f"(expected {expected}, got {actual}); refusing to continue"
        )
    path.write_bytes(payload)
    return path


# --- team identity -----------------------------------------------------------

_SUFFIXES = (" fc",)
_LONG_FORM = {
    "afc bournemouth": "bournemouth",
    "brighton & hove albion": "brighton",
    "tottenham hotspur": "tottenham",
}


def canonical_team(name: str) -> str:
    """Map the same club across seasons to one key.

    openfootball switches between 'Arsenal' and 'Arsenal FC' from 2020-21
    onwards, so we fold case, accents, punctuation, an optional 'FC' suffix and
    a few long-form names.  Unlisted spellings stay distinct on purpose: a wrong
    merge would leak strength between clubs, a wrong split only gives an unseen
    team a prior.
    """
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    text = text.lower().strip()
    for suffix in _SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    text = " ".join(text.split())
    return _LONG_FORM.get(text, text)


# --- matches -----------------------------------------------------------------


class Match:
    __slots__ = ("season", "kickoff", "home", "away", "home_goals", "away_goals")

    def __init__(
        self,
        season: str,
        kickoff: datetime,
        home: str,
        away: str,
        home_goals: int,
        away_goals: int,
    ):
        self.season = season
        self.kickoff = kickoff
        self.home = home
        self.away = away
        self.home_goals = home_goals
        self.away_goals = away_goals

    @property
    def outcome(self) -> str:
        if self.home_goals > self.away_goals:
            return "H"
        if self.home_goals < self.away_goals:
            return "A"
        return "D"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<{self.season} {self.kickoff:%Y-%m-%d %H:%M} {self.home} "
            f"{self.home_goals}-{self.away_goals} {self.away}>"
        )


def _parse_kickoff(raw: dict) -> datetime:
    day = date.fromisoformat(raw["date"])
    if raw.get("time"):
        hours, minutes = (int(part) for part in raw["time"].split(":")[:2])
    else:
        # A deterministic afternoon kickoff keeps unknown times from sorting
        # ahead of known morning fixtures.  The value is not a model feature.
        hours, minutes = 15, 0
    local = datetime(day.year, day.month, day.day, hours, minutes, tzinfo=UK_TZ)
    return local.astimezone(timezone.utc)


def load_season(season: str, allow_download: bool = True) -> List[Match]:
    path = fetch_season(season, allow_download=allow_download)
    payload = json.loads(path.read_text(encoding="utf-8"))
    matches: List[Match] = []
    for raw in payload["matches"]:
        full_time = raw.get("score", {}).get("ft")
        if not full_time or len(full_time) != 2:
            raise SourceError(
                f"{season}: match without a full-time score: "
                f"{raw.get('team1')} vs {raw.get('team2')}"
            )
        matches.append(
            Match(
                season=season,
                kickoff=_parse_kickoff(raw),
                home=canonical_team(raw["team1"]),
                away=canonical_team(raw["team2"]),
                home_goals=int(full_time[0]),
                away_goals=int(full_time[1]),
            )
        )
    if len(matches) != OFFICIAL_MATCHES_PER_SEASON:
        raise SourceError(
            f"{season}: expected {OFFICIAL_MATCHES_PER_SEASON} matches, got {len(matches)}"
        )
    matches.sort(key=lambda m: (m.kickoff, m.home, m.away))
    return matches


def load_seasons(seasons: List[str], allow_download: bool = True) -> List[Match]:
    matches: List[Match] = []
    for season in seasons:
        matches.extend(load_season(season, allow_download=allow_download))
    # Season label is the temporal key, not the kickoff.  The pinned source has
    # no cross-season date anomalies for the seasons we use, but making the
    # split explicit keeps a future cache from silently reordering seasons.
    order = {season: index for index, season in enumerate(seasons)}
    matches.sort(key=lambda m: (order.get(m.season, 10**6), m.kickoff, m.home, m.away))
    return matches
