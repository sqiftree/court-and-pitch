"""Tests for the PRD-v1 backtest engine, API and HTML view.

The screen must score the real bundled offline cohort through the existing
walk-forward baseline and Poisson goals engine. It reports paired differences
only on the overlap of predictions, with a seeded weekly block bootstrap
interval, and abstains explicitly when there is no overlap.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from courtpitch import backtest
from courtpitch.data import load_fixtures
from courtpitch.evaluate import evaluate
from courtpitch.webapp import App, Ledger

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "data" / "synthetic_fixtures.csv"
DOC = ROOT / "docs" / "WALKTHROUGH.md"


class BacktestEngineTest(unittest.TestCase):
    def test_bundled_cohort_is_synthetic_and_scores_the_real_engine(self) -> None:
        payload = backtest.run_backtest(seed=7)
        self.assertTrue(payload["synthetic"])
        self.assertEqual(payload["mode"], "synthetic")
        self.assertTrue(payload["cohort"]["synthetic"])
        self.assertEqual(payload["cohort"]["n"], 30)
        self.assertEqual(payload["cohort"]["matchweeks"], 10)
        self.assertIn("synthetic", payload["cohort"]["note"].lower())

        names = [model["name"] for model in payload["models"]]
        self.assertEqual(names, ["baseline", "poisson_goals"])
        baseline = payload["models"][0]
        self.assertEqual(baseline["n"], 30)
        self.assertEqual(baseline["cohort_n"], 30)
        self.assertAlmostEqual(baseline["coverage"], 1.0, places=12)

        expected = evaluate(load_fixtures(DATASET))
        self.assertAlmostEqual(baseline["log_loss"], expected.log_loss, places=12)
        self.assertAlmostEqual(baseline["brier"], expected.brier, places=12)
        self.assertAlmostEqual(baseline["rps"], expected.rps, places=12)
        self.assertAlmostEqual(baseline["accuracy"], expected.accuracy, places=12)

        poisson = payload["models"][1]
        self.assertEqual(poisson["n"], 30)
        self.assertAlmostEqual(poisson["coverage"], 1.0, places=12)
        for metric in ("log_loss", "brier", "rps", "accuracy"):
            self.assertIsNotNone(poisson[metric])
            self.assertGreaterEqual(poisson[metric], 0.0)

    def test_weekly_block_bootstrap_reports_intervals_and_blocks(self) -> None:
        payload = backtest.run_backtest(seed=11, bootstrap_iterations=300)
        bootstrap = payload["bootstrap"]
        self.assertEqual(bootstrap["method"], "weekly_block")
        self.assertEqual(bootstrap["unit"], "matchweek")
        self.assertEqual(bootstrap["blocks"], 10)
        self.assertEqual(bootstrap["iterations"], 300)
        self.assertEqual(bootstrap["seed"], 11)
        for model in payload["models"]:
            intervals = model["confidence_intervals"]
            for metric in ("log_loss", "brier", "rps", "accuracy"):
                interval = intervals[metric]
                self.assertEqual(len(interval), 2)
                self.assertLessEqual(interval[0], interval[1])
                self.assertEqual(
                    model["metrics"][metric]["interval"],
                    interval,
                )
                self.assertEqual(model["metrics"][metric]["n"], model["n"])

        paired = payload["paired"]
        self.assertEqual(paired["challenger"], "poisson_goals")
        self.assertEqual(paired["reference"], "baseline")
        self.assertEqual(paired["metric"], "log_loss")
        self.assertEqual(paired["n"], 30)
        self.assertEqual(paired["overlap_n"], 30)
        self.assertEqual(paired["status"], "estimated")
        self.assertAlmostEqual(
            paired["difference"],
            payload["models"][1]["log_loss"] - payload["models"][0]["log_loss"],
            places=12,
        )
        self.assertAlmostEqual(paired["mean_difference"], paired["difference"], places=12)
        self.assertEqual(len(paired["interval"]), 2)
        self.assertLessEqual(paired["interval"][0], paired["interval"][1])
        self.assertEqual(paired["bootstrap"]["method"], "weekly_block")
        self.assertEqual(paired["bootstrap"]["seed"], 11)
        for metric in ("log_loss", "brier", "rps"):
            detail = paired["metrics"][metric]
            self.assertEqual(detail["status"], "estimated")
            self.assertEqual(detail["n"], 30)
            self.assertEqual(len(detail["interval"]), 2)

    def test_same_seed_is_byte_identical_and_point_estimates_do_not_depend_on_seed(self) -> None:
        first = json.dumps(backtest.run_backtest(seed=5), sort_keys=True, separators=(",", ":"))
        second = json.dumps(backtest.run_backtest(seed=5), sort_keys=True, separators=(",", ":"))
        other = backtest.run_backtest(seed=6)
        self.assertEqual(first, second)
        self.assertEqual(
            [model["log_loss"] for model in json.loads(first)["models"]],
            [model["log_loss"] for model in other["models"]],
        )

    def test_calibration_reliability_is_reported_with_honest_empty_bins(self) -> None:
        payload = backtest.run_backtest(seed=7)
        for model in payload["models"]:
            calibration = model["calibration"]
            self.assertEqual(calibration["n"], model["n"])
            self.assertIsNotNone(calibration["ece"])
            for outcome in ("H", "D", "A"):
                bins = calibration["reliability"][outcome]
                self.assertEqual(len(bins), 10)
                self.assertEqual(sum(row["count"] for row in bins), model["n"])
                for row in bins:
                    if row["count"] == 0:
                        self.assertIsNone(row["mean_prob"])
                        self.assertIsNone(row["empirical_rate"])
                        self.assertIsNone(row["calibration_gap"])
                    else:
                        self.assertIsNotNone(row["mean_prob"])
                        self.assertIsNotNone(row["empirical_rate"])

    def test_zero_overlap_is_explicitly_not_estimable_and_keeps_abstentions(self) -> None:
        payload = backtest.run_backtest(
            seed=7,
            max_goals=1,
            max_tail_mass=1e-4,
            bootstrap_iterations=100,
        )
        baseline, poisson = payload["models"]
        self.assertEqual(baseline["n"], 30)
        self.assertAlmostEqual(baseline["coverage"], 1.0, places=12)
        self.assertEqual(poisson["n"], 0)
        self.assertAlmostEqual(poisson["coverage"], 0.0, places=12)
        self.assertEqual(poisson["status"], "abstained")
        self.assertEqual(poisson["abstained"], 30)
        self.assertEqual(len(poisson["abstentions"]), 30)
        self.assertTrue(all(item["reason"] for item in poisson["abstentions"]))
        for metric in ("log_loss", "brier", "rps", "accuracy"):
            self.assertIsNone(poisson[metric])
            self.assertIsNone(poisson["confidence_intervals"][metric])

        paired = payload["paired"]
        self.assertEqual(paired["status"], "not_estimable")
        self.assertEqual(paired["label"], "not estimable")
        self.assertEqual(paired["n"], 0)
        self.assertEqual(paired["overlap_n"], 0)
        self.assertIsNone(paired["difference"])
        self.assertIsNone(paired["mean_difference"])
        self.assertIsNone(paired["interval"])
        self.assertIn("no overlapping predictions", paired["reason"])
        for metric in ("log_loss", "brier", "rps"):
            detail = paired["metrics"][metric]
            self.assertEqual(detail["status"], "not_estimable")
            self.assertEqual(detail["n"], 0)
            self.assertIsNone(detail["interval"])

    def test_render_html_prints_n_and_never_hides_abstention(self) -> None:
        estimated = backtest.render_html(backtest.run_backtest(seed=7, bootstrap_iterations=100))
        self.assertIn("Backtest", estimated)
        self.assertIn("mode: synthetic", estimated)
        self.assertIn("n=30", estimated)
        self.assertIn("95% CI", estimated)
        self.assertIn("weekly block", estimated)
        self.assertIn("Calibration", estimated)
        self.assertIn("Coverage", estimated)
        self.assertIn("baseline", estimated)
        self.assertIn("poisson_goals", estimated)

        abstained = backtest.render_html(
            backtest.run_backtest(
                seed=7, max_goals=1, max_tail_mass=1e-4, bootstrap_iterations=100
            )
        )
        self.assertIn("not estimable", abstained)
        self.assertIn("no overlapping predictions", abstained)
        self.assertIn("30 abstained", abstained)
        self.assertNotIn("\u2014", abstained)

    def test_seed_parser_validates_query(self) -> None:
        self.assertEqual(backtest.parse_seed(""), backtest.DEFAULT_SEED)
        self.assertEqual(backtest.parse_seed("seed=42"), 42)
        for query in ("seed=abc", "seed=-1", "seed="):
            with self.subTest(query=query):
                with self.assertRaises(backtest.BacktestError) as caught:
                    backtest.parse_seed(query)
                self.assertEqual(caught.exception.code, "bad_seed")
                self.assertIn("seed", caught.exception.detail)


class BacktestWebTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = App(ledger=Ledger(path=Path(self.tmp.name) / "absent.sqlite"))

    def get(self, path: str):
        status, headers, body = self.app.respond("GET", path)
        return status, headers, body

    def test_api_returns_comparable_metrics_and_is_deterministic(self) -> None:
        first_status, first_headers, first_body = self.get("/api/backtest?seed=7")
        second_status, _, second_body = self.get("/api/backtest?seed=7")
        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertIn("application/json", first_headers["Content-Type"])
        self.assertEqual(first_body, second_body)
        payload = json.loads(first_body)
        self.assertEqual(payload["seed"], 7)
        self.assertEqual(payload["cohort"]["n"], 30)
        self.assertEqual([m["name"] for m in payload["models"]], ["baseline", "poisson_goals"])
        self.assertEqual(payload["paired"]["status"], "estimated")
        self.assertEqual(payload["paired"]["n"], 30)
        self.assertNotIn("\u2014", first_body.decode("utf-8"))

    def test_bad_seed_uses_the_error_contract(self) -> None:
        status, headers, body = self.get("/api/backtest?seed=abc")
        self.assertEqual(status, 400)
        self.assertIn("application/json", headers["Content-Type"])
        error = json.loads(body)["error"]
        self.assertEqual(error["code"], "bad_seed")
        self.assertEqual(error["detail"]["seed"], "abc")

    def test_html_view_is_offline_and_shows_cohort_metrics_and_abstention(self) -> None:
        status, headers, body = self.get("/backtest?seed=7")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        page = body.decode("utf-8")
        self.assertIn("Backtest", page)
        self.assertIn("mode: synthetic", page)
        self.assertIn("n=30", page)
        self.assertIn("poisson_goals", page)
        self.assertIn("baseline", page)
        self.assertIn("weekly block", page)
        self.assertIn("Calibration", page)
        self.assertIn("Coverage", page)
        self.assertIn("Log loss", page)
        self.assertIn("Brier", page)
        self.assertIn("RPS", page)
        self.assertNotIn("\u2014", page)
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        self.assertNotIn("<script", page.lower())

    def test_health_lists_backtest_screen_and_api(self) -> None:
        status, _, body = self.get("/api/health")
        self.assertEqual(status, 200)
        screens = json.loads(body)["screens"]
        self.assertIn("/backtest", screens)
        self.assertIn("/api/backtest", screens)
        _, _, index = self.get("/")
        self.assertIn('href="/backtest"', index.decode("utf-8"))

    def test_documentation_names_the_contract(self) -> None:
        self.assertTrue(DOC.is_file(), "docs/WALKTHROUGH.md is missing")
        text = DOC.read_text(encoding="utf-8")
        self.assertNotIn("\u2014", text)
        for phrase in (
            "/api/backtest",
            "/backtest",
            "Brier",
            "RPS",
            "Log loss",
            "weekly block",
            "not estimable",
            "abstention",
            "seed",
            "Coverage",
        ):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
