"""Experimental v1.2 Match Lab challenger.

This module is an additive challenger to the independent Poisson Match Lab
baseline in :mod:`courtpitch.labmodel`. It keeps the baseline untouched and
adds four transparent factors plus an Elo comparator:

* opponent strength adjustment through weighted attack and defence strengths;
* recency weighting with an exponential half-life;
* a Dixon-Coles correction for the four low scorelines;
* temperature scaling of the outcome probabilities, fitted only on earlier
  out-of-sample fixtures with abstention when the history is too short.

All walk-forward helpers compare the baseline, the challenger and the Elo
comparator on the exact same eligible fixtures.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from courtpitch.evaluate import brier as brier_score
from courtpitch.evaluate import log_loss as log_loss_score
from courtpitch.evaluate import predicted_outcome, rps as rps_score
from courtpitch.labmodel import MIN_FIXTURES
from courtpitch.labmodel import predict as baseline_predict

OUTCOMES = ("H", "D", "A")
MIN_CALIBRATION_SAMPLES = 60
HALF_LIFE_DAYS = 180.0
SMOOTHING_MATCHES = 8.0
FIT_ITERATIONS = 20
MAX_GOALS = 5
PROBABILITY_CUTOFF = 40
ELO_INITIAL = 1500.0
ELO_K = 20.0
HOME_ADVANTAGE = 65.0
RHO_STEP = 0.01
TEMPERATURE_GRID = tuple(round(step * 0.05, 2) for step in range(1, 41))

Result = Tuple[str, str, str, int, int]


def _poisson(mean: float, goals: int) -> float:
    return math.exp(-mean) * mean ** goals / math.factorial(goals)


def _parse_day(value: str) -> date:
    text = str(value)
    try:
        return date.fromisoformat(text[:10])
    except ValueError as error:
        raise ValueError(f"invalid date: {value!r}") from error


def _normalise_rows(results: Iterable[Sequence[object]]) -> List[Result]:
    rows: List[Result] = []
    for row in results:
        if len(row) != 5:
            raise ValueError("Each result must have five fields")
        day, home, away, hg, ag = row
        if hg is None or ag is None:
            continue
        if not isinstance(home, str) or not isinstance(away, str) or not home or not away:
            raise ValueError("invalid team")
        day_iso = _parse_day(str(day)).isoformat()
        try:
            home_goals = int(hg)
            away_goals = int(ag)
        except (TypeError, ValueError) as error:
            raise ValueError(f"invalid score: {hg!r}, {ag!r}") from error
        if home_goals < 0 or away_goals < 0:
            raise ValueError("scores must be non-negative")
        rows.append((day_iso, home, away, home_goals, away_goals))
    return rows


def _outcome_index(home_goals: int, away_goals: int) -> int:
    if home_goals > away_goals:
        return 0
    if home_goals == away_goals:
        return 1
    return 2


def _fixture_counts(rows: Iterable[Result]) -> Tuple[Dict[str, int], Dict[str, int]]:
    home_counts: Dict[str, int] = {}
    away_counts: Dict[str, int] = {}
    for _, home, away, _, _ in rows:
        home_counts[home] = home_counts.get(home, 0) + 1
        away_counts[away] = away_counts.get(away, 0) + 1
    return home_counts, away_counts


def tau(
    home_goals: int,
    away_goals: int,
    lam_h: float,
    lam_a: float,
    rho: float,
) -> float:
    """Dixon-Coles tau factor for the four low scorelines."""
    if home_goals == 0 and away_goals == 0:
        return 1.0 - lam_h * lam_a * rho
    if home_goals == 1 and away_goals == 0:
        return 1.0 + lam_a * rho
    if home_goals == 0 and away_goals == 1:
        return 1.0 + lam_h * rho
    if home_goals == 1 and away_goals == 1:
        return 1.0 - rho
    return 1.0


@dataclass(frozen=True)
class ModelParams:
    league_home: float
    league_away: float
    attack: Dict[str, float]
    defense: Dict[str, float]
    rho: float
    matches: int
    half_life_days: float
    smoothing_matches: float
    reference_day: str


def _fit_rho(
    weighted: Sequence[Tuple[str, str, int, int, float]],
    league_home: float,
    league_away: float,
    attack: Mapping[str, float],
    defense: Mapping[str, float],
) -> float:
    prepared = []
    for home, away, hg, ag, weight in weighted:
        lam_h = max(league_home * attack[home] * defense[away], 1e-9)
        lam_a = max(league_away * attack[away] * defense[home], 1e-9)
        hp = [_poisson(lam_h, 0), _poisson(lam_h, 1)]
        ap = [_poisson(lam_a, 0), _poisson(lam_a, 1)]
        base = {(i, j): hp[i] * ap[j] for i in range(2) for j in range(2)}
        prepared.append((hg, ag, lam_h, lam_a, base, weight))

    candidates = [round(-0.20 + index * RHO_STEP, 2) for index in range(41)]
    best_rho = 0.0
    best_ll = -math.inf
    for candidate in candidates:
        total_ll = 0.0
        valid = True
        for hg, ag, lam_h, lam_a, base, weight in prepared:
            low = {
                (i, j): tau(i, j, lam_h, lam_a, candidate)
                for i in range(2)
                for j in range(2)
            }
            if any(value <= 0.0 for value in low.values()):
                valid = False
                break
            adjusted_total = 1.0 + math.fsum(
                base[cell] * (low[cell] - 1.0) for cell in base
            )
            if adjusted_total <= 0.0:
                valid = False
                break
            if hg <= 1 and ag <= 1:
                base_actual = base[(hg, ag)]
                tau_actual = low[(hg, ag)]
            else:
                base_actual = _poisson(lam_h, hg) * _poisson(lam_a, ag)
                tau_actual = 1.0
            p_actual = base_actual * tau_actual / adjusted_total
            if p_actual <= 0.0:
                valid = False
                break
            total_ll += weight * math.log(p_actual)
        if not valid:
            continue
        if total_ll > best_ll + 1e-15:
            best_ll = total_ll
            best_rho = candidate
        elif abs(total_ll - best_ll) <= 1e-15 and abs(candidate) < abs(best_rho):
            best_ll = total_ll
            best_rho = candidate
    return best_rho


def fit_model(
    results: Iterable[Sequence[object]],
    cutoff_day: Optional[str] = None,
    *,
    half_life_days: float = HALF_LIFE_DAYS,
    smoothing_matches: float = SMOOTHING_MATCHES,
    iterations: int = FIT_ITERATIONS,
) -> ModelParams:
    """Fit the challenger on rows strictly earlier than ``cutoff_day``.

    Attack and defence strengths are solved by deterministic weighted
    iterative proportional fitting, so each team's rating accounts for the
    strength of its opponents. Older fixtures receive less weight through the
    exponential half-life. The Dixon-Coles rho is grid searched on the same
    weighted rows.
    """
    rows = _normalise_rows(results)
    if half_life_days <= 0.0:
        raise ValueError("half_life_days must be positive")
    if smoothing_matches < 0.0:
        raise ValueError("smoothing_matches must be non-negative")

    if cutoff_day is not None:
        cutoff = _parse_day(cutoff_day)
        rows = [row for row in rows if row[0] < cutoff.isoformat()]
        reference = cutoff
    else:
        if not rows:
            raise ValueError("Insufficient data: no earlier results")
        reference = _parse_day(max(row[0] for row in rows)) + timedelta(days=1)

    rows = sorted(rows, key=lambda row: (row[0], row[1], row[2], row[3], row[4]))
    if not rows:
        raise ValueError("Insufficient data: no earlier results")

    weighted: List[Tuple[str, str, int, int, float]] = []
    for day, home, away, hg, ag in rows:
        age_days = (reference - _parse_day(day)).days
        weight = 0.5 ** (age_days / half_life_days)
        weighted.append((home, away, hg, ag, weight))
    total_weight = math.fsum(item[4] for item in weighted)
    if total_weight <= 0.0:
        raise ValueError("Insufficient data: no weighted matches")

    league_home = math.fsum(item[4] * item[2] for item in weighted) / total_weight
    league_away = math.fsum(item[4] * item[3] for item in weighted) / total_weight
    if league_home <= 0.0 or league_away <= 0.0:
        raise ValueError("Insufficient data: league scoring baseline must be positive")

    teams = sorted({home for home, _, _, _, _ in weighted} | {away for _, away, _, _, _ in weighted})
    attack = {team: 1.0 for team in teams}
    defense = {team: 1.0 for team in teams}
    average_goals = 0.5 * (league_home + league_away)
    prior = smoothing_matches * average_goals

    for _ in range(iterations):
        new_attack: Dict[str, float] = {}
        new_defense: Dict[str, float] = {}
        for team in teams:
            goals_for = 0.0
            goals_against = 0.0
            attack_base = 0.0
            defense_base = 0.0
            for home, away, hg, ag, weight in weighted:
                if home == team:
                    goals_for += weight * hg
                    goals_against += weight * ag
                    attack_base += weight * league_home * defense[away]
                    defense_base += weight * league_away * attack[away]
                elif away == team:
                    goals_for += weight * ag
                    goals_against += weight * hg
                    attack_base += weight * league_away * defense[home]
                    defense_base += weight * league_home * attack[home]
            attack_denominator = attack_base + prior
            defense_denominator = defense_base + prior
            new_attack[team] = (goals_for + prior) / attack_denominator if attack_denominator > 0.0 else 1.0
            new_defense[team] = (goals_against + prior) / defense_denominator if defense_denominator > 0.0 else 1.0

        attack = {team: max(value, 1e-6) for team, value in new_attack.items()}
        defense = {team: max(value, 1e-6) for team, value in new_defense.items()}
        attack_log_mean = math.fsum(math.log(value) for value in attack.values()) / len(attack)
        defense_log_mean = math.fsum(math.log(value) for value in defense.values()) / len(defense)
        attack_scale = math.exp(attack_log_mean)
        defense_scale = math.exp(defense_log_mean)
        attack = {team: value / attack_scale for team, value in attack.items()}
        defense = {team: value / defense_scale for team, value in defense.items()}

    rho = _fit_rho(weighted, league_home, league_away, attack, defense)
    return ModelParams(
        league_home=float(league_home),
        league_away=float(league_away),
        attack=attack,
        defense=defense,
        rho=float(rho),
        matches=len(rows),
        half_life_days=float(half_life_days),
        smoothing_matches=float(smoothing_matches),
        reference_day=reference.isoformat(),
    )


def expected_goals(params: ModelParams, home: str, away: str) -> Tuple[float, float]:
    if home not in params.attack or away not in params.attack:
        raise ValueError("Insufficient data: unknown team")
    lam_h = params.league_home * params.attack[home] * params.defense[away]
    lam_a = params.league_away * params.attack[away] * params.defense[home]
    return max(float(lam_h), 1e-9), max(float(lam_a), 1e-9)


def predict_from_params(params: ModelParams, home: str, away: str) -> Dict[str, object]:
    lam_h, lam_a = expected_goals(params, home, away)
    home_pmf = [_poisson(lam_h, goals) for goals in range(PROBABILITY_CUTOFF)]
    away_pmf = [_poisson(lam_a, goals) for goals in range(PROBABILITY_CUTOFF)]
    rho = params.rho

    home_win = 0.0
    draw = 0.0
    away_win = 0.0
    for i, home_prob in enumerate(home_pmf):
        for j, away_prob in enumerate(away_pmf):
            prob = home_prob * away_prob
            if rho != 0.0 and i <= 1 and j <= 1:
                prob *= max(tau(i, j, lam_h, lam_a, rho), 1e-9)
            if i > j:
                home_win += prob
            elif i == j:
                draw += prob
            else:
                away_win += prob
    total = math.fsum((home_win, draw, away_win))
    if total <= 0.0:
        raise ValueError("score matrix has no probability mass")
    raw_probabilities = (
        home_win / total,
        draw / total,
        away_win / total,
    )

    grid: List[List[float]] = []
    for i in range(MAX_GOALS + 1):
        row: List[float] = []
        for j in range(MAX_GOALS + 1):
            prob = home_pmf[i] * away_pmf[j]
            if rho != 0.0 and i <= 1 and j <= 1:
                prob *= max(tau(i, j, lam_h, lam_a, rho), 1e-9)
            row.append(prob / total)
        grid.append(row)

    ranked = sorted(
        (
            (i, j, grid[i][j])
            for i in range(MAX_GOALS + 1)
            for j in range(MAX_GOALS + 1)
        ),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    return {
        "home_goals": float(lam_h),
        "away_goals": float(lam_a),
        "raw_probabilities": raw_probabilities,
        "scores": ranked[:5],
        "grid": grid,
        "rho": float(rho),
    }


@dataclass(frozen=True)
class CalibrationFit:
    applied: bool
    temperature: float
    samples: int
    min_samples: int
    reason: str
    log_loss_before: Optional[float]
    log_loss_after: Optional[float]


def apply_calibration(
    probabilities: Sequence[float], temperature: float
) -> Tuple[float, float, float]:
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    if len(probabilities) != 3:
        raise ValueError("probabilities must have three outcomes")
    values = [max(float(value), 0.0) ** temperature for value in probabilities]
    total = math.fsum(values)
    if total <= 0.0:
        raise ValueError("probabilities must have positive mass")
    return (values[0] / total, values[1] / total, values[2] / total)


def fit_temperature(
    pairs: Sequence[Tuple[Sequence[float], int]],
    min_samples: int = MIN_CALIBRATION_SAMPLES,
) -> CalibrationFit:
    """Fit temperature scaling on earlier out-of-sample predictions.

    The fit abstains when fewer than ``min_samples`` pairs are available, or
    when a temperature cannot be evaluated. It never sees the fixture it
    scores.
    """
    if min_samples < 1:
        raise ValueError("min_samples must be positive")
    samples = 0
    prepared: List[Tuple[Tuple[float, float, float], int]] = []
    for probabilities, outcome in pairs:
        if len(probabilities) != 3:
            raise ValueError("probabilities must have three outcomes")
        if outcome not in (0, 1, 2):
            raise ValueError("outcome index must be 0, 1 or 2")
        prepared.append((apply_calibration(probabilities, 1.0), int(outcome)))
        samples += 1

    if samples < min_samples:
        return CalibrationFit(
            applied=False,
            temperature=1.0,
            samples=samples,
            min_samples=min_samples,
            reason=(
                f"insufficient calibration history: {samples} earlier out-of-sample "
                f"matches, need {min_samples}"
            ),
            log_loss_before=None,
            log_loss_after=None,
        )

    before = 0.0
    for probs, outcome in prepared:
        before += -math.log(max(probs[outcome], 1e-15))
    before /= len(prepared)

    best_temperature = 1.0
    best_loss = math.inf
    for temperature in TEMPERATURE_GRID:
        losses = 0.0
        for probs, outcome in prepared:
            adjusted = apply_calibration(probs, temperature)
            losses += -math.log(max(adjusted[outcome], 1e-15))
        mean_loss = losses / len(prepared)
        candidate_key = (mean_loss, abs(temperature - 1.0), temperature)
        best_key = (best_loss, abs(best_temperature - 1.0), best_temperature)
        if candidate_key < best_key:
            best_loss = mean_loss
            best_temperature = temperature

    return CalibrationFit(
        applied=True,
        temperature=float(best_temperature),
        samples=samples,
        min_samples=min_samples,
        reason=f"fitted on {samples} earlier out-of-sample matches",
        log_loss_before=float(before),
        log_loss_after=float(best_loss),
    )


def elo_ratings(
    results: Iterable[Sequence[object]],
    cutoff_day: Optional[str] = None,
    *,
    k: float = ELO_K,
    home_advantage: float = HOME_ADVANTAGE,
    initial: float = ELO_INITIAL,
) -> Dict[str, float]:
    rows = _normalise_rows(results)
    if cutoff_day is not None:
        cutoff = _parse_day(cutoff_day)
        rows = [row for row in rows if row[0] < cutoff.isoformat()]
    ratings: Dict[str, float] = {}
    groups: Dict[str, List[Result]] = {}
    for row in rows:
        ratings.setdefault(row[1], float(initial))
        ratings.setdefault(row[2], float(initial))
        groups.setdefault(row[0], []).append(row)
    for day in sorted(groups):
        matches = sorted(groups[day], key=lambda row: (row[1], row[2], row[3], row[4]))
        deltas = {team: 0.0 for team in ratings}
        for _, home, away, hg, ag in matches:
            rating_home = ratings[home]
            rating_away = ratings[away]
            expected = 1.0 / (
                1.0 + 10.0 ** (-((rating_home + home_advantage) - rating_away) / 400.0)
            )
            actual = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
            deltas[home] += k * (actual - expected)
            deltas[away] += k * ((1.0 - actual) - (1.0 - expected))
        for team, delta in deltas.items():
            ratings[team] = ratings[team] + delta
    return ratings


def _elo_probabilities_from_ratings(
    ratings: Mapping[str, float],
    home: str,
    away: str,
    *,
    home_advantage: float = HOME_ADVANTAGE,
) -> Tuple[float, float, float]:
    rating_home = ratings.get(home, ELO_INITIAL)
    rating_away = ratings.get(away, ELO_INITIAL)
    difference = (rating_home + home_advantage) - rating_away
    expected = 1.0 / (1.0 + 10.0 ** (-difference / 400.0))
    draw = 0.20 + 0.08 * math.exp(-((difference / 250.0) ** 2))
    home_prob = max(expected - 0.5 * draw, 1e-6)
    draw_prob = max(draw, 1e-6)
    away_prob = max(1.0 - expected - 0.5 * draw, 1e-6)
    total = math.fsum((home_prob, draw_prob, away_prob))
    return (home_prob / total, draw_prob / total, away_prob / total)


def elo_probabilities(
    results: Iterable[Sequence[object]],
    home: str,
    away: str,
    cutoff_day: Optional[str] = None,
    *,
    k: float = ELO_K,
    home_advantage: float = HOME_ADVANTAGE,
    initial: float = ELO_INITIAL,
) -> Tuple[float, float, float]:
    ratings = elo_ratings(
        results,
        cutoff_day=cutoff_day,
        k=k,
        home_advantage=home_advantage,
        initial=initial,
    )
    return _elo_probabilities_from_ratings(
        ratings, home, away, home_advantage=home_advantage
    )


def _calibration_pairs(
    rows: Sequence[Result],
    *,
    half_life_days: float,
    smoothing_matches: float,
) -> List[Tuple[Tuple[float, float, float], int]]:
    pairs: List[Tuple[Tuple[float, float, float], int]] = []
    days = sorted({row[0] for row in rows})
    for day in days:
        day_rows = sorted(
            (row for row in rows if row[0] == day),
            key=lambda row: (row[1], row[2], row[3], row[4]),
        )
        try:
            params = fit_model(
                rows,
                cutoff_day=day,
                half_life_days=half_life_days,
                smoothing_matches=smoothing_matches,
            )
        except ValueError:
            continue
        train = [row for row in rows if row[0] < day]
        home_counts, away_counts = _fixture_counts(train)
        for _, home, away, hg, ag in day_rows:
            if home_counts.get(home, 0) < MIN_FIXTURES:
                continue
            if away_counts.get(away, 0) < MIN_FIXTURES:
                continue
            try:
                raw = predict_from_params(params, home, away)["raw_probabilities"]
            except ValueError:
                continue
            pairs.append((tuple(raw), _outcome_index(hg, ag)))
    return pairs


def predict(
    results: Iterable[Sequence[object]],
    home: str,
    away: str,
    cutoff_day: Optional[str] = None,
    *,
    calibrate: bool = True,
    half_life_days: float = HALF_LIFE_DAYS,
    smoothing_matches: float = SMOOTHING_MATCHES,
    min_calibration_samples: int = MIN_CALIBRATION_SAMPLES,
) -> Dict[str, object]:
    """Predict one match with the experimental challenger.

    Rows on or after ``cutoff_day`` are ignored. The returned keys include
    every baseline output key plus raw probabilities, Elo values, readable
    factor explanations and the calibration decision.
    """
    rows = _normalise_rows(results)
    if cutoff_day is not None:
        cutoff = _parse_day(cutoff_day)
        rows = [row for row in rows if row[0] < cutoff.isoformat()]
    if not rows:
        raise ValueError("Insufficient data: results list is empty")

    home_counts, away_counts = _fixture_counts(rows)
    home_fixtures = home_counts.get(home, 0)
    away_fixtures = away_counts.get(away, 0)
    if home_fixtures < MIN_FIXTURES:
        raise ValueError(
            f"Insufficient data: {home} has {home_fixtures} home fixtures, "
            f"need at least {MIN_FIXTURES}"
        )
    if away_fixtures < MIN_FIXTURES:
        raise ValueError(
            f"Insufficient data: {away} has {away_fixtures} away fixtures, "
            f"need at least {MIN_FIXTURES}"
        )

    params = fit_model(
        rows,
        cutoff_day=cutoff_day,
        half_life_days=half_life_days,
        smoothing_matches=smoothing_matches,
    )
    model = predict_from_params(params, home, away)
    raw_probabilities = tuple(model["raw_probabilities"])

    ratings = elo_ratings(rows)
    home_elo = ratings.get(home, ELO_INITIAL)
    away_elo = ratings.get(away, ELO_INITIAL)
    elo_probs = _elo_probabilities_from_ratings(ratings, home, away)

    if calibrate:
        pairs = _calibration_pairs(
            rows,
            half_life_days=half_life_days,
            smoothing_matches=smoothing_matches,
        )
        calibration_fit = fit_temperature(pairs, min_samples=min_calibration_samples)
    else:
        calibration_fit = CalibrationFit(
            applied=False,
            temperature=1.0,
            samples=0,
            min_samples=min_calibration_samples,
            reason="calibration disabled",
            log_loss_before=None,
            log_loss_after=None,
        )

    if calibration_fit.applied:
        probabilities = apply_calibration(raw_probabilities, calibration_fit.temperature)
    else:
        probabilities = raw_probabilities

    calibration = {
        "applied": calibration_fit.applied,
        "temperature": calibration_fit.temperature,
        "samples": calibration_fit.samples,
        "min_samples": calibration_fit.min_samples,
        "reason": calibration_fit.reason,
        "log_loss_before": calibration_fit.log_loss_before,
        "log_loss_after": calibration_fit.log_loss_after,
    }
    calibration_text = (
        f"Probability calibration: temperature {calibration_fit.temperature:.2f} "
        f"fitted on {calibration_fit.samples} earlier out-of-sample matches."
        if calibration_fit.applied
        else f"Probability calibration abstained: {calibration_fit.reason}."
    )
    factors = [
        (
            f"Elo comparator: {home} rating {home_elo:.0f}, {away} rating {away_elo:.0f}; "
            f"Elo outcome probabilities {elo_probs[0]:.1%}, {elo_probs[1]:.1%}, {elo_probs[2]:.1%}."
        ),
        (
            f"Opponent strength adjustment: attack and defence strengths are fitted against "
            f"each opponent, giving expected goals {model['home_goals']:.2f} for {home} and "
            f"{model['away_goals']:.2f} for {away}."
        ),
        (
            f"Recency weighting: matches decay with a {half_life_days:.0f} day half-life, "
            "so recent results carry more weight."
        ),
        (
            f"Dixon-Coles low score correction: rho {params.rho:+.3f} fitted on "
            f"{params.matches} earlier matches adjusts 0-0, 1-0, 0-1 and 1-1 scorelines."
        ),
        calibration_text,
    ]

    return {
        "home_goals": model["home_goals"],
        "away_goals": model["away_goals"],
        "probabilities": probabilities,
        "raw_probabilities": raw_probabilities,
        "scores": model["scores"],
        "grid": model["grid"],
        "rho": params.rho,
        "elo_probabilities": elo_probs,
        "home_elo": float(home_elo),
        "away_elo": float(away_elo),
        "factors": factors,
        "calibration": calibration,
    }


def _score_metrics(
    predictions: Sequence[Mapping[str, object]], model_key: str
) -> Dict[str, float]:
    if not predictions:
        raise ValueError("No eligible fixtures")
    losses = 0.0
    briers = 0.0
    rpss = 0.0
    hits = 0
    for row in predictions:
        probs = row[model_key]
        mapping = {"H": probs[0], "D": probs[1], "A": probs[2]}
        outcome = row["outcome"]
        losses += log_loss_score(mapping, outcome)
        briers += brier_score(mapping, outcome)
        rpss += rps_score(mapping, outcome)
        hits += 1 if predicted_outcome(mapping) == outcome else 0
    n = len(predictions)
    return {
        "n": n,
        "log_loss": losses / n,
        "brier": briers / n,
        "rps": rpss / n,
        "accuracy": hits / n,
    }


def evaluate_walk_forward(
    results: Iterable[Sequence[object]],
    *,
    half_life_days: float = HALF_LIFE_DAYS,
    smoothing_matches: float = SMOOTHING_MATCHES,
    min_calibration_samples: int = MIN_CALIBRATION_SAMPLES,
) -> Dict[str, object]:
    """Walk-forward comparison of baseline, challenger and Elo comparator.

    Each match day is predicted using only strictly earlier days. Every model
    is scored on the same eligible fixtures, and the calibration pairs added
    after a day are available only to later days.
    """
    rows = _normalise_rows(results)
    if not rows:
        raise ValueError("No eligible fixtures")
    rows = sorted(rows, key=lambda row: (row[0], row[1], row[2], row[3], row[4]))
    days = sorted({row[0] for row in rows})
    pairs: List[Tuple[Tuple[float, float, float], int]] = []
    predictions: List[Dict[str, object]] = []
    skipped = 0

    for day in days:
        past = [row for row in rows if row[0] < day]
        day_rows = [row for row in rows if row[0] == day]
        params: Optional[ModelParams] = None
        ratings: Dict[str, float] = {}
        if past:
            try:
                params = fit_model(
                    past,
                    cutoff_day=day,
                    half_life_days=half_life_days,
                    smoothing_matches=smoothing_matches,
                )
            except ValueError:
                params = None
            ratings = elo_ratings(past)
        calibration_fit = fit_temperature(
            pairs, min_samples=min_calibration_samples
        )
        for _, home, away, hg, ag in day_rows:
            try:
                base = baseline_predict(past, home, away)
            except (ValueError, TypeError):
                skipped += 1
                continue
            if params is None:
                skipped += 1
                continue
            try:
                challenger = predict_from_params(params, home, away)
            except ValueError:
                skipped += 1
                continue
            raw = tuple(challenger["raw_probabilities"])
            probabilities = (
                apply_calibration(raw, calibration_fit.temperature)
                if calibration_fit.applied
                else raw
            )
            elo_probs = _elo_probabilities_from_ratings(ratings, home, away)
            outcome_index = _outcome_index(hg, ag)
            predictions.append(
                {
                    "day": day,
                    "home": home,
                    "away": away,
                    "home_score": hg,
                    "away_score": ag,
                    "outcome": OUTCOMES[outcome_index],
                    "baseline": tuple(base["probabilities"]),
                    "challenger": probabilities,
                    "challenger_raw": raw,
                    "elo": elo_probs,
                    "calibration_applied": calibration_fit.applied,
                    "temperature": (
                        calibration_fit.temperature
                        if calibration_fit.applied
                        else None
                    ),
                    "calibration_reason": calibration_fit.reason,
                }
            )
            pairs.append((raw, outcome_index))

    if not predictions:
        raise ValueError("No eligible fixtures")
    models = {
        "baseline": _score_metrics(predictions, "baseline"),
        "challenger": _score_metrics(predictions, "challenger"),
        "challenger_raw": _score_metrics(predictions, "challenger_raw"),
        "elo": _score_metrics(predictions, "elo"),
    }
    applied = sum(1 for row in predictions if row["calibration_applied"])
    return {
        "n": len(predictions),
        "skipped": skipped,
        "models": models,
        "calibration": {
            "applied": applied,
            "abstained": len(predictions) - applied,
            "min_samples": min_calibration_samples,
        },
        "predictions": predictions,
    }
