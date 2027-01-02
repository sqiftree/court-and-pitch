"""Tests for Match Lab panel integration of the v1.2 challenger."""

from __future__ import annotations

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch import labmodel, matchlab  # noqa: E402


ROWS = [
    (f"2025-09-{d:02d}", "Man Utd", "Brighton", 2, 1)
    for d in range(1, 11)
]
ROWS.append(("2025-08-01", "East", "West", 1, 0))


class MatchLabPanelTest(unittest.TestCase):
    def test_panel_retains_baseline_and_adds_challenger_factors(self):
        html = matchlab.panel(ROWS, "Man Utd", "Brighton", "en", "2025", True, True)
        baseline = labmodel.predict(ROWS, "Man Utd", "Brighton")
        self.assertIn('class="heat"', html)
        self.assertIn(
            f"Model goals \u00b7 {baseline['home_goals']:.2f} : {baseline['away_goals']:.2f}",
            html,
        )
        self.assertIn("Experimental independent Poisson model", html)
        self.assertIn("Experimental v1.2 challenger", html)
        for phrase in (
            "Elo comparator",
            "Opponent strength",
            "Recency weighting",
            "Dixon-Coles",
            "Probability calibration",
        ):
            self.assertIn(phrase, html)
        self.assertNotIn("\u2014", html)

    def test_panel_inactive_and_insufficient_baseline_unchanged(self):
        inactive = matchlab.panel(ROWS, "Man Utd", "Brighton", "en", "2025", True, False)
        self.assertIn("Predict match", inactive)
        self.assertNotIn("Experimental v1.2 challenger", inactive)
        short = matchlab.panel(
            [("2025-01-01", "A", "B", 1, 0)], "A", "B", "en", "2025", True, True
        )
        self.assertIn("Need five home games and five away games", short)

    def test_panel_challenger_abstention_keeps_baseline(self):
        rows = [
            (f"2025-09-{d:02d}", "Man Utd", "Brighton", 2, 1)
            for d in range(1, 11)
        ]
        html = matchlab.panel(rows, "Man Utd", "Brighton", "en", "2025", True, True)
        self.assertIn('class="heat"', html)
        self.assertIn("Probability calibration abstained", html)
        self.assertNotIn("\u2014", html)


if __name__ == "__main__":
    unittest.main()
