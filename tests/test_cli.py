import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "run_baseline.py"
DATASET = ROOT / "data" / "synthetic_fixtures.csv"


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )


class CliTest(unittest.TestCase):
    def test_runs_on_the_synthetic_dataset(self):
        result = run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SYNTHETIC", result.stdout)
        self.assertIn("log loss", result.stdout.lower())
        self.assertIn("accuracy", result.stdout.lower())

    def test_json_output_matches_the_evaluation_api(self):
        result = run("--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["n"], 30)
        self.assertEqual(len(payload["fixtures"]), 30)
        for row in payload["fixtures"]:
            self.assertAlmostEqual(sum(row["probs"].values()), 1.0, places=12)
            self.assertIn(row["actual"], ("H", "D", "A"))

        from courtpitch.data import load_fixtures
        from courtpitch.evaluate import evaluate

        expected = evaluate(load_fixtures(str(DATASET)))
        self.assertAlmostEqual(payload["log_loss"], expected.log_loss, places=10)
        self.assertAlmostEqual(payload["brier"], expected.brier, places=10)
        self.assertAlmostEqual(payload["accuracy"], expected.accuracy, places=10)

    def test_options_change_the_scores(self):
        default = json.loads(run("--json").stdout)
        windowed = json.loads(run("--json", "--window", "6", "--alpha", "0.5").stdout)

        self.assertEqual(windowed["window"], 6)
        self.assertNotEqual(default["log_loss"], windowed["log_loss"])

    def test_invalid_data_exits_with_a_clear_error(self):
        fd, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                "fixture_id,kickoff,home,away,home_goals,away_goals\n"
                "SYN-1,2025-08-02T19:00:00+07:00,Alpha,Beta,-3,0\n"
            )
        try:
            result = run("--data", path)
        finally:
            os.unlink(path)

        self.assertEqual(result.returncode, 2)
        self.assertIn("home_goals", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_dataset_exits_with_a_clear_error(self):
        result = run("--data", str(ROOT / "does-not-exist.csv"))

        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)


if __name__ == "__main__":
    unittest.main()
