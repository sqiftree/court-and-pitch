"""Read only backtest view over the bundled offline cohort.

The backtest replays the existing walk-forward engine on the bundled fixture
cohort and scores two real models on the same matches:

* the chronological frequency baseline from ``courtpitch.baseline``;
* the ridge-shrunk Poisson goals model from ``courtpitch.goals``.

Every model reports coverage, log loss, Brier, RPS and calibration. Paired
differences use only the overlap of predictions and a seeded weekly block
bootstrap interval. When a model abstains or overlap is zero, the screen says
so and never invents a number.
"""

from __future__ import annotations

import html
import math
import random
import zlib
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs

from courtpitch.baseline import Prediction, walk_forward
from courtpitch.data import Fixture, load_fixtures
from courtpitch.evaluate import (
    brier,
    log_loss,
    predicted_outcome,
    reliability_table,
    rps,
)
from courtpitch.goals import M2Fixture, PoissonGoalsModel

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COHORT = ROOT / "data" / "synthetic_fixtures.csv"
DEFAULT_SEED = 20261206
DEFAULT_ALPHA = 1.0
DEFAULT_BOOTSTRAP_ITERATIONS = 2000
DEFAULT_CONFIDENCE = 0.95
DEFAULT_MAX_GOALS = 20
DEFAULT_MAX_TAIL_MASS = 1e-4
OUTCOMES = ("H", "D", "A")
METRICS = ("log_loss", "brier", "rps", "accuracy")
PAIRED_METRICS = ("log_loss", "brier", "rps")
METRIC_LABELS = {
    "log_loss": "Log loss",
    "brier": "Brier",
    "rps": "RPS",
    "accuracy": "Accuracy",
}


class BacktestError(ValueError):
    """A backtest request or input that cannot be honoured as asked."""

    def __init__(
        self,
        code: str,
        message: str,
        detail: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


def parse_seed(query: str) -> int:
    """Read the optional seed query parameter. Missing means the fixed default."""

    params = parse_qs(query or "", keep_blank_values=True)
    if "seed" not in params:
        return DEFAULT_SEED
    raw = params["seed"][0]
    if raw == "":
        raise BacktestError("bad_seed", "seed must be an integer", {"seed": raw})
    try:
        seed = int(raw)
    except ValueError as error:
        raise BacktestError("bad_seed", "seed must be an integer", {"seed": raw}) from error
    if seed < 0 or seed > 0xFFFFFFFF:
        raise BacktestError(
            "bad_seed",
            "seed must be between 0 and 4294967295",
            {"seed": raw},
        )
    return seed


def _validate_options(
    seed: int,
    alpha: float,
    window: Optional[int],
    bootstrap_iterations: int,
    confidence: float,
    max_goals: int,
    max_tail_mass: float,
) -> None:
    if not isinstance(seed, int):
        raise BacktestError("bad_seed", "seed must be an integer", {"seed": seed})
    if not isinstance(bootstrap_iterations, int) or bootstrap_iterations < 1:
        raise BacktestError(
            "bad_bootstrap",
            "bootstrap iterations must be a positive integer",
            {"iterations": bootstrap_iterations},
        )
    if not 0.0 < confidence < 1.0:
        raise BacktestError(
            "bad_confidence",
            "confidence must be strictly between 0 and 1",
            {"confidence": confidence},
        )
    if not alpha > 0.0 or not math.isfinite(alpha):
        raise BacktestError(
            "bad_alpha",
            "alpha must be finite and greater than 0",
            {"alpha": alpha},
        )
    if window is not None and (not isinstance(window, int) or window < 1):
        raise BacktestError(
            "bad_window",
            "window must be None or a positive integer",
            {"window": window},
        )
    if not isinstance(max_goals, int) or max_goals < 1:
        raise BacktestError(
            "bad_max_goals",
            "max_goals must be a positive integer",
            {"max_goals": max_goals},
        )
    if not max_tail_mass >= 0.0 or not math.isfinite(max_tail_mass):
        raise BacktestError(
            "bad_max_tail_mass",
            "max_tail_mass must be finite and non negative",
            {"max_tail_mass": max_tail_mass},
        )


def _matchweek_key(kickoff: Any) -> str:
    calendar = kickoff.isocalendar()
    return f"{calendar[0]}-W{calendar[1]:02d}"


def _ordered_fixtures(fixtures: Iterable[Fixture]) -> List[Fixture]:
    return sorted(fixtures, key=lambda item: (item.kickoff, item.fixture_id))


def _load_fixtures(source: Any) -> Tuple[List[Fixture], Path, bool]:
    if source is None:
        path = DEFAULT_COHORT
        fixtures = load_fixtures(path)
        return _ordered_fixtures(fixtures), path, True

    if isinstance(source, (str, Path)):
        path = Path(source)
        fixtures = load_fixtures(path)
        return _ordered_fixtures(fixtures), path, "synthetic" in path.name.lower()

    return _ordered_fixtures(list(source)), DEFAULT_COHORT, True


def _baseline_predictions(
    fixtures: Sequence[Fixture], alpha: float, window: Optional[int]
) -> Dict[str, Dict[str, float]]:
    predictions = walk_forward(fixtures, alpha=alpha, window=window)
    return {item.fixture.fixture_id: dict(item.probs) for item in predictions}


def _as_m2_fixture(fixture: Fixture) -> M2Fixture:
    return M2Fixture(
        fixture_id=fixture.fixture_id,
        kickoff=fixture.kickoff,
        home=fixture.home,
        away=fixture.away,
        home_goals=fixture.home_goals,
        away_goals=fixture.away_goals,
        observed_at=fixture.kickoff + timedelta(hours=2),
    )


def _poisson_predictions(
    fixtures: Sequence[Fixture],
    max_goals: int,
    max_tail_mass: float,
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, str]]:
    """Walk forward with the existing Poisson goals engine.

    A simultaneity group is predicted from strictly earlier kickoffs only.
    The engine abstains when the truncated score grid leaves too much tail
    mass; that fixture is recorded instead of being silently dropped.
    """

    predictions: Dict[str, Dict[str, float]] = {}
    abstentions: Dict[str, str] = {}
    history: List[M2Fixture] = []
    index = 0
    while index < len(fixtures):
        group = [fixtures[index]]
        index += 1
        while index < len(fixtures) and fixtures[index].kickoff == group[0].kickoff:
            group.append(fixtures[index])
            index += 1
        model = PoissonGoalsModel().fit(history)
        for fixture in group:
            result = model.predict_1x2(
                fixture.home,
                fixture.away,
                max_goals=max_goals,
                max_tail_mass=max_tail_mass,
                on_tail_exceeded="abstain",
            )
            if result.abstained or result.probs is None:
                abstentions[fixture.fixture_id] = result.abstain_reason or "no_probability"
            else:
                predictions[fixture.fixture_id] = dict(result.probs)
        history.extend(_as_m2_fixture(fixture) for fixture in group)
    return predictions, abstentions


def _score_rows(
    fixtures: Sequence[Fixture],
    predictions: Mapping[str, Mapping[str, float]],
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for fixture in fixtures:
        probs = predictions.get(fixture.fixture_id)
        if probs is None:
            continue
        outcome = fixture.result
        rows.append(
            {
                "fixture": fixture,
                "probs": dict(probs),
                "block": _matchweek_key(fixture.kickoff),
                "log_loss": log_loss(probs, outcome),
                "brier": brier(probs, outcome),
                "rps": rps(probs, outcome),
                "accuracy": 1.0 if predicted_outcome(probs) == outcome else 0.0,
            }
        )
    return rows


def _metric_mean(rows: Sequence[Mapping[str, Any]], metric: str) -> Optional[float]:
    if not rows:
        return None
    return sum(float(row[metric]) for row in rows) / len(rows)


def _block_totals(
    rows: Sequence[Mapping[str, Any]], metric: str
) -> List[Tuple[str, float, int]]:
    cells: Dict[str, List[float]] = {}
    for row in rows:
        block = str(row["block"])
        cell = cells.setdefault(block, [0.0, 0.0])
        cell[0] += float(row[metric])
        cell[1] += 1.0
    return [
        (block, cells[block][0], int(cells[block][1]))
        for block in sorted(cells)
    ]


def _quantile(ordered: Sequence[float], probability: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    position = probability * (len(ordered) - 1)
    low = int(math.floor(position))
    high = int(math.ceil(position))
    if low == high:
        return ordered[low]
    weight = position - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def _derived_seed(seed: int, key: str) -> int:
    return (int(seed) + zlib.crc32(key.encode("utf-8"))) & 0xFFFFFFFF


def _bootstrap_interval(
    block_totals: Sequence[Tuple[str, float, int]],
    *,
    iterations: int,
    confidence: float,
    seed: int,
) -> Optional[List[float]]:
    if not block_totals:
        return None
    rng = random.Random(seed)
    block_count = len(block_totals)
    means: List[float] = []
    for _ in range(iterations):
        total = 0.0
        count = 0
        for _ in range(block_count):
            _, block_sum, block_n = block_totals[rng.randrange(block_count)]
            total += block_sum
            count += block_n
        means.append(total / count if count else 0.0)
    means.sort()
    tail = (1.0 - confidence) / 2.0
    return [_quantile(means, tail), _quantile(means, 1.0 - tail)]


def _calibration(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    predictions = [
        Prediction(fixture=row["fixture"], probs=dict(row["probs"]), history_size=0)
        for row in rows
    ]
    table = reliability_table(predictions)
    reliability: Dict[str, List[Dict[str, Any]]] = {}
    weighted_gap = 0.0
    weighted_count = 0
    for outcome in OUTCOMES:
        bins: List[Dict[str, Any]] = []
        for item in table[outcome]:
            gap = item.calibration_gap
            bins.append(
                {
                    "outcome": item.outcome,
                    "low": item.low,
                    "high": item.high,
                    "count": item.count,
                    "mean_prob": item.mean_prob,
                    "empirical_rate": item.empirical_rate,
                    "calibration_gap": gap,
                }
            )
            if item.count and gap is not None:
                weighted_gap += abs(gap) * item.count
                weighted_count += item.count
        reliability[outcome] = bins
    return {
        "n": len(rows),
        "ece": (weighted_gap / weighted_count) if weighted_count else None,
        "reliability": reliability,
        "note": (
            "Empirical rates and gaps are None for empty bins; missing numbers are "
            "never filled with zero."
        ),
    }


def _model_payload(
    *,
    name: str,
    label: str,
    description: str,
    engine: str,
    fixtures: Sequence[Fixture],
    rows: Sequence[Mapping[str, Any]],
    abstentions: Mapping[str, str],
    seed: int,
    bootstrap_iterations: int,
    confidence: float,
) -> Dict[str, Any]:
    cohort_n = len(fixtures)
    n = len(rows)
    metrics: Dict[str, Dict[str, Any]] = {}
    for metric in METRICS:
        point = _metric_mean(rows, metric)
        interval = (
            _bootstrap_interval(
                _block_totals(rows, metric),
                iterations=bootstrap_iterations,
                confidence=confidence,
                seed=_derived_seed(seed, f"{name}:{metric}"),
            )
            if rows
            else None
        )
        metrics[metric] = {"value": point, "n": n, "interval": interval}

    if n == 0:
        status = "abstained" if cohort_n else "no_cohort"
    elif n < cohort_n:
        status = "partial"
    else:
        status = "ok"

    abstention_rows = [
        {
            "fixture_id": fixture.fixture_id,
            "kickoff": fixture.kickoff.isoformat(),
            "reason": str(abstentions[fixture.fixture_id]),
        }
        for fixture in fixtures
        if fixture.fixture_id in abstentions
    ]

    payload: Dict[str, Any] = {
        "name": name,
        "label": label,
        "description": description,
        "engine": engine,
        "status": status,
        "cohort_n": cohort_n,
        "n": n,
        "predicted": n,
        "abstained": len(abstention_rows),
        "coverage": (n / cohort_n) if cohort_n else 0.0,
        "metrics": metrics,
        "confidence_intervals": {
            metric: metrics[metric]["interval"] for metric in METRICS
        },
        "calibration": _calibration(rows),
        "abstentions": abstention_rows,
    }
    for metric in METRICS:
        payload[metric] = metrics[metric]["value"]
    return payload


def _paired_rows(
    reference_rows: Sequence[Mapping[str, Any]],
    challenger_rows: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    challenger_by_id = {
        row["fixture"].fixture_id: row for row in challenger_rows
    }
    pairs: List[Dict[str, Any]] = []
    for reference in reference_rows:
        fixture_id = reference["fixture"].fixture_id
        challenger = challenger_by_id.get(fixture_id)
        if challenger is None:
            continue
        pair: Dict[str, Any] = {
            "fixture": reference["fixture"],
            "block": reference["block"],
        }
        for metric in PAIRED_METRICS:
            pair[metric] = float(challenger[metric]) - float(reference[metric])
        pairs.append(pair)
    return pairs


def _paired_detail(
    pairs: Sequence[Mapping[str, Any]],
    *,
    metric: str,
    challenger: str,
    reference: str,
    cohort_n: int,
    seed: int,
    bootstrap_iterations: int,
    confidence: float,
    reason: Optional[str],
) -> Dict[str, Any]:
    n = len(pairs)
    common = {
        "metric": metric,
        "challenger": challenger,
        "reference": reference,
        "direction": "challenger_minus_reference",
        "n": n,
        "cohort_n": cohort_n,
        "overlap_n": n,
        "confidence": confidence,
        "bootstrap": {
            "method": "weekly_block",
            "unit": "matchweek",
            "iterations": bootstrap_iterations,
            "seed": seed,
            "confidence": confidence,
            "blocks": len({str(pair["block"]) for pair in pairs}),
            "resampling": "with_replacement",
        },
    }
    if not pairs:
        common.update(
            {
                "status": "not_estimable",
                "label": "not estimable",
                "difference": None,
                "mean_difference": None,
                "interval": None,
                "reason": reason,
                "message": f"not estimable: {reason}",
                "metrics": {},
            }
        )
        return common

    difference = sum(float(pair[metric]) for pair in pairs) / n
    interval = _bootstrap_interval(
        _block_totals(pairs, metric),
        iterations=bootstrap_iterations,
        confidence=confidence,
        seed=_derived_seed(seed, f"paired:{challenger}:{reference}:{metric}"),
    )
    common.update(
        {
            "status": "estimated",
            "label": "estimated",
            "difference": difference,
            "mean_difference": difference,
            "interval": interval,
            "reason": None,
            "message": "",
        }
    )
    return common


def _cohort_payload(
    fixtures: Sequence[Fixture],
    path: Path,
    synthetic: bool,
) -> Dict[str, Any]:
    weeks: List[str] = []
    for fixture in fixtures:
        week = _matchweek_key(fixture.kickoff)
        if week not in weeks:
            weeks.append(week)
    try:
        display_path = str(path.resolve().relative_to(ROOT))
    except ValueError:
        display_path = str(path)
    return {
        "id": "bundled-synthetic" if synthetic else "offline-cohort",
        "label": (
            "Bundled synthetic fixture cohort"
            if synthetic
            else "Offline fixture cohort"
        ),
        "path": display_path,
        "mode": "synthetic" if synthetic else "replay",
        "synthetic": bool(synthetic),
        "n": len(fixtures),
        "matchweeks": len(weeks),
        "matchweek_labels": weeks,
        "first_kickoff": fixtures[0].kickoff.isoformat() if fixtures else None,
        "last_kickoff": fixtures[-1].kickoff.isoformat() if fixtures else None,
        "engine": [
            "courtpitch.evaluate",
            "courtpitch.baseline.walk_forward",
            "courtpitch.goals.PoissonGoalsModel",
        ],
        "note": (
            "Synthetic fixtures: invented teams and scorelines. Not measured data."
            if synthetic
            else "Offline fixture cohort from the supplied source."
        ),
    }


def run_backtest(
    *,
    seed: int = DEFAULT_SEED,
    fixtures: Any = None,
    alpha: float = DEFAULT_ALPHA,
    window: Optional[int] = None,
    bootstrap_iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    confidence: float = DEFAULT_CONFIDENCE,
    max_goals: int = DEFAULT_MAX_GOALS,
    max_tail_mass: float = DEFAULT_MAX_TAIL_MASS,
) -> Dict[str, Any]:
    """Score the bundled cohort and return the complete JSON payload."""

    _validate_options(
        seed,
        alpha,
        window,
        bootstrap_iterations,
        confidence,
        max_goals,
        max_tail_mass,
    )
    cohort_fixtures, cohort_path, synthetic = _load_fixtures(fixtures)
    cohort_n = len(cohort_fixtures)

    baseline_predictions = _baseline_predictions(cohort_fixtures, alpha, window)
    baseline_rows = _score_rows(cohort_fixtures, baseline_predictions)
    poisson_predictions, poisson_abstentions = _poisson_predictions(
        cohort_fixtures, max_goals, max_tail_mass
    )
    poisson_rows = _score_rows(cohort_fixtures, poisson_predictions)

    baseline = _model_payload(
        name="baseline",
        label="Outcome frequency baseline",
        description=(
            "Laplace-smoothed home/draw/away frequencies from earlier kickoffs only."
        ),
        engine="courtpitch.baseline.walk_forward",
        fixtures=cohort_fixtures,
        rows=baseline_rows,
        abstentions={},
        seed=seed,
        bootstrap_iterations=bootstrap_iterations,
        confidence=confidence,
    )
    poisson = _model_payload(
        name="poisson_goals",
        label="Poisson goals model",
        description=(
            "Ridge-shrunk team attack and defence strengths over a truncated "
            "score grid. Abstains when tail mass is too large."
        ),
        engine="courtpitch.goals.PoissonGoalsModel",
        fixtures=cohort_fixtures,
        rows=poisson_rows,
        abstentions=poisson_abstentions,
        seed=seed,
        bootstrap_iterations=bootstrap_iterations,
        confidence=confidence,
    )

    if cohort_n == 0:
        overlap_reason = "cohort is empty; paired score is not estimable"
    else:
        overlap_reason = (
            "no overlapping predictions between poisson_goals and baseline; "
            "paired score is not estimable"
        )

    pairs = _paired_rows(baseline_rows, poisson_rows)
    paired_metrics = {
        metric: _paired_detail(
            pairs,
            metric=metric,
            challenger="poisson_goals",
            reference="baseline",
            cohort_n=cohort_n,
            seed=seed,
            bootstrap_iterations=bootstrap_iterations,
            confidence=confidence,
            reason=overlap_reason,
        )
        for metric in PAIRED_METRICS
    }
    paired = dict(paired_metrics["log_loss"])
    paired["metrics"] = paired_metrics

    weeks = {fixture.kickoff.isocalendar()[:2] for fixture in cohort_fixtures}
    bootstrap = {
        "method": "weekly_block",
        "unit": "matchweek",
        "iterations": bootstrap_iterations,
        "seed": seed,
        "confidence": confidence,
        "blocks": len(weeks),
        "resampling": "with_replacement",
        "seed_policy": "deterministic offsets from the request seed",
    }

    return {
        "synthetic": bool(synthetic),
        "mode": "synthetic" if synthetic else "replay",
        "seed": seed,
        "confidence": confidence,
        "bootstrap": bootstrap,
        "cohort": _cohort_payload(cohort_fixtures, cohort_path, synthetic),
        "models": [baseline, poisson],
        "paired": paired,
        "abstention_policy": (
            "An abstention is recorded with its reason and lowers coverage. "
            "Metrics average scored fixtures only, and paired scores use only "
            "fixtures present for both models. Zero overlap is not estimable."
        ),
        "notes": [
            "Walk-forward: each fixture is scored from earlier kickoffs only.",
            "The bundled cohort is synthetic: invented teams and scorelines.",
            "A paired difference is challenger minus reference; negative is better for the challenger.",
            "Confidence intervals are percentile intervals from a seeded weekly block bootstrap.",
            "Every displayed score carries its n. No paired score is shown when overlap is zero.",
        ],
    }


def _fmt(value: Optional[float], digits: int = 4) -> str:
    if value is None:
        return "not estimable"
    return f"{float(value):.{digits}f}"


def _fmt_interval(interval: Optional[Sequence[float]], digits: int = 4) -> str:
    if not interval or len(interval) != 2:
        return "not estimable"
    return f"{_fmt(interval[0], digits)} to {_fmt(interval[1], digits)}"


def _metric_cell(
    model: Mapping[str, Any],
    metric: str,
    confidence: float,
) -> str:
    n = int(model["n"])
    value = model.get(metric)
    if n == 0 or value is None:
        return f"not estimable [n=0]"
    interval = model["confidence_intervals"].get(metric)
    label = f"{int(round(confidence * 100))}% CI"
    return (
        f"{_fmt(value)} [n={n}, {label} {_fmt_interval(interval)}]"
    )


def render_html(payload: Mapping[str, Any]) -> str:
    """Render the server-side HTML fragment, including every n and abstention."""

    cohort = payload["cohort"]
    confidence = float(payload["confidence"])
    seed = payload["seed"]
    bootstrap = payload["bootstrap"]
    mode = html.escape(str(payload["mode"]))

    head = (
        "<h1>Backtest</h1>"
        f'<p><span class="mode">mode: {mode}</span> '
        f'<span class="meta">seed {seed} | '
        f'{int(round(confidence * 100))}% weekly block bootstrap | '
        f'{bootstrap["iterations"]} resamples</span></p>'
        f'<p class="meta">{html.escape(str(cohort["label"]))}: '
        f'n={cohort["n"]} fixtures across {cohort["matchweeks"]} matchweeks | '
        f'{html.escape(str(cohort["path"]))}</p>'
        f'<p class="meta">{html.escape(str(cohort["note"]))}</p>'
        '<p class="meta">Walk-forward on earlier kickoffs only. '
        f'Bootstrap blocks are matchweeks: {bootstrap["blocks"]} blocks, '
        f'seed {seed}, resampling with replacement.</p>'
    )

    model_rows = "".join(
        "<tr>"
        f'<td><strong>{html.escape(str(model["name"]))}</strong> '
        f'<span class="meta">{html.escape(str(model["label"]))}</span></td>'
        f'<td class="num">{model["n"]}</td>'
        f'<td class="num">{model["coverage"]:.3f} '
        f'[n={model["n"]}/{model["cohort_n"]}]</td>'
        f'<td class="num">{_metric_cell(model, "log_loss", confidence)}</td>'
        f'<td class="num">{_metric_cell(model, "brier", confidence)}</td>'
        f'<td class="num">{_metric_cell(model, "rps", confidence)}</td>'
        f'<td class="num">{_metric_cell(model, "accuracy", confidence)}</td>'
        "</tr>"
        for model in payload["models"]
    )
    model_table = (
        '<h2>Models</h2>'
        '<table><thead><tr><th>Model</th><th class="num">n</th>'
        '<th class="num">Coverage</th><th class="num">Log loss</th>'
        '<th class="num">Brier</th><th class="num">RPS</th>'
        f'<th class="num">Accuracy</th></tr></thead><tbody>{model_rows}</tbody></table>'
        f'<p class="meta">Cohort n={cohort["n"]}. Every score shows its own n. '
        'Bootstrap intervals cover the matched model predictions.</p>'
    )

    coverage_rows = []
    for model in payload["models"]:
        reasons: Dict[str, int] = {}
        for item in model["abstentions"]:
            reason = str(item["reason"])
            reasons[reason] = reasons.get(reason, 0) + 1
        reason_text = ", ".join(
            f"{html.escape(reason)} ({count})" for reason, count in sorted(reasons.items())
        ) or "none"
        abstained = int(model["abstained"])
        details = ""
        if model["abstentions"]:
            items = "".join(
                f"<li><code>{html.escape(str(item['fixture_id']))}</code>: "
                f"{html.escape(str(item['reason']))}</li>"
                for item in model["abstentions"]
            )
            details = (
                f"<details><summary>{abstained} abstained</summary>"
                f"<ul>{items}</ul></details>"
            )
        else:
            details = f"{abstained} abstained"
        coverage_rows.append(
            "<tr>"
            f'<td>{html.escape(str(model["name"]))}</td>'
            f'<td class="num">{model["n"]} predicted</td>'
            f'<td class="num">{model["cohort_n"]} cohort</td>'
            f'<td class="num">{model["coverage"]:.3f}</td>'
            f'<td>{details} [n={model["cohort_n"]}]</td>'
            f'<td class="meta">{reason_text}</td>'
            "</tr>"
        )
    coverage_table = (
        '<h2>Coverage</h2>'
        '<p class="meta">Coverage is scored predictions divided by cohort fixtures. '
        'Abstentions are listed with their reason and never dropped silently.</p>'
        '<table><thead><tr><th>Model</th><th class="num">Predicted</th>'
        '<th class="num">Cohort</th><th class="num">Coverage</th>'
        '<th>Abstention</th><th>Reasons</th></tr></thead>'
        f'<tbody>{"".join(coverage_rows)}</tbody></table>'
    )

    paired = payload["paired"]
    paired_title = (
        f'<h2>Paired difference: {html.escape(str(paired["challenger"]))} minus '
        f'{html.escape(str(paired["reference"]))} (n={paired["n"]})</h2>'
    )
    if paired["status"] == "not_estimable":
        paired_body = (
            f'<p><strong>not estimable</strong> [n={paired["n"]}]: '
            f'{html.escape(str(paired["reason"]))}. '
            "A paired score is refused when overlap is zero.</p>"
        )
    else:
        paired_rows = "".join(
            "<tr>"
            f'<td>{html.escape(str(METRIC_LABELS.get(metric, metric)))}</td>'
            f'<td class="num">{_fmt(detail["difference"])} '
            f'[n={detail["n"]}]</td>'
            f'<td class="num">{_fmt_interval(detail["interval"])} '
            f'[n={detail["n"]}, {int(round(confidence * 100))}% CI]</td>'
            f'<td class="num">{detail["bootstrap"]["blocks"]}</td>'
            "</tr>"
            for metric, detail in paired["metrics"].items()
        )
        detail = paired["metrics"]["log_loss"]
        paired_body = (
            f'<p>Primary metric: {html.escape(str(paired["metric"]))} '
            f'= <strong>{_fmt(paired["difference"])}</strong> '
            f'[n={paired["n"]}; {int(round(confidence * 100))}% weekly block '
            f'bootstrap CI {_fmt_interval(paired["interval"])}; '
            f'blocks={detail["bootstrap"]["blocks"]}; '
            f'resamples={detail["bootstrap"]["iterations"]}; seed={paired["bootstrap"]["seed"]}]</p>'
            '<p class="meta">Difference is challenger minus reference; negative is '
            'better for the challenger. Paired on the overlap of predictions only.</p>'
            '<table><thead><tr><th>Metric</th><th class="num">Difference</th>'
            f'<th class="num">{int(round(confidence * 100))}% CI</th>'
            '<th class="num">Weekly blocks</th></tr></thead>'
            f'<tbody>{paired_rows}</tbody></table>'
        )
    paired_section = paired_title + paired_body

    calibration_sections = []
    for model in payload["models"]:
        calibration = model["calibration"]
        rows = []
        empty_count = 0
        for outcome in OUTCOMES:
            for item in calibration["reliability"][outcome]:
                if item["count"] == 0:
                    empty_count += 1
                    continue
                rows.append(
                    "<tr>"
                    f'<td>{outcome}</td>'
                    f'<td class="num">{item["low"]:.1f} to {item["high"]:.1f}</td>'
                    f'<td class="num">{item["count"]}</td>'
                    f'<td class="num">{_fmt(item["mean_prob"])} [n={item["count"]}]</td>'
                    f'<td class="num">{_fmt(item["empirical_rate"])} [n={item["count"]}]</td>'
                    f'<td class="num">{_fmt(item["calibration_gap"])} [n={item["count"]}]</td>'
                    "</tr>"
                )
        if rows:
            table = (
                '<table><thead><tr><th>Outcome</th><th class="num">Bin</th>'
                '<th class="num">Count</th><th class="num">Mean forecast</th>'
                '<th class="num">Empirical rate</th><th class="num">Gap</th>'
                f'</tr></thead><tbody>{"".join(rows)}</tbody></table>'
            )
        else:
            table = '<p class="meta">no calibration observations [n=0]</p>'
        calibration_sections.append(
            f'<h3>{html.escape(str(model["name"]))} (n={model["n"]})</h3>'
            f'<p class="meta">Expected calibration error '
            f'{_fmt(calibration["ece"])} [n={model["n"]}]. '
            f'Empty bins omitted: {empty_count} of 30 reliability cells had no forecasts.</p>'
            f"{table}"
        )
    calibration_section = (
        '<h2>Calibration</h2>'
        '<p class="meta">Reliability bins compare mean forecast probability with '
        'the empirical outcome rate per outcome. Empty bins stay None and are '
        'shown as omitted, never zero.</p>'
        + "".join(calibration_sections)
    )

    notes = "".join(
        f"<li>{html.escape(str(note))}</li>" for note in payload.get("notes", [])
    )
    footer = (
        f'<p class="meta"><a href="/api/backtest?seed={seed}">/api/backtest</a> | '
        '<a href="/">home</a> | <a href="/performance">performance</a></p>'
        f"<h2>Notes</h2><ul>{notes}</ul>"
    )
    return head + model_table + coverage_table + paired_section + calibration_section + footer


def main() -> int:
    """Print the deterministic JSON payload from the command line."""

    import json

    print(json.dumps(run_backtest(), sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
