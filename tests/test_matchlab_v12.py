"""Tests for the v1.2 walk-forward evaluation CLI."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch import scout  # noqa: E402
from courtpitch.labv2 import evaluate_walk_forward  # noqa: E402
import run_matchlab_v12  # noqa: E402


def make_rows(rounds=32, teams=8):
    names = [f"Club {i:02d}" for i in range(1, teams + 1)]
    strength = {name: (teams - i) / teams for i, name in enumerate(names)}
    rotation = names[:]
    rows = []
    start = date(2025, 1, 1)
    for r in range(rounds):
        day = (start + timedelta(days=7 * r)).isoformat()
        for k in range(teams // 2):
            a = rotation[k]
            b = rotation[teams - 1 - k]
            if (r + k) % 2:
                a, b = b, a
            sa, sb = strength[a], strength[b]
            hg = max(0, int(round(1.1 + 1.3 * sa - 0.4 * sb + 0.6 * ((r * 3 + k * 5) % 4) / 3)))
            ag = max(0, int(round(0.8 + 1.3 * sb - 0.4 * sa + 0.5 * ((r * 5 + k * 2) % 3) / 2)))
            rows.append((day, a, b, hg, ag))
        rotation = [rotation[0], rotation[-1], *rotation[1:-1]]
    return rows


class WalkForwardTest(unittest.TestCase):
    def test_models_are_scored_on_identical_cohorts(self):
        report = evaluate_walk_forward(make_rows(32))
        self.assertGreater(report["n"], 0)
        self.assertGreater(report["skipped"], 0)
        self.assertEqual(len(report["predictions"]), report["n"])
        models = report["models"]
        self.assertEqual(
            set(models), {"baseline", "challenger", "challenger_raw", "elo"}
        )
        for metrics in models.values():
            self.assertEqual(metrics["n"], report["n"])
            self.assertTrue(0.0 <= metrics["accuracy"] <= 1.0)
            self.assertGreater(metrics["log_loss"], 0.0)
            self.assertGreater(metrics["brier"], 0.0)
            self.assertGreater(metrics["rps"], 0.0)
        for row in report["predictions"]:
            for key in ("baseline", "challenger", "challenger_raw", "elo"):
                probs = row[key]
                self.assertEqual(len(probs), 3)
                self.assertAlmostEqual(sum(probs), 1.0, places=12)
                self.assertTrue(all(0.0 <= p <= 1.0 for p in probs))
            self.assertIn(row["outcome"], ("H", "D", "A"))
            self.assertIn(row["calibration_applied"], (True, False))
        calibration = report["calibration"]
        self.assertEqual(calibration["applied"] + calibration["abstained"], report["n"])
        self.assertGreater(calibration["applied"], 0)
        self.assertGreater(calibration["abstained"], 0)
        self.assertFalse(report["predictions"][0]["calibration_applied"])

    def test_no_eligible_fixtures_raises(self):
        with self.assertRaises(ValueError):
            evaluate_walk_forward([])
        with self.assertRaises(ValueError):
            evaluate_walk_forward(make_rows(2))

    def test_summary_cohorts_marks_identical_cohort(self):
        rows = make_rows(16)
        cohorts = [{"label": "first", "rows": rows, "meta": {"league": "en"}}]
        result = run_matchlab_v12.summarize_cohorts(cohorts, half_life_days=180.0, min_calibration_samples=60)
        self.assertEqual(result["pooled"]["n"], result["cohorts"][0]["n"])
        self.assertEqual(result["cohorts"][0]["label"], "first")
        self.assertEqual(result["cohorts"][0]["league"], "en")
        for model in result["pooled"]["models"].values():
            self.assertEqual(model["n"], result["pooled"]["n"])


class LocalFileTest(unittest.TestCase):
    def test_loads_csv_and_skips_rows_without_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cohort.csv"
            path.write_text(
                "fixture_id,kickoff,home,away,home_goals,away_goals\n"
                "1,2025-01-01T19:00:00+07:00,A,B,2,1\n"
                "2,2025-01-02T19:00:00+07:00,C,D,,\n"
                "3,2025-01-03T19:00:00+07:00,B,C,0,0\n",
                encoding="utf-8",
            )
            rows = run_matchlab_v12.load_local_rows(path)
        self.assertEqual(
            rows,
            [
                ("2025-01-01", "A", "B", 2, 1),
                ("2025-01-03", "B", "C", 0, 0),
            ],
        )

    def test_loads_json_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cohort.json"
            payload = {
                "fixtures": [
                    {"date": "2025-01-01", "team1": "A", "team2": "B", "score": [2, 1]},
                    {"kickoff": "2025-01-02T12:00:00", "home": "B", "away": "C", "home_goals": 1, "away_goals": 1},
                ]
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
            rows = run_matchlab_v12.load_local_rows(path)
        self.assertEqual(
            rows,
            [
                ("2025-01-01", "A", "B", 2, 1),
                ("2025-01-02", "B", "C", 1, 1),
            ],
        )


class CliTest(unittest.TestCase):
    def test_local_cli_text_and_json_have_no_em_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cohort.csv"
            lines = ["fixture_id,kickoff,home,away,home_goals,away_goals"]
            for index, (day, home, away, hg, ag) in enumerate(make_rows(16)):
                lines.append(f"F{index},{day}T19:00:00+07:00,{home},{away},{hg},{ag}")
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_matchlab_v12.main(["--data", str(path), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["source"], "local")
            self.assertEqual(payload["cohorts"][0]["label"], "cohort")
            self.assertEqual(payload["pooled"]["n"], payload["cohorts"][0]["n"])
            self.assertGreater(payload["pooled"]["n"], 0)
            for model in payload["pooled"]["models"].values():
                self.assertEqual(model["n"], payload["pooled"]["n"])

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_matchlab_v12.main(["--data", str(path)])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertNotIn("\u2014", text)
            self.assertIn("pooled identical cohort", text)
            self.assertIn("baseline", text)
            self.assertIn("challenger", text)
            self.assertIn("elo", text)

    def test_scout_cli_uses_scout_without_network(self):
        rows = make_rows(16)
        source = [
            {"date": day, "team1": home, "team2": away, "score": [hg, ag]}
            for day, home, away, hg, ag in rows
        ]
        out = io.StringIO()
        with patch.object(scout, "load", return_value=source) as load_mock:
            with contextlib.redirect_stdout(out):
                code = run_matchlab_v12.main(
                    ["--scout", "--leagues", "en", "--seasons", "2025", "--json"]
                )
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["source"], "scout")
        self.assertEqual(payload["cohorts"][0]["label"], "en-2025")
        load_mock.assert_called_once_with("en", "2025")

    def test_multiple_local_files_pool_identical_cohorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, rounds in (("one", 16), ("two", 14)):
                path = Path(tmp) / f"{name}.csv"
                lines = ["fixture_id,kickoff,home,away,home_goals,away_goals"]
                for index, (day, home, away, hg, ag) in enumerate(make_rows(rounds)):
                    lines.append(f"F{index},{day}T19:00:00+07:00,{home},{away},{hg},{ag}")
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                paths.append(path)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_matchlab_v12.main(["--data", str(paths[0]), str(paths[1]), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(len(payload["cohorts"]), 2)
        self.assertEqual([c["label"] for c in payload["cohorts"]], ["one", "two"])
        total = sum(c["n"] for c in payload["cohorts"])
        self.assertEqual(payload["pooled"]["n"], total)
        for model in payload["pooled"]["models"].values():
            self.assertEqual(model["n"], total)

    def test_default_local_source_is_usable_synthetic_cohort(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run_matchlab_v12.main(["--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["source"], "local")
        self.assertTrue(payload["synthetic"])
        self.assertGreater(payload["pooled"]["n"], 0)
        self.assertGreater(payload["pooled"]["calibration"]["applied"], 0)

    def test_missing_file_and_conflicting_sources_fail_cleanly(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = run_matchlab_v12.main(["--data", "data/does_not_exist.csv"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())
        with self.assertRaises(SystemExit) as caught:
            with contextlib.redirect_stderr(io.StringIO()):
                run_matchlab_v12.main(["--data", "data/synthetic_fixtures.csv", "--scout"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
