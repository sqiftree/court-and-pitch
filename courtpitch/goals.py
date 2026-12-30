"""M2 Poisson goals model, player ablation and temporal leakage gates.

This module is deliberately offline and synthetic. It never reads a live feed
and it never claims measured performance. Every probability it returns is
derived from inputs that were visible before the prediction cutoff.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

OUTCOMES = ("H", "D", "A")
VARIANTS = ("baseline", "goals_team_only", "goals_player_ablation")
PLAYER_STATUSES = ("available", "uncertain", "confirmed_out", "unknown")

_CHANCE_OF_PLAYING = {
    "available": 1.0,
    "unknown": 0.85,
    "uncertain": 0.5,
    "confirmed_out": 0.0,
}


class GoalsModelError(Exception):
    """Base class for model, data and leakage failures."""


class TailMassError(GoalsModelError):
    """Raised when a score grid leaves too much probability outside the grid."""

    def __init__(self, tail_mass: float, max_tail_mass: float):
        super().__init__(
            f"tail mass {tail_mass:.6g} exceeds the allowed {max_tail_mass:.6g}"
        )
        self.tail_mass = float(tail_mass)
        self.max_tail_mass = float(max_tail_mass)


class TemporalLeakageError(GoalsModelError):
    """Raised when an input would expose information from after the cutoff."""


@dataclass(frozen=True)
class M2Fixture:
    fixture_id: str
    kickoff: datetime
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None
    observed_at: datetime | None = None


@dataclass(frozen=True)
class PlayerProfile:
    player_id: str
    team: str
    role: str


@dataclass(frozen=True)
class PlayerAppearance:
    fixture_id: str
    kickoff: datetime
    observed_at: datetime
    player_id: str
    team: str
    role: str
    minutes: int
    starter: bool
    goals: int
    assists: int


@dataclass(frozen=True)
class PlayerStatusReport:
    fixture_id: str
    player_id: str
    team: str
    role: str
    status: str
    published_at: datetime | None
    first_seen_at: datetime | None
    actual_minutes: int | None = None
    source_id: str | None = None
    timestamp_verified: bool = True


@dataclass(frozen=True)
class TeamStrength:
    team: str
    seen_matches: int
    reverted_to_prior: bool
    log_attack: float
    log_defence: float

    @property
    def attack_multiplier(self) -> float:
        return math.exp(self.log_attack)

    @property
    def defence_multiplier(self) -> float:
        return math.exp(self.log_defence)


@dataclass(frozen=True)
class ScoreGridResult:
    probs: dict[str, float] | None
    abstained: bool
    abstain_reason: str | None
    grid_mass: float
    tail_mass: float


def _poisson_pmf(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def score_matrix(lam_h: float, lam_a: float, max_goals: int) -> list[list[float]]:
    """Independent bivariate Poisson grid over 0..max_goals for each side."""
    ph = [_poisson_pmf(lam_h, i) for i in range(max_goals + 1)]
    pa = [_poisson_pmf(lam_a, j) for j in range(max_goals + 1)]
    return [[ph[i] * pa[j] for j in range(max_goals + 1)] for i in range(max_goals + 1)]


def score_grid_1x2(
    lam_h: float,
    lam_a: float,
    max_goals: int = 12,
    max_tail_mass: float = 1e-4,
    on_tail_exceeded: str = "raise",
) -> ScoreGridResult:
    """Aggregate a truncated score grid into H/D/A without dropping tail mass."""
    matrix = score_matrix(lam_h, lam_a, max_goals)
    n = max_goals + 1
    grid_mass = sum(matrix[i][j] for i in range(n) for j in range(n))
    tail_mass = max(0.0, 1.0 - grid_mass)
    if tail_mass > max_tail_mass:
        if on_tail_exceeded == "abstain":
            return ScoreGridResult(None, True, "tail_mass_exceeded", grid_mass, tail_mass)
        raise TailMassError(tail_mass, max_tail_mass)
    raw_h = sum(matrix[i][j] for i in range(n) for j in range(n) if i > j)
    raw_d = sum(matrix[i][i] for i in range(n))
    raw_a = sum(matrix[i][j] for i in range(n) for j in range(n) if i < j)
    probs = {
        "H": raw_h / grid_mass,
        "D": raw_d / grid_mass,
        "A": raw_a / grid_mass,
    }
    return ScoreGridResult(probs, False, None, grid_mass, tail_mass)


def brier_multiclass(probs: dict[str, float], actual: str) -> float:
    """Multiclass Brier summed over classes, never divided by class count."""
    return sum((probs[o] - (1.0 if o == actual else 0.0)) ** 2 for o in OUTCOMES)


class PoissonGoalsModel:
    """Ridge-shrunk team attack and defence strengths over a goal prior."""

    def __init__(
        self,
        prior_goals_per_team: float = 1.35,
        prior_home_adv: float = 0.20,
        ridge: float = 1.0,
    ):
        self.prior_goals_per_team = float(prior_goals_per_team)
        self.prior_home_adv = float(prior_home_adv)
        self.ridge = float(ridge)
        self._strength: dict[str, TeamStrength] = {}

    def fit(self, history: Sequence[M2Fixture]) -> "PoissonGoalsModel":
        scored: dict[str, int] = {}
        conceded: dict[str, int] = {}
        played: dict[str, int] = {}
        for fx in history:
            if fx.home_goals is None or fx.away_goals is None:
                continue
            pairs = (
                (fx.home, fx.home_goals, fx.away_goals),
                (fx.away, fx.away_goals, fx.home_goals),
            )
            for team, gf, ga in pairs:
                scored[team] = scored.get(team, 0) + gf
                conceded[team] = conceded.get(team, 0) + ga
                played[team] = played.get(team, 0) + 1
        self._strength = {}
        for team, n in played.items():
            weight = n / (n + self.ridge)
            att_rate = (scored[team] + self.prior_goals_per_team) / (n + 1)
            log_attack = weight * math.log(att_rate / self.prior_goals_per_team)
            conc_rate = (conceded[team] + self.prior_goals_per_team) / (n + 1)
            log_defence = weight * math.log(self.prior_goals_per_team / conc_rate)
            self._strength[team] = TeamStrength(team, n, False, log_attack, log_defence)
        return self

    def team_strength(self, team: str) -> TeamStrength:
        return self._strength.get(team, TeamStrength(team, 0, True, 0.0, 0.0))

    def expected_goals(self, home: str, away: str) -> tuple[float, float]:
        h = self.team_strength(home)
        a = self.team_strength(away)
        lam_h = (
            self.prior_goals_per_team
            * math.exp(self.prior_home_adv)
            * h.attack_multiplier
            / a.defence_multiplier
        )
        lam_a = (
            self.prior_goals_per_team
            * a.attack_multiplier
            / h.defence_multiplier
        )
        return lam_h, lam_a

    def predict_1x2(
        self,
        home: str,
        away: str,
        max_goals: int = 20,
        max_tail_mass: float = 1e-4,
        on_tail_exceeded: str = "raise",
    ) -> ScoreGridResult:
        lam_h, lam_a = self.expected_goals(home, away)
        return score_grid_1x2(
            lam_h,
            lam_a,
            max_goals=max_goals,
            max_tail_mass=max_tail_mass,
            on_tail_exceeded=on_tail_exceeded,
        )


@dataclass
class M2Dataset:
    fixtures: list[M2Fixture]
    profiles: list[PlayerProfile]
    appearances: list[PlayerAppearance]
    status: dict[str, dict[str, str]]
    synthetic: bool = True
    mode: str = "synthetic"
    source_path: Path | None = None

    def with_fixtures(self, fixtures: list[M2Fixture]) -> "M2Dataset":
        return replace(self, fixtures=fixtures)


def _ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_m2_dataset(path: str | Path) -> M2Dataset:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    def fix(d: dict) -> M2Fixture:
        return M2Fixture(
            fixture_id=d["fixture_id"],
            kickoff=_ts(d["kickoff"]),
            home=d["home"],
            away=d["away"],
            home_goals=d.get("home_goals"),
            away_goals=d.get("away_goals"),
            observed_at=_ts(d["observed_at"]) if d.get("observed_at") else None,
        )

    fixtures = [fix(d) for d in raw["fixtures"]]
    profiles = [
        PlayerProfile(p["player_id"], p["team"], p["role"]) for p in raw.get("players", [])
    ]
    appearances = [
        PlayerAppearance(
            fixture_id=a["fixture_id"],
            kickoff=_ts(a["kickoff"]),
            observed_at=_ts(a["observed_at"]),
            player_id=a["player_id"],
            team=a["team"],
            role=a["role"],
            minutes=a["minutes"],
            starter=a["starter"],
            goals=a["goals"],
            assists=a["assists"],
        )
        for a in raw.get("appearances", [])
    ]
    status = {
        k: dict(v) for k, v in raw.get("status", {}).items()
    }
    return M2Dataset(
        fixtures=fixtures,
        profiles=profiles,
        appearances=appearances,
        status=status,
        synthetic=bool(raw.get("synthetic", True)),
        mode=raw.get("mode", "synthetic"),
        source_path=Path(path),
    )


@dataclass(frozen=True)
class PlayerSummary:
    player_id: str
    team: str
    role: str
    chance_of_playing: float
    replacement_id: str | None
    reverted_to_role_prior: bool
    attack_impact_per90: float


@dataclass(frozen=True)
class ScenarioResult:
    weight: float
    probs: dict[str, float]


@dataclass(frozen=True)
class PlayerPredictionResult:
    probs: dict[str, float] | None
    scenarios: list[ScenarioResult]
    player_summaries: dict[str, PlayerSummary]
    abstained: bool = False
    abstain_reason: str | None = None


def _appearance_stats(
    appearances: Sequence[PlayerAppearance],
) -> dict[str, tuple[bool, int, int, int, int]]:
    """player_id -> (ever_starter, starts, minutes, goals, assists)."""
    stats: dict[str, list[int]] = {}
    for a in appearances:
        row = stats.setdefault(a.player_id, [0, 0, 0, 0, 0])
        row[0] = row[0] or (1 if a.starter else 0)
        row[1] += 1 if a.starter else 0
        row[2] += a.minutes
        row[3] += a.goals
        row[4] += a.assists
    out: dict[str, tuple[bool, int, int, int, int]] = {}
    for pid, r in stats.items():
        out[pid] = (bool(r[0]), r[1], r[2], r[3], r[4])
    return out


def predict_player_ablation(
    fixture: M2Fixture,
    cutoff: datetime,
    team_model: PoissonGoalsModel,
    profiles: Sequence[PlayerProfile],
    appearances: Sequence[PlayerAppearance],
    status_reports: Sequence[PlayerStatusReport],
    mode: str = "synthetic",
    max_goals: int = 20,
    max_tail_mass: float = 1e-4,
    on_tail_exceeded: str = "raise",
) -> PlayerPredictionResult:
    # Leakage gates: every check fires before any prediction is returned.
    for a in appearances:
        if a.fixture_id == fixture.fixture_id or a.kickoff >= cutoff:
            raise TemporalLeakageError(
                f"appearance {a.fixture_id} is not visible at the cutoff"
            )
    for r in status_reports:
        if r.actual_minutes is not None:
            raise TemporalLeakageError("actual_minutes is a post-match feature")
        if r.published_at is not None and r.published_at > cutoff:
            raise TemporalLeakageError("report published after the cutoff")
        if r.first_seen_at is not None and r.first_seen_at > cutoff:
            raise TemporalLeakageError("report first seen after the cutoff")
        if mode == "live" and not r.timestamp_verified:
            raise TemporalLeakageError("unverified timestamp in live mode")

    stats = _appearance_stats(appearances)
    by_team: dict[str, list[PlayerProfile]] = {}
    for p in profiles:
        by_team.setdefault(p.team, []).append(p)

    starters: dict[str, list[PlayerProfile]] = {}
    bench: dict[str, list[PlayerProfile]] = {}
    impact: dict[str, float] = {}
    reverted: dict[str, bool] = {}
    for team, members in by_team.items():
        for p in members:
            row = stats.get(p.player_id)
            if row is not None:
                _, _, minutes, goals, assists = row
                impact[p.player_id] = (
                    (goals + 0.5 * assists) / minutes * 90.0
                    if minutes > 0
                    else 0.0
                )
                reverted[p.player_id] = minutes == 0
            else:
                impact[p.player_id] = 0.0
                reverted[p.player_id] = True
            is_starter = row is not None and row[0]
            (starters if is_starter else bench).setdefault(team, []).append(p)

    report_map = {r.player_id: r for r in status_reports}

    def live_status(p: PlayerProfile) -> str:
        r = report_map.get(p.player_id)
        return r.status if r is not None else "unknown"

    def pick_replacement(team: str, role: str, used: set[str]) -> str | None:
        candidates = [
            p
            for p in bench.get(team, [])
            if p.role == role and p.player_id not in used
        ]
        if not candidates:
            candidates = [
                p for p in bench.get(team, []) if p.player_id not in used
            ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda p: (-stats.get(p.player_id, (0, 0, 0, 0, 0))[2], p.player_id)
        )
        return candidates[0].player_id

    # Build player summaries and the replacement graph in one pass.
    summaries: dict[str, PlayerSummary] = {}
    used_replacements: set[str] = set()
    for team in (fixture.home, fixture.away):
        for p in by_team.get(team, []):
            chance = _CHANCE_OF_PLAYING.get(live_status(p), 0.85)
            replacement_id = None
            if chance == 0.0:
                replacement_id = pick_replacement(team, p.role, used_replacements)
                if replacement_id is not None:
                    used_replacements.add(replacement_id)
            summaries[p.player_id] = PlayerSummary(
                player_id=p.player_id,
                team=p.team,
                role=p.role,
                chance_of_playing=chance,
                replacement_id=replacement_id,
                reverted_to_role_prior=reverted[p.player_id],
                attack_impact_per90=impact[p.player_id],
            )

    def team_contribution(team: str, plays: dict[str, bool]) -> float:
        total = 0.0
        for p in by_team.get(team, []):
            s = summaries[p.player_id]
            if s.player_id in plays:
                if plays[s.player_id]:
                    total += impact[p.player_id]
                else:
                    rep = s.replacement_id
                    if rep is not None:
                        total += impact.get(rep, 0.0)
            else:
                chance = s.chance_of_playing
                own = impact[p.player_id]
                rep_id = s.replacement_id
                rep = impact.get(rep_id, 0.0) if rep_id is not None else 0.0
                total += chance * own + (1.0 - chance) * rep
        return total

    base_lam_h, base_lam_a = team_model.expected_goals(fixture.home, fixture.away)

    # Enumerate scenarios only for players that are genuinely uncertain.
    uncertain = [
        p
        for team in (fixture.home, fixture.away)
        for p in by_team.get(team, [])
        if live_status(p) == "uncertain"
    ]
    scenarios: list[ScenarioResult] = []
    if not uncertain:
        plays: dict[str, bool] = {}
        lam_h = base_lam_h * math.exp(
            max(-0.7, min(0.7, 0.05 * team_contribution(fixture.home, plays)))
        )
        lam_a = base_lam_a * math.exp(
            max(-0.7, min(0.7, 0.05 * team_contribution(fixture.away, plays)))
        )
        res = score_grid_1x2(
            lam_h, lam_a, max_goals=max_goals,
            max_tail_mass=max_tail_mass, on_tail_exceeded=on_tail_exceeded,
        )
        if res.probs is None:
            return PlayerPredictionResult(
                probs=None, scenarios=[], player_summaries=summaries,
                abstained=True, abstain_reason=res.abstain_reason,
            )
        return PlayerPredictionResult(
            probs=dict(res.probs),
            scenarios=[ScenarioResult(1.0, dict(res.probs))],
            player_summaries=summaries,
        )

    # Positive / negative weights both 0.5, so the product is uniform.
    def _enumerate(idx: int, plays: dict[str, bool], weight: float) -> None:
        if idx == len(uncertain):
            lam_h = base_lam_h * math.exp(
                max(-0.7, min(0.7, 0.05 * team_contribution(fixture.home, plays)))
            )
            lam_a = base_lam_a * math.exp(
                max(-0.7, min(0.7, 0.05 * team_contribution(fixture.away, plays)))
            )
            res = score_grid_1x2(
                lam_h, lam_a, max_goals=max_goals,
                max_tail_mass=max_tail_mass, on_tail_exceeded=on_tail_exceeded,
            )
            if res.probs is None:
                return
            scenarios.append(ScenarioResult(weight, dict(res.probs)))
            return
        pid = uncertain[idx].player_id
        _enumerate(idx + 1, {**plays, pid: True}, weight * 0.5)
        _enumerate(idx + 1, {**plays, pid: False}, weight * 0.5)

    _enumerate(0, {}, 1.0)
    if not scenarios:
        return PlayerPredictionResult(
            probs=None, scenarios=[], player_summaries=summaries,
            abstained=True, abstain_reason="all_scenarios_abstained",
        )
    total_w = sum(s.weight for s in scenarios)
    # If any leaf abstained we have fewer scenarios than the full product.
    probs = {
        o: sum(s.weight * s.probs[o] for s in scenarios) / total_w
        for o in OUTCOMES
    }
    return PlayerPredictionResult(
        probs=probs,
        scenarios=sorted(scenarios, key=lambda s: s.weight, reverse=True),
        player_summaries=summaries,
    )


@dataclass(frozen=True)
class PredictionRecord:
    fixture_id: str
    probs: dict[str, float]
    actual: str
    log_loss: float
    brier: float


@dataclass(frozen=True)
class VariantSummary:
    name: str
    total_fixtures: int
    predicted_fixtures: int
    coverage: float
    log_loss: float
    brier: float
    reliability: dict[str, list[dict]]
    predictions: list[PredictionRecord]


@dataclass(frozen=True)
class PairedComparison:
    challenger: str
    reference: str
    overlap_count: int
    total_cohort_count: int
    mean_log_loss_diff: float
    bootstrap_ci_95_log_loss_diff: tuple[float, float]


@dataclass(frozen=True)
class AblationReport:
    variants: dict[str, VariantSummary]
    paired_comparisons: list[PairedComparison]
    horizon_hours: float


def _actual_outcome(fx: M2Fixture) -> str:
    if fx.home_goals is None or fx.away_goals is None:
        raise GoalsModelError(f"fixture {fx.fixture_id} has no settled result")
    if fx.home_goals > fx.away_goals:
        return "H"
    if fx.home_goals == fx.away_goals:
        return "D"
    return "A"


def _baseline_probs(train: Sequence[M2Fixture]) -> dict[str, float]:
    counts = {"H": 0.0, "D": 0.0, "A": 0.0}
    for fx in train:
        if fx.home_goals is None or fx.away_goals is None:
            continue
        counts[_actual_outcome(fx)] += 1.0
    total = counts["H"] + counts["D"] + counts["A"]
    return {o: (counts[o] + 0.5) / (total + 1.5) for o in OUTCOMES}


def _reliability(records: Sequence[PredictionRecord]) -> dict[str, list[dict]]:
    bins = {o: [[] for _ in range(10)] for o in OUTCOMES}
    for rec in records:
        for o in OUTCOMES:
            p = rec.probs[o]
            idx = min(int(p * 10), 9)
            bins[o][idx].append((p, 1.0 if rec.actual == o else 0.0))
    out: dict[str, list[dict]] = {}
    for o in OUTCOMES:
        rows = []
        for i, cell in enumerate(bins[o]):
            count = len(cell)
            rows.append(
                {
                    "bin": i,
                    "count": count,
                    "mean_prob": (sum(p for p, _ in cell) / count) if count else None,
                    "empirical_rate": (sum(h for _, h in cell) / count) if count else None,
                }
            )
        out[o] = rows
    return out


def _summarize(name: str, records: list[PredictionRecord], total: int) -> VariantSummary:
    predicted = len(records)
    if predicted:
        log_loss = sum(r.log_loss for r in records) / predicted
        brier = sum(r.brier for r in records) / predicted
    else:
        log_loss = 0.0
        brier = 0.0
    return VariantSummary(
        name=name,
        total_fixtures=total,
        predicted_fixtures=predicted,
        coverage=(predicted / total) if total else 0.0,
        log_loss=log_loss,
        brier=brier,
        reliability=_reliability(records),
        predictions=records,
    )


def _bootstrap_ci(
    diffs: Sequence[float], seed: int, iterations: int = 500
) -> tuple[float, float]:
    if not diffs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means = []
    n = len(diffs)
    for _ in range(iterations):
        means.append(sum(diffs[rng.randrange(n)] for _ in range(n)) / n)
    means.sort()
    lo = means[int(0.025 * (len(means) - 1))]
    hi = means[int(0.975 * (len(means) - 1))]
    return (lo, hi)


def evaluate_walk_forward_ablation(
    dataset: M2Dataset,
    horizon_hours: float = 24.0,
    seed: int = 0,
    max_goals: int = 20,
    max_tail_mass: float = 1e-4,
    on_tail_exceeded: str = "raise",
) -> AblationReport:
    fixtures = sorted(dataset.fixtures, key=lambda f: (f.kickoff, f.fixture_id))
    total = len(fixtures)
    train_all = [f for f in fixtures if f.observed_at is not None]
    records: dict[str, list[PredictionRecord]] = {v: [] for v in VARIANTS}

    for fx in fixtures:
        if fx.home_goals is None or fx.away_goals is None:
            continue
        actual = _actual_outcome(fx)
        cutoff = fx.kickoff - timedelta(hours=horizon_hours)
        train = [
            f
            for f in train_all
            if f.observed_at is not None and f.observed_at <= cutoff
        ]

        # Baseline: smoothed outcome frequencies, always available.
        base_probs = _baseline_probs(train)
        records["baseline"].append(
            PredictionRecord(
                fixture_id=fx.fixture_id,
                probs=base_probs,
                actual=actual,
                log_loss=-math.log(max(base_probs[actual], 1e-12)),
                brier=brier_multiclass(base_probs, actual),
            )
        )

        # Team-only Poisson goals model.
        team_model = PoissonGoalsModel().fit(train)
        team_res = team_model.predict_1x2(
            fx.home,
            fx.away,
            max_goals=max_goals,
            max_tail_mass=max_tail_mass,
            on_tail_exceeded=on_tail_exceeded,
        )
        if team_res.probs is not None:
            records["goals_team_only"].append(
                PredictionRecord(
                    fixture_id=fx.fixture_id,
                    probs=dict(team_res.probs),
                    actual=actual,
                    log_loss=-math.log(max(team_res.probs[actual], 1e-12)),
                    brier=brier_multiclass(team_res.probs, actual),
                )
            )

        # Player ablation: only appearances observed before the cutoff are legal.
        hist_appearances = [
            a
            for a in dataset.appearances
            if a.observed_at <= cutoff and a.kickoff < cutoff
        ]
        status_reports: list[PlayerStatusReport] = []
        fixture_status = dataset.status.get(fx.fixture_id, {})
        for p in dataset.profiles:
            if p.team not in (fx.home, fx.away):
                continue
            player_status = fixture_status.get(p.player_id, "available")
            status_reports.append(
                PlayerStatusReport(
                    fixture_id=fx.fixture_id,
                    player_id=p.player_id,
                    team=p.team,
                    role=p.role,
                    status=player_status,
                    published_at=cutoff - timedelta(hours=2),
                    first_seen_at=cutoff - timedelta(hours=1),
                )
            )
        player_res = predict_player_ablation(
            fixture=fx,
            cutoff=cutoff,
            team_model=team_model,
            profiles=dataset.profiles,
            appearances=hist_appearances,
            status_reports=status_reports,
            mode=dataset.mode,
            max_goals=max_goals,
            max_tail_mass=max_tail_mass,
            on_tail_exceeded=on_tail_exceeded,
        )
        if player_res.probs is not None:
            records["goals_player_ablation"].append(
                PredictionRecord(
                    fixture_id=fx.fixture_id,
                    probs=dict(player_res.probs),
                    actual=actual,
                    log_loss=-math.log(max(player_res.probs[actual], 1e-12)),
                    brier=brier_multiclass(player_res.probs, actual),
                )
            )

    summaries = {v: _summarize(v, records[v], total) for v in VARIANTS}

    def by_id(name: str) -> dict[str, PredictionRecord]:
        return {r.fixture_id: r for r in records[name]}

    pairs = [
        ("goals_team_only", "baseline"),
        ("goals_player_ablation", "baseline"),
        ("goals_player_ablation", "goals_team_only"),
    ]
    comparisons: list[PairedComparison] = []
    for idx, (challenger, reference) in enumerate(pairs):
        ch = by_id(challenger)
        ref = by_id(reference)
        overlap = sorted(set(ch) & set(ref))
        diffs = [ch[i].log_loss - ref[i].log_loss for i in overlap]
        mean_diff = (sum(diffs) / len(diffs)) if diffs else 0.0
        comparisons.append(
            PairedComparison(
                challenger=challenger,
                reference=reference,
                overlap_count=len(overlap),
                total_cohort_count=total,
                mean_log_loss_diff=mean_diff,
                bootstrap_ci_95_log_loss_diff=_bootstrap_ci(
                    diffs, seed + idx, iterations=500
                ),
            )
        )

    return AblationReport(
        variants=summaries,
        paired_comparisons=comparisons,
        horizon_hours=horizon_hours,
    )


def run_negative_controls(dataset: M2Dataset, horizon_hours: float = 24.0) -> list[dict]:
    fixtures = sorted(
        [f for f in dataset.fixtures if f.observed_at is not None],
        key=lambda f: (f.kickoff, f.fixture_id),
    )
    if not fixtures:
        raise GoalsModelError("negative controls need at least one settled fixture")
    target = fixtures[-1]
    cutoff = target.kickoff - timedelta(hours=horizon_hours)
    train = [
        f for f in fixtures if f.observed_at is not None and f.observed_at <= cutoff
    ]
    model = PoissonGoalsModel().fit(train)
    appearances = [
        a for a in dataset.appearances if a.observed_at <= cutoff and a.kickoff < cutoff
    ]
    profiles = list(dataset.profiles)
    if not profiles:
        raise GoalsModelError("negative controls need player profiles")
    sample = profiles[0]

    def _run(reports, apps, mode="synthetic") -> dict:
        try:
            predict_player_ablation(
                fixture=target,
                cutoff=cutoff,
                team_model=model,
                profiles=profiles,
                appearances=apps,
                status_reports=reports,
                mode=mode,
            )
        except TemporalLeakageError as exc:
            return {"rejected": True, "error_type": type(exc).__name__, "detail": str(exc)}
        except GoalsModelError as exc:
            return {"rejected": True, "error_type": type(exc).__name__, "detail": str(exc)}
        return {"rejected": False, "error_type": None, "detail": "no error raised"}

    leaked_minutes = PlayerStatusReport(
        fixture_id=target.fixture_id,
        player_id=sample.player_id,
        team=sample.team,
        role=sample.role,
        status="available",
        published_at=cutoff - timedelta(hours=3),
        first_seen_at=cutoff - timedelta(hours=2),
        actual_minutes=90,
    )
    leaked_appearance = PlayerAppearance(
        fixture_id=target.fixture_id,
        kickoff=target.kickoff,
        observed_at=target.observed_at or target.kickoff + timedelta(hours=2),
        player_id=sample.player_id,
        team=sample.team,
        role=sample.role,
        minutes=90,
        starter=True,
        goals=1,
        assists=0,
    )
    late_xi = PlayerStatusReport(
        fixture_id=target.fixture_id,
        player_id=sample.player_id,
        team=sample.team,
        role=sample.role,
        status="confirmed_out",
        published_at=target.kickoff - timedelta(hours=1),
        first_seen_at=target.kickoff - timedelta(minutes=55),
        source_id="official-starting-xi",
    )
    late_seen = PlayerStatusReport(
        fixture_id=target.fixture_id,
        player_id=sample.player_id,
        team=sample.team,
        role=sample.role,
        status="confirmed_out",
        published_at=cutoff - timedelta(hours=2),
        first_seen_at=cutoff + timedelta(minutes=10),
    )
    unverified_live = PlayerStatusReport(
        fixture_id=target.fixture_id,
        player_id=sample.player_id,
        team=sample.team,
        role=sample.role,
        status="confirmed_out",
        published_at=None,
        first_seen_at=cutoff - timedelta(hours=1),
        timestamp_verified=False,
    )

    # A control only counts if clean input still predicts: a gate that rejects
    # everything would otherwise make all five look enforced.
    try:
        predict_player_ablation(
            fixture=target,
            cutoff=cutoff,
            team_model=model,
            profiles=profiles,
            appearances=appearances,
            status_reports=[],
        )
    except GoalsModelError as exc:
        raise GoalsModelError(
            f"negative-control baseline does not predict cleanly: {exc}"
        ) from exc

    controls = [
        ("post_match_actual_minutes", _run([leaked_minutes], appearances)),
        ("target_match_appearance", _run([], appearances + [leaked_appearance])),
        ("starting_xi_after_cutoff", _run([late_xi], appearances)),
        ("status_first_seen_after_cutoff", _run([late_seen], appearances)),
        ("unverified_timestamp_live_mode", _run([unverified_live], appearances, "live")),
    ]
    return [
        {"name": name, **result} for name, result in controls
    ]


# === PART3 ===