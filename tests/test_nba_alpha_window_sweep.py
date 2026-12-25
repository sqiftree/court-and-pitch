"""Tests for the alpha/window sweep of the NBA winner baseline.

The sweep is a reporting tool, not a tuner. These tests pin the parts that
would silently lie: the grid size, determinism, the reference floor being the
same games, and the honest labeling of a synthetic cohort.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "nba_alpha_window_sweep.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import nba_alpha_window_sweep as sweep  # noqa: E402
from courtpitch.nba.winner import load_games  # noqa: E402


class GridTest(unittest.TestCase):
    def test_grid_covers_every_alpha_and_window_pair(self):
        table = sweep.rows(sweep.DEFAULT_DATA)

        self.assertEqual(len(table), len(sweep.ALPHAS) * len(sweep.WINDOWS))
        seen = {(row["alpha"], row["window"]) for row in table}
        expected = {
            (alpha, window) for alpha in sweep.ALPHAS for window in sweep.WINDOWS
        }
        self.assertEqual(seen, expected)

    def test_every_cell_scores_the_same_number_of_games(self):
        n_games = len(load_games(sweep.DEFAULT_DATA))

        table = sweep.rows(sweep.DEFAULT_DATA)

        # One prediction exactly per game: no cell may drop or duplicate games.
        for row in table:
            self.assertEqual(
                set(row),
                {
                    "alpha",
                    "window",
                    "n",
                    "log_loss",
                    "brier",
                    "accuracy",
                    "beats_reference",
                },
            )
            self.assertEqual(row["n"], n_games)
        self.assertEqual(n_games, 32)

    def test_sweep_is_deterministic(self):
        first = sweep.rows(sweep.DEFAULT_DATA)
        second = sweep.rows(sweep.DEFAULT_DATA)

        self.assertEqual(first, second)

    def test_metrics_stay_in_valid_range(self):
        for row in sweep.rows(sweep.DEFAULT_DATA):
            # Log loss is unbounded above in principle but 1e15 is the clip floor.
            self.assertGreaterEqual(row["log_loss"], 0.0)
            self.assertLessEqual(row["log_loss"], math.log(1e15))
            # Two-outcome Brier: sum of squared errors over both sides, max 2.
            self.assertGreaterEqual(row["brier"], 0.0)
            self.assertLessEqual(row["brier"], 2.0)
            self.assertGreaterEqual(row["accuracy"], 0.0)
            self.assertLessEqual(row["accuracy"], 1.0)

    def test_default_cell_matches_the_cli_report(self):
        import run_nba_winner

        default_row = [
            row
            for row in sweep.rows(sweep.DEFAULT_DATA)
            if row["alpha"] == 1.0 and row["window"] is None
        ][0]
        report = run_nba_winner.payload(
            run_nba_winner.build_parser().parse_args([])
        )

        self.assertAlmostEqual(default_row["log_loss"], report["log_loss"], places=12)
        self.assertAlmostEqual(default_row["brier"], report["brier"], places=12)
        self.assertAlmostEqual(default_row["accuracy"], report["accuracy"], places=12)


class ReferenceFloorTest(unittest.TestCase):
    def test_floor_is_the_constant_half_log_loss(self):
        output = StringIO()
        with redirect_stdout(output):
            code = sweep.main([])

        self.assertEqual(code, 0)
        self.assertIn("reference log loss floor: 0.6931", output.getvalue())

    def test_beats_reference_flag_agrees_with_the_printed_floor(self):
        table = sweep.rows(sweep.DEFAULT_DATA)
        floor = math.log(2)

        for row in table:
            self.assertEqual(row["beats_reference"], row["log_loss"] < floor)

    def test_synthetic_cohort_does_not_beat_the_floor(self):
        # Honest reporting guard: if a future change makes invented games look
        # skilful, this test fires instead of letting the sweep imply signal.
        self.assertFalse(any(row["beats_reference"] for row in sweep.rows(sweep.DEFAULT_DATA)))


class CliTest(unittest.TestCase):
    def test_json_mode_prints_one_array_with_the_same_rows(self):
        output = StringIO()
        with redirect_stdout(output):
            code = sweep.main(["--json"])

        self.assertEqual(code, 0)
        parsed = json.loads(output.getvalue())
        self.assertIsInstance(parsed, list)
        self.assertEqual(parsed, sweep.rows(sweep.DEFAULT_DATA))

    def test_text_output_has_no_em_dash(self):
        output = StringIO()
        with redirect_stdout(output):
            sweep.main([])

        self.assertNotIn("\u2014", output.getvalue())

    def test_text_output_labels_the_cohort_synthetic(self):
        output = StringIO()
        with redirect_stdout(output):
            sweep.main([])

        text = output.getvalue()
        self.assertIn("SYNTHETIC", text)
        self.assertIn("do not tune on this cohort", text)

    def test_missing_file_exits_non_zero_with_error_line(self):
        missing = Path(tempfile.gettempdir()) / "nba-sweep-does-not-exist.csv"
        output = StringIO()
        with redirect_stdout(output):
            code = sweep.main(["--data", str(missing)])

        self.assertEqual(code, 1)
        self.assertTrue(output.getvalue().startswith("error: "))

    def test_script_runs_as_a_subprocess_from_the_repo_root(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn("\u2014", completed.stdout)
        self.assertEqual(completed.stdout.count("alpha "), len(sweep.ALPHAS) * len(sweep.WINDOWS))


if __name__ == "__main__":
    unittest.main()
