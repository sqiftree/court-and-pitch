"""Prediction models for the real-data learning-curve experiment.

Only the training matches passed to ``fit`` are visible to a model.  Every
model exposes ``predict(home, away) -> {"H": p, "D": p, "A": p}`` so the same
evaluation fixtures and the same metric functions can be used everywhere.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

from .epldata import Match

OUTCOMES = ("H", "D", "A")
MAX_GOALS = 10
_EPS = 1e-12


class ModelError(ValueError):
    pass


def _normalise(probs: Mapping[str, float]) -> Dict[str, float]:
    total = sum(probs[o] for o in OUTCOMES)
    if not math.isfinite(total) or total <= 0:
        raise ModelError(f"invalid probability mass: {probs!r}")
    clean = {o: max(float(probs[o]), 0.0) / total for o in OUTCOMES}
    # Keep the metric checker's 1e-9 tolerance without hiding a bug: this only
    # absorbs floating point representation error.
    clean["A"] = 1.0 - clean["H"] - clean["D"]
    if clean["A"] < 0:
        clean["A"] = 0.0
        clean["H"] /= clean["H"] + clean["D"]
        clean["D"] = 1.0 - clean["H"]
    return clean


def _outcome(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "H"
    if home_goals < away_goals:
        return "A"
    return "D"


# --- frequency baselines ----------------------------------------------------


class LeagueFrequency:
    """Additive-smoothed H/D/A frequency over the whole training window."""

    name = "league_frequency"

    def __init__(self, alpha: float = 1.0):
        if alpha <= 0:
            raise ModelError("alpha must be positive")
        self.alpha = alpha
        self.probs: Dict[str, float] = {}

    def fit(self, matches: Sequence[Match]) -> "LeagueFrequency":
        if not matches:
            raise ModelError("cannot fit on an empty training window")
        counts = Counter(m.outcome for m in matches)
        total = len(matches) + self.alpha * len(OUTCOMES)
        self.probs = {o: (counts.get(o, 0) + self.alpha) / total for o in OUTCOMES}
        return self

    def predict(self, home: str, away: str) -> Dict[str, float]:
        if not self.probs:
            raise ModelError("model is not fitted")
        return dict(self.probs)


class TeamFrequency:
    """Per-team home/away outcome rates shrunk toward league frequencies.

    This is a deliberately simple opponent-aware baseline: the home side's
    historical home-result distribution is combined geometrically with the away
    side's historical away-result distribution.  The shrinkage count ``k``
    stops a promoted team's handful of matches from producing extreme
    probabilities.
    """

    name = "team_frequency"

    def __init__(self, shrinkage: float = 5.0):
        if shrinkage <= 0:
            raise ModelError("shrinkage must be positive")
        self.shrinkage = shrinkage
        self.league: Dict[str, float] = {}
        self.home_counts: Dict[str, Counter] = defaultdict(Counter)
        self.away_counts: Dict[str, Counter] = defaultdict(Counter)
        self.home_totals: Counter = Counter()
        self.away_totals: Counter = Counter()

    def fit(self, matches: Sequence[Match]) -> "TeamFrequency":
        if not matches:
            raise ModelError("cannot fit on an empty training window")
        league = LeagueFrequency().fit(matches)
        self.league = dict(league.probs)
        for match in matches:
            self.home_counts[match.home][match.outcome] += 1
            self.away_counts[match.away][match.outcome] += 1
            self.home_totals[match.home] += 1
            self.away_totals[match.away] += 1
        return self

    def _rate(self, counts: Counter, total: int, outcome: str) -> float:
        return (counts.get(outcome, 0) + self.shrinkage * self.league[outcome]) / (
            total + self.shrinkage
        )

    def predict(self, home: str, away: str) -> Dict[str, float]:
        if not self.league:
            raise ModelError("model is not fitted")
        raw = {}
        for outcome in OUTCOMES:
            home_rate = self._rate(self.home_counts[home], self.home_totals[home], outcome)
            away_rate = self._rate(self.away_counts[away], self.away_totals[away], outcome)
            raw[outcome] = math.sqrt(max(home_rate * away_rate, _EPS))
        return _normalise(raw)


# --- Poisson team-strength model -------------------------------------------


@dataclass
class PoissonParams:
    mu: float
    home_adv: float
    attack: Dict[str, float]
    defence: Dict[str, float]
    ridge: float
    iterations: int
    grad_norm: float
    nll: float


def _poisson_pmf(lam: float, k: int) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    # Recurrence avoids repeated factorial/power calls in the score matrix.
    value = math.exp(-lam)
    for i in range(1, k + 1):
        value *= lam / i
    return value


class PoissonStrength:
    """Independent-Poisson goals model with attack/defence and home advantage.

    Fitted by full-batch Adam on the penalised Poisson log likelihood.  A ridge
    penalty on attack and defence is necessary because newly promoted teams and
    clubs with few matches would otherwise have unbounded ratings.
    """

    name = "poisson"

    def __init__(
        self,
        ridge: float = 0.5,
        iterations: int = 4000,
        learning_rate: float = 0.05,
        rho: float = 0.0,
    ):
        if ridge < 0:
            raise ModelError("ridge must be >= 0")
        if iterations < 1:
            raise ModelError("iterations must be >= 1")
        if learning_rate <= 0:
            raise ModelError("learning_rate must be positive")
        self.ridge = ridge
        self.iterations = iterations
        self.learning_rate = learning_rate
        self.rho = rho
        self.params: PoissonParams | None = None

    def fit(self, matches: Sequence[Match]) -> "PoissonStrength":
        if not matches:
            raise ModelError("cannot fit on an empty training window")
        teams = sorted({m.home for m in matches} | {m.away for m in matches})
        index = {team: i for i, team in enumerate(teams)}
        n_teams = len(teams)
        mu = math.log(max(sum(m.home_goals + m.away_goals for m in matches) / (2 * len(matches)), 0.1))
        home_adv = 0.0
        attack = [0.0] * n_teams
        defence = [0.0] * n_teams

        # Adam state.
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        m_mu = v_mu = 0.0
        m_adv = v_adv = 0.0
        m_att = [0.0] * n_teams
        v_att = [0.0] * n_teams
        m_def = [0.0] * n_teams
        v_def = [0.0] * n_teams
        grad_norm = float("inf")
        nll = float("inf")
        step = 0

        for step in range(1, self.iterations + 1):
            g_mu = 0.0
            g_adv = 0.0
            g_att = [0.0] * n_teams
            g_def = [0.0] * n_teams
            nll = 0.0
            for match in matches:
                h = index[match.home]
                a = index[match.away]
                lam_h = math.exp(mu + home_adv + attack[h] - defence[a])
                lam_a = math.exp(mu + attack[a] - defence[h])
                # Clip only for the log term; a legitimate intensity is far
                # inside this range on real data, and the clip protects the
                # optimiser from a pathological synthetic fixture.
                yh, ya = match.home_goals, match.away_goals
                nll += lam_h - yh * math.log(max(lam_h, _EPS))
                nll += lam_a - ya * math.log(max(lam_a, _EPS))
                r_h = yh - lam_h
                r_a = ya - lam_a
                g_mu += r_h + r_a
                g_adv += r_h
                g_att[h] += r_h
                g_att[a] += r_a
                g_def[a] -= r_h
                g_def[h] -= r_a
            nll += 0.5 * self.ridge * (sum(x * x for x in attack) + sum(x * x for x in defence))

            for i in range(n_teams):
                g_att[i] -= self.ridge * attack[i]
                g_def[i] -= self.ridge * defence[i]

            # Adam update (maximising log likelihood == minimising nll).
            m_mu = beta1 * m_mu + (1 - beta1) * g_mu
            v_mu = beta2 * v_mu + (1 - beta2) * g_mu * g_mu
            m_adv = beta1 * m_adv + (1 - beta1) * g_adv
            v_adv = beta2 * v_adv + (1 - beta2) * g_adv * g_adv
            corr1 = 1 - beta1**step
            corr2 = 1 - beta2**step
            mu += self.learning_rate * (m_mu / corr1) / (math.sqrt(v_mu / corr2) + eps)
            home_adv += self.learning_rate * (m_adv / corr1) / (math.sqrt(v_adv / corr2) + eps)
            for i in range(n_teams):
                m_att[i] = beta1 * m_att[i] + (1 - beta1) * g_att[i]
                v_att[i] = beta2 * v_att[i] + (1 - beta2) * g_att[i] * g_att[i]
                m_def[i] = beta1 * m_def[i] + (1 - beta1) * g_def[i]
                v_def[i] = beta2 * v_def[i] + (1 - beta2) * g_def[i] * g_def[i]
                attack[i] += self.learning_rate * (m_att[i] / corr1) / (math.sqrt(v_att[i] / corr2) + eps)
                defence[i] += self.learning_rate * (m_def[i] / corr1) / (math.sqrt(v_def[i] / corr2) + eps)
            grad_norm = max(
                abs(g_mu),
                abs(g_adv),
                max((abs(g) for g in g_att), default=0.0),
                max((abs(g) for g in g_def), default=0.0),
            )
            if step % 500 == 0 and grad_norm < 1e-4:
                break

        self.params = PoissonParams(
            mu=mu,
            home_adv=home_adv,
            attack=dict(zip(teams, attack)),
            defence=dict(zip(teams, defence)),
            ridge=self.ridge,
            iterations=step,
            grad_norm=grad_norm,
            nll=nll,
        )
        if self.rho:
            self.rho = self._fit_rho(matches)
        return self

    def _strengths(self, home: str, away: str) -> Tuple[float, float]:
        if self.params is None:
            raise ModelError("model is not fitted")
        att_h = self.params.attack.get(home, 0.0)
        def_a = self.params.defence.get(away, 0.0)
        att_a = self.params.attack.get(away, 0.0)
        def_h = self.params.defence.get(home, 0.0)
        lam_h = math.exp(self.params.mu + self.params.home_adv + att_h - def_a)
        lam_a = math.exp(self.params.mu + att_a - def_h)
        return lam_h, lam_a

    def _fit_rho(self, matches: Sequence[Match]) -> float:
        """Grid-search the Dixon-Coles low-score dependence on training data.

        The comparison uses the full normalised score distribution, not just the
        four tau factors: the independent Poisson mass in those cells varies by
        fixture, so a tau-only objective would fit the wrong sign of rho.
        """
        prepared = []
        for match in matches:
            lam_h, lam_a = self._strengths(match.home, match.away)
            hp = [_poisson_pmf(lam_h, i) for i in range(2)]
            ap = [_poisson_pmf(lam_a, j) for j in range(2)]
            base = {(i, j): hp[i] * ap[j] for i in range(2) for j in range(2)}
            prepared.append((match.home_goals, match.away_goals, lam_h, lam_a, base))
        best_rho, best_ll = self.rho, -float("inf")
        for candidate in [x / 1000 for x in range(-200, 101, 5)]:
            ll = 0.0
            valid = True
            for yh, ya, lam_h, lam_a, base in prepared:
                tau = {
                    (i, j): self._tau(i, j, lam_h, lam_a, candidate)
                    for i in range(2)
                    for j in range(2)
                }
                if any(value <= 0 for value in tau.values()):
                    valid = False
                    break
                adjusted_total = 1.0 + sum(base[cell] * (tau[cell] - 1.0) for cell in base)
                p_actual = base.get((yh, ya), 0.0) * tau.get((yh, ya), 1.0) / adjusted_total
                if p_actual <= 0:
                    valid = False
                    break
                ll += math.log(p_actual)
            if valid and ll > best_ll:
                best_ll, best_rho = ll, candidate
        return best_rho

    @staticmethod
    def _tau(home_goals: int, away_goals: int, lam_h: float, lam_a: float, rho: float) -> float:
        if home_goals == 0 and away_goals == 0:
            return 1.0 - lam_h * lam_a * rho
        if home_goals == 1 and away_goals == 0:
            return 1.0 + lam_a * rho
        if home_goals == 0 and away_goals == 1:
            return 1.0 + lam_h * rho
        if home_goals == 1 and away_goals == 1:
            return 1.0 - rho
        return 1.0

    def predict(self, home: str, away: str) -> Dict[str, float]:
        lam_h, lam_a = self._strengths(home, away)
        home_probs = [_poisson_pmf(lam_h, i) for i in range(MAX_GOALS + 1)]
        away_probs = [_poisson_pmf(lam_a, j) for j in range(MAX_GOALS + 1)]
        matrix: List[List[float]] = []
        for i in range(MAX_GOALS + 1):
            row = []
            for j in range(MAX_GOALS + 1):
                p = home_probs[i] * away_probs[j]
                if self.rho and i <= 1 and j <= 1:
                    p *= self._tau(i, j, lam_h, lam_a, self.rho)
                row.append(p)
            matrix.append(row)
        total = sum(sum(row) for row in matrix)
        if total <= 0:
            raise ModelError("score matrix has no probability mass")
        probs = {"H": 0.0, "D": 0.0, "A": 0.0}
        for i, row in enumerate(matrix):
            for j, p in enumerate(row):
                probs[_outcome(i, j)] += p / total
        return _normalise(probs)


class DixonColesPoisson(PoissonStrength):
    """Poisson strengths with the Dixon-Coles 0-0/1-0/0-1/1-1 correction."""

    name = "poisson_dc"

    def __init__(self, ridge: float = 0.5, iterations: int = 4000, learning_rate: float = 0.05):
        super().__init__(ridge=ridge, iterations=iterations, learning_rate=learning_rate, rho=-0.05)


MODELS = {
    LeagueFrequency.name: LeagueFrequency,
    TeamFrequency.name: TeamFrequency,
    PoissonStrength.name: PoissonStrength,
    DixonColesPoisson.name: DixonColesPoisson,
}
