"""Reproducible walk-forward evaluation for the v1.2 Match Lab challenger.

Runs the original Match Lab baseline, the experimental v1.2 challenger and the
Elo comparator on identical eligible fixtures. The cohort can come from local
CSV or JSON files or from Team Scout feeds. No em dash in any output line.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from datetime import date
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch import scout  # noqa: E402
from courtpitch.labv2 import (  # noqa: E402
    HALF_LIFE_DAYS,
    MIN_CALIBRATION_SAMPLES,
    evaluate_walk_forward,
)

DEFAULT_DATA = ROOT / "data" / "synthetic_matchlab_v12.csv"
MODEL_KEYS = ("baseline", "challenger", "challenger_raw", "elo")
METRIC_KEYS = ("log_loss", "brier", "rps", "accuracy")


def _record_day(record: Dict[str, object]) -> str:
    for key in ("day", "date", "kickoff", "match_date"):
        value = record.get(key)
        if value:
            return str(value)[:10]
    raise ValueError("record is missing a day, date or kickoff")


def _record_scores(record: Dict[str, object]) -> Optional[tuple[int, int]]:
    home_goals = record.get("home_goals", record.get("home_score"))
    away_goals = record.get("away_goals", record.get("away_score"))
    if home_goals in (None, "") and "score" in record:
        score = record["score"]
        if isinstance(score, dict):
            score = score.get("ft")
        if score is not None and len(score) == 2:
            home_goals, away_goals = score
    if home_goals in (None, "") or away_goals in (None, ""):
        return None
    try:
        return int(home_goals), int(away_goals)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid score: {home_goals!r}, {away_goals!r}") from error


def _rows_from_records(records: Sequence[object]) -> List[tuple[str, str, str, int, int]]:
    rows: List[tuple[str, str, str, int, int]] = []
    for record in records:
        if isinstance(record, (list, tuple)):
            if len(record) != 5:
                raise ValueError("Each result must have five fields")
            day, home, away, home_goals, away_goals = record
            rows.append((str(day)[:10], str(home), str(away), int(home_goals), int(away_goals)))
            continue
        if not isinstance(record, dict):
            raise ValueError("each record must be a mapping or a five item row")
        day = _record_day(record)
        home = record.get("home", record.get("team1", record.get("home_team")))
        away = record.get("away", record.get("team2", record.get("away_team")))
        if not home or not away:
            raise ValueError("record is missing home or away team")
        scores = _record_scores(record)
        if scores is None:
            continue
        rows.append((day, str(home), str(away), scores[0], scores[1]))
    return rows


def load_local_rows(path: Path | str) -> List[tuple[str, str, str, int, int]]:
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, dict):
            records = None
            for key in ("fixtures", "matches", "results", "rows"):
                if isinstance(data.get(key), list):
                    records = data[key]
                    break
            if records is None:
                raise ValueError("JSON object must contain fixtures, matches, results or rows")
        elif isinstance(data, list):
            records = data
        else:
            raise ValueError("JSON input must be a list or an object with fixtures")
        return _rows_from_records(records)
    records = list(csv.DictReader(io.StringIO(text)))
    return _rows_from_records(records)


def load_scout_cohorts(
    leagues: Sequence[str],
    seasons: Sequence[str],
    today: Optional[date] = None,
) -> List[Dict[str, object]]:
    if today is None:
        today = date.today()
    cohorts: List[Dict[str, object]] = []
    for league in leagues:
        if league not in scout.LEAGUES:
            raise ValueError(f"unknown league: {league}")
        for season in seasons:
            if season not in scout.SEASONS:
                raise ValueError(f"unknown season: {season}")
            source = scout.load(league, season)
            scores, _upcoming, missing = scout.split(source, today)
            rows = [tuple(row) for row in scores]
            cohorts.append(
                {
                    "label": f"{league}-{season}",
                    "rows": rows,
                    "meta": {
                        "league": league,
                        "season": season,
                        "missing": missing,
                    },
                }
            )
    return cohorts


def summarize_cohorts(
    cohorts: Sequence[Dict[str, object]],
    *,
    half_life_days: float = HALF_LIFE_DAYS,
    smoothing_matches: float = 8.0,
    min_calibration_samples: int = MIN_CALIBRATION_SAMPLES,
) -> Dict[str, object]:
    if not cohorts:
        raise ValueError("at least one cohort is required")
    reports: List[Dict[str, object]] = []
    for cohort in cohorts:
        report = evaluate_walk_forward(
            cohort["rows"],
            half_life_days=half_life_days,
            smoothing_matches=smoothing_matches,
            min_calibration_samples=min_calibration_samples,
        )
        entry: Dict[str, object] = {"label": str(cohort["label"])}
        meta = cohort.get("meta", {})
        if isinstance(meta, dict):
            entry.update(meta)
        entry["n"] = report["n"]
        entry["skipped"] = report["skipped"]
        entry["models"] = report["models"]
        entry["calibration"] = report["calibration"]
        reports.append(entry)

    pooled_n = sum(int(report["n"]) for report in reports)
    pooled_models: Dict[str, Dict[str, object]] = {}
    for key in MODEL_KEYS:
        metrics: Dict[str, object] = {"n": pooled_n}
        for metric in METRIC_KEYS:
            weighted = sum(
                float(report["models"][key][metric]) * int(report["n"])
                for report in reports
            )
            metrics[metric] = weighted / pooled_n
        pooled_models[key] = metrics
    pooled_calibration = {
        "applied": sum(int(report["calibration"]["applied"]) for report in reports),
        "abstained": sum(int(report["calibration"]["abstained"]) for report in reports),
        "min_samples": min_calibration_samples,
    }
    return {
        "cohorts": reports,
        "pooled": {
            "n": pooled_n,
            "models": pooled_models,
            "calibration": pooled_calibration,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Walk-forward evaluation of the v1.2 Match Lab challenger."
    )
    parser.add_argument(
        "--data",
        nargs="+",
        metavar="PATH",
        help="one or more local CSV or JSON result files, one cohort per file",
    )
    parser.add_argument(
        "--scout",
        action="store_true",
        help="load completed seasons from Team Scout instead of local files",
    )
    parser.add_argument("--leagues", default="en", help="comma separated Team Scout leagues")
    parser.add_argument("--seasons", default="2026", help="comma separated Team Scout seasons")
    parser.add_argument("--half-life", type=float, default=HALF_LIFE_DAYS)
    parser.add_argument(
        "--min-calibration",
        type=int,
        default=MIN_CALIBRATION_SAMPLES,
        help="minimum earlier out-of-sample matches before calibration is applied",
    )
    parser.add_argument("--json", action="store_true", help="print the JSON payload")
    return parser


def _split_list(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def format_text(payload: Dict[str, object]) -> str:
    config = payload["config"]
    lines = [
        "Match Lab v1.2 experimental walk-forward evaluation",
        f"source: {payload['source']}",
        f"half-life days: {config['half_life_days']}",
        f"min calibration samples: {config['min_calibration_samples']}",
    ]
    if payload["source"] == "scout":
        lines.append("leagues: " + ", ".join(payload["leagues"]))
        lines.append("seasons: " + ", ".join(payload["seasons"]))
    else:
        lines.append("files: " + ", ".join(payload["files"]))
    for cohort in payload["cohorts"]:
        lines.append("")
        lines.append(
            f"cohort {cohort['label']} (n={cohort['n']}, skipped={cohort['skipped']})"
        )
        for model in MODEL_KEYS:
            metrics = cohort["models"][model]
            lines.append(
                f"  {model:<15} n={metrics['n']} log_loss={metrics['log_loss']:.6f} "
                f"brier={metrics['brier']:.6f} rps={metrics['rps']:.6f} "
                f"accuracy={metrics['accuracy']:.4f}"
            )
        calibration = cohort["calibration"]
        lines.append(
            f"  calibration     applied={calibration['applied']} "
            f"abstained={calibration['abstained']} "
            f"min_samples={calibration['min_samples']}"
        )
    pooled = payload["pooled"]
    lines.append("")
    lines.append(f"pooled identical cohort (n={pooled['n']})")
    for model in MODEL_KEYS:
        metrics = pooled["models"][model]
        lines.append(
            f"  {model:<15} n={metrics['n']} log_loss={metrics['log_loss']:.6f} "
            f"brier={metrics['brier']:.6f} rps={metrics['rps']:.6f} "
            f"accuracy={metrics['accuracy']:.4f}"
        )
    calibration = pooled["calibration"]
    lines.append(
        f"  calibration     applied={calibration['applied']} "
        f"abstained={calibration['abstained']} "
        f"min_samples={calibration['min_samples']}"
    )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.scout and args.data:
        parser.error("choose either --data or --scout, not both")
    try:
        if args.scout:
            leagues = _split_list(args.leagues)
            seasons = _split_list(args.seasons)
            if not leagues or not seasons:
                raise ValueError("league and season lists must not be empty")
            cohorts = load_scout_cohorts(leagues, seasons)
            source = "scout"
            extra: Dict[str, object] = {"leagues": leagues, "seasons": seasons}
        else:
            paths = [Path(item) for item in (args.data or [str(DEFAULT_DATA)])]
            cohorts = []
            for path in paths:
                cohorts.append(
                    {
                        "label": path.stem,
                        "rows": load_local_rows(path),
                        "meta": {
                            "path": str(path),
                            "synthetic": "synthetic" in path.name.lower(),
                        },
                    }
                )
            source = "local"
            extra = {
                "files": [str(path) for path in paths],
                "synthetic": any("synthetic" in path.name.lower() for path in paths),
            }
        summary = summarize_cohorts(
            cohorts,
            half_life_days=args.half_life,
            min_calibration_samples=args.min_calibration,
        )
        payload: Dict[str, object] = {
            "experiment": "matchlab-v1.2-challenger",
            "source": source,
            "config": {
                "half_life_days": args.half_life,
                "min_calibration_samples": args.min_calibration,
            },
            "cohorts": summary["cohorts"],
            "pooled": summary["pooled"],
        }
        payload.update(extra)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(format_text(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
