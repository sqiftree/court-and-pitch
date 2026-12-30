"""M3 NBA rotation allocation with minutes constraints and leakage gates.

Offline and synthetic. No live feed, no measured performance claim.

Rules encoded here come from docs/PRD.md (M3 gate) and docs/RESEARCH.md:

- regulation minutes must sum to 240 per team
- overtime is a separate process with its own minute pool
- two absent starters must not receive the same replacement twice
- unknown status is distinct from confirmed out
- a player with no verified timestamp cannot enter a prediction
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Iterable, Sequence

MINUTES_PER_TEAM = 240
OVERTIME_MINUTES_PER_PERIOD = 5
OVERTIME_PLAYERS_ON_COURT = 5
ROTATION_STATUSES = ("available", "uncertain", "confirmed_out", "unknown")

CHANCE_OF_PLAYING = {
    "available": 1.0,
    "unknown": 0.85,
    "uncertain": 0.5,
    "confirmed_out": 0.0,
}

BASE_MINUTES_BY_ROLE = {
    "starter": 32.0,
    "rotation": 18.0,
    "bench": 8.0,
}


class RotationError(Exception):
    """Base class for rotation and constraint failures."""


class RotationConstraintError(RotationError):
    """Raised when an allocation cannot satisfy a stated constraint."""


class TemporalLeakageError(RotationError):
    """Raised when an input was not visible before the prediction cutoff."""


@dataclass(frozen=True)
class RotationPlayer:
    player_id: str
    team: str
    role: str
    status: str = "available"
    base_minutes: float | None = None
    published_at: datetime | None = None
    first_seen_at: datetime | None = None
    timestamp_verified: bool = True
    starter_announced_at: datetime | None = None
    actual_minutes: int | None = None
    observed_at: datetime | None = None


@dataclass(frozen=True)
class AllocationResult:
    team: str
    minutes: dict[str, int]
    replacements: dict[str, str]
    unavailable: tuple[str, ...]

    @property
    def total(self) -> int:
        return sum(self.minutes.values())


@dataclass(frozen=True)
class OvertimeResult:
    team: str
    periods: int
    minutes: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.minutes.values())


def chance_of_playing(status: str) -> float:
    if status not in CHANCE_OF_PLAYING:
        raise RotationError(f"unknown player status: {status!r}")
    return CHANCE_OF_PLAYING[status]


def _base_minutes(player: RotationPlayer) -> float:
    if player.base_minutes is not None:
        if player.base_minutes < 0:
            raise RotationError(f"negative base minutes for {player.player_id}")
        return float(player.base_minutes)
    if player.role not in BASE_MINUTES_BY_ROLE:
        raise RotationError(f"unknown role: {player.role!r}")
    return BASE_MINUTES_BY_ROLE[player.role]


def _guard_player(player: RotationPlayer, cutoff: datetime) -> None:
    if player.status not in ROTATION_STATUSES:
        raise RotationError(f"unknown player status: {player.status!r}")
    if not player.timestamp_verified:
        raise TemporalLeakageError(
            f"live-mode row for {player.player_id} has no verified timestamp"
        )
    for label, value in (
        ("status published_at", player.published_at),
        ("status first_seen_at", player.first_seen_at),
        ("starting XI announced", player.starter_announced_at),
    ):
        if value is not None and value > cutoff:
            raise TemporalLeakageError(
                f"{player.player_id}: {label} {value.isoformat()} is after cutoff "
                f"{cutoff.isoformat()}"
            )
    if player.actual_minutes is not None:
        if player.observed_at is None:
            raise TemporalLeakageError(
                f"{player.player_id}: actual minutes carry no observation time"
            )
        if player.observed_at > cutoff:
            raise TemporalLeakageError(
                f"{player.player_id}: actual minutes observed at "
                f"{player.observed_at.isoformat()} is after cutoff "
                f"{cutoff.isoformat()}"
            )
        if player.actual_minutes < 0:
            raise RotationError(f"negative actual minutes for {player.player_id}")


def _select_team(players: Iterable[RotationPlayer], team: str | None) -> list[RotationPlayer]:
    rows = list(players)
    if team is None:
        teams = sorted({p.team for p in rows})
        if len(teams) != 1:
            raise RotationConstraintError(
                f"team is required when the roster spans {teams}"
            )
        team = teams[0]
    rows = [p for p in rows if p.team == team]
    if not rows:
        raise RotationConstraintError(f"no players found for team {team}")
    ids = [p.player_id for p in rows]
    if len(ids) != len(set(ids)):
        raise RotationConstraintError(f"duplicate player id in roster for {team}")
    return rows


def _weights(rows: Sequence[RotationPlayer]) -> dict[str, float]:
    weights = {}
    for p in rows:
        w = _base_minutes(p) * chance_of_playing(p.status)
        if w > 0:
            weights[p.player_id] = w
    return weights


def _apportion(weights: dict[str, float], total: int) -> dict[str, int]:
    weight_sum = sum(weights.values())
    if not weights or weight_sum <= 0:
        raise RotationConstraintError("no eligible minutes weight to allocate")
    quotas = {pid: total * w / weight_sum for pid, w in weights.items()}
    floor = {pid: int(q) for pid, q in quotas.items()}
    short = total - sum(floor.values())
    order = sorted(
        quotas,
        key=lambda pid: (-(quotas[pid] - floor[pid]), pid),
    )
    for pid in order[:short]:
        floor[pid] += 1
    return dict(sorted(floor.items()))


def allocate_regulation(
    players: Iterable[RotationPlayer],
    *,
    cutoff: datetime,
    team: str | None = None,
    total: int = MINUTES_PER_TEAM,
) -> AllocationResult:
    """Allocate regulation minutes so the team total is exactly 240."""
    rows = _select_team(players, team)
    team = rows[0].team if rows else (team or "")
    for p in rows:
        _guard_player(p, cutoff)

    unavailable = tuple(sorted(p.player_id for p in rows if p.status == "confirmed_out"))
    weights = _weights(rows)

    # Replacements: each confirmed-out player claims the best still-unused
    # eligible bench or rotation player. One replacement serves one absence.
    used_replacements: set[str] = set()
    replacements: dict[str, str] = {}
    absent_sorted = sorted(
        (p for p in rows if p.status == "confirmed_out"),
        key=lambda p: (-_base_minutes(p), p.player_id),
    )
    pool = sorted(
        (p for p in rows if p.status != "confirmed_out" and p.role != "starter"),
        key=lambda p: (-_base_minutes(p), p.player_id),
    )
    for absent in absent_sorted:
        candidate = next(
            (p for p in pool if p.player_id not in used_replacements),
            None,
        )
        if candidate is None:
            raise RotationConstraintError(
                f"{team}: no unused replacement for {absent.player_id}"
            )
        used_replacements.add(candidate.player_id)
        replacements[absent.player_id] = candidate.player_id
        weights[candidate.player_id] = weights.get(candidate.player_id, 0.0) + _base_minutes(
            absent
        ) * 1.0

    eligible = [pid for pid in weights if weights[pid] > 0]
    if len(eligible) < OVERTIME_PLAYERS_ON_COURT:
        raise RotationConstraintError(
            f"{team}: {len(eligible)} eligible players, need at least 5"
        )

    allocated = _apportion(weights, total)
    minutes = {p.player_id: allocated.get(p.player_id, 0) for p in rows}
    return AllocationResult(
        team=team,
        minutes=minutes,
        replacements=replacements,
        unavailable=unavailable,
    )


def allocate_overtime(
    players: Iterable[RotationPlayer],
    *,
    cutoff: datetime,
    periods: int = 1,
    team: str | None = None,
    players_on_court: int = OVERTIME_PLAYERS_ON_COURT,
) -> OvertimeResult:
    """Allocate overtime minutes from a pool separate from the regulation 240."""
    if periods < 1:
        raise RotationConstraintError("overtime needs at least one period")
    if players_on_court < 1:
        raise RotationConstraintError("players_on_court must be positive")
    rows = _select_team(players, team)
    team = rows[0].team if rows else (team or "")
    for p in rows:
        _guard_player(p, cutoff)

    weights = _weights(rows)
    ranked = sorted(weights, key=lambda pid: (-weights[pid], pid))
    if len(ranked) < players_on_court:
        raise RotationConstraintError(
            f"{team}: {len(ranked)} eligible players, need {players_on_court} for overtime"
        )
    court = ranked[:players_on_court]
    pool = {pid: weights[pid] for pid in court}
    total = OVERTIME_MINUTES_PER_PERIOD * periods * players_on_court
    allocated = _apportion(pool, total)
    return OvertimeResult(
        team=team,
        periods=periods,
        minutes=dict(sorted(allocated.items())),
    )


def with_substitution(
    allocation: AllocationResult,
    outgoing: str,
    incoming: str,
) -> AllocationResult:
    """Exchange the minutes of two rotation players, keeping the team total pinned."""
    if outgoing == incoming:
        raise RotationConstraintError("a player cannot substitute for themselves")
    for pid in (outgoing, incoming):
        if pid not in allocation.minutes:
            raise RotationConstraintError(f"{pid} is not in the rotation")
    if incoming in allocation.unavailable:
        raise RotationConstraintError(f"{incoming} is confirmed out")
    if outgoing in allocation.unavailable:
        raise RotationConstraintError(f"{outgoing} is confirmed out")
    minutes = dict(allocation.minutes)
    minutes[outgoing], minutes[incoming] = minutes[incoming], minutes[outgoing]
    return replace(allocation, minutes=dict(sorted(minutes.items())))


def run_negative_controls() -> list[dict[str, Any]]:
    """Every gate must reject its malformed input; each entry records the result."""
    cutoff = datetime(2026, 1, 10, 18, 0)
    from datetime import timedelta

    base = [
        RotationPlayer("s1", "HOM", "starter"),
        RotationPlayer("s2", "HOM", "starter"),
        RotationPlayer("r1", "HOM", "rotation"),
        RotationPlayer("r2", "HOM", "rotation"),
        RotationPlayer("b1", "HOM", "bench"),
        RotationPlayer("b2", "HOM", "bench"),
    ]
    checks: list[dict[str, Any]] = []

    def record(name: str, fn) -> None:
        try:
            fn()
        except RotationError as exc:
            checks.append({"control": name, "rejected": True, "reason": str(exc)})
        else:
            checks.append({"control": name, "rejected": False, "reason": None})

    def late_status() -> None:
        roster = list(base)
        roster[0] = replace(roster[0], published_at=cutoff + timedelta(minutes=5))
        allocate_regulation(roster, cutoff=cutoff)

    def late_starter_xi() -> None:
        roster = list(base)
        roster[1] = replace(roster[1], starter_announced_at=cutoff + timedelta(minutes=1))
        allocate_regulation(roster, cutoff=cutoff)

    def post_match_minutes() -> None:
        roster = list(base)
        roster[2] = replace(
            roster[2],
            actual_minutes=24,
            observed_at=cutoff + timedelta(hours=2),
        )
        allocate_regulation(roster, cutoff=cutoff)

    def unverified_timestamp() -> None:
        roster = list(base)
        roster[3] = replace(roster[3], timestamp_verified=False)
        allocate_regulation(roster, cutoff=cutoff)

    def not_enough_players() -> None:
        roster = [
            RotationPlayer("p1", "HOM", "starter", status="confirmed_out"),
            RotationPlayer("p2", "HOM", "starter", status="confirmed_out"),
            RotationPlayer("p3", "HOM", "starter"),
            RotationPlayer("p4", "HOM", "rotation"),
        ]
        allocate_regulation(roster, cutoff=cutoff)

    def overtime_zero_periods() -> None:
        allocate_overtime(base, cutoff=cutoff, periods=0)

    def substitution_unknown_player() -> None:
        result = allocate_regulation(base, cutoff=cutoff)
        with_substitution(result, "nobody", "b1")

    # A control only counts if the clean roster still allocates: a gate that
    # rejects everything would otherwise make all seven look enforced.
    try:
        baseline = allocate_regulation(base, cutoff=cutoff)
    except RotationError as exc:
        raise RotationError(
            f"negative-control baseline does not allocate cleanly: {exc}"
        ) from exc
    if baseline.total != MINUTES_PER_TEAM or baseline.unavailable:
        raise RotationError("negative-control baseline does not allocate cleanly")

    record("status published after cutoff", late_status)
    record("starting XI announced after cutoff", late_starter_xi)
    record("actual minutes observed after cutoff", post_match_minutes)
    record("live row without verified timestamp", unverified_timestamp)
    record("fewer than five eligible players", not_enough_players)
    record("overtime with zero periods", overtime_zero_periods)
    record("substitution of unknown player", substitution_unknown_player)
    return checks
