"""M2 goals and player ablation CLI. Synthetic cohort only.

Prints a deterministic text summary, or machine readable JSON with --json.
No em dash in any output line; keep it that way for terminal tooling.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.goals import (  # noqa: E402
    OUTCOMES,
    VARIANTS,
    evaluate_walk_forward_ablation,
    load_m2_dataset,
    run_negative_controls,
)

DATASET_PATH = ROOT / "data" / "synthetic_m2_football.json"


def _variant_payload(summary) -> dict:
    return {
        "total_fixtures": summary.total_fixtures,
        "predicted_fixtures": summary.predicted_fixtures,
        "coverage": summary.coverage,
        "log_loss": summary.log_loss,
        "brier": summary.brier,
        "reliability": {
            o: [
                {
                    "bin": row["bin"],
                    "count": row["count"],
                    "mean_prob": row["mean_prob"],
                    "empirical_rate": row["empirical_rate"],
                }
                for row in rows
            ]
            for o, rows in summary.reliability.items()
        },
        "predictions": [
            {
                "fixture_id": rec.fixture_id,
                "probs": {o: rec.probs[o] for o in OUTCOMES},
                "actual": rec.actual,
                "log_loss": rec.log_loss,
                "brier": rec.brier,
            }
            for rec in summary.predictions
        ],
    }


def _comparison_payload(pair) -> dict:
    return {
        "challenger": pair.challenger,
        "reference": pair.reference,
        "overlap_count": pair.overlap_count,
        "total_cohort_count": pair.total_cohort_count,
        "mean_log_loss_diff": pair.mean_log_loss_diff,
        "bootstrap_ci_95_log_loss_diff": list(pair.bootstrap_ci_95_log_loss_diff),
    }


def build_payload() -> dict:
    dataset = load_m2_dataset(DATASET_PATH)
    report = evaluate_walk_forward_ablation(dataset, horizon_hours=24.0, seed=0)
    controls = run_negative_controls(dataset, horizon_hours=24.0)
    all_rejected = all(item["rejected"] for item in controls)
    return {
        "synthetic": True,
        "mode": "synthetic",
        "dataset": "data/synthetic_m2_football.json",
        "horizon_hours": 24.0,
        "variant_order": list(VARIANTS),
        "variants": {name: _variant_payload(report.variants[name]) for name in VARIANTS},
        "paired_comparisons": [_comparison_payload(p) for p in report.paired_comparisons],
        "negative_controls": [
            {
                "name": item["name"],
                "rejected": item["rejected"],
                "error_type": item["error_type"],
                "detail": item["detail"],
            }
            for item in controls
        ],
        "negative_controls_all_rejected": all_rejected,
    }


def print_text(payload: dict) -> None:
    print("M2 goals and player ablation walk forward (synthetic cohort)")
    print(f"dataset: {payload['dataset']} | horizon: {payload['horizon_hours']:g}h | mode: synthetic")
    print("variant coverage log_loss brier predicted/total")
    for name, v in payload["variants"].items():
        print(
            f"{name} {v['coverage']:.6f} {v['log_loss']:.6f} "
            f"{v['brier']:.6f} {v['predicted_fixtures']}/{v['total_fixtures']}"
        )
    print("paired comparisons (log loss diff, challenger minus reference)")
    for p in payload["paired_comparisons"]:
        lo, hi = p["bootstrap_ci_95_log_loss_diff"]
        print(
            f"{p['challenger']} vs {p['reference']}: mean {p['mean_log_loss_diff']:+.6f} "
            f"ci95 [{lo:+.6f}, {hi:+.6f}] overlap {p['overlap_count']}/{p['total_cohort_count']}"
        )
    print("negative controls")
    for item in payload["negative_controls"]:
        print(
            f"{item['name']}: rejected={item['rejected']} error_type={item['error_type']}"
        )
    print(f"negative_controls_all_rejected: {payload['negative_controls_all_rejected']}")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    payload = build_payload()
    if "--json" in args:
        print(json.dumps(payload, indent=2))
    else:
        print_text(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())