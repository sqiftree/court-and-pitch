"""Tests for the independent Poisson lab model."""

from __future__ import annotations

import math
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.labmodel import predict  # noqa: E402


RESULTS = [
    ("2025-01-01", "Host", "Visitor", 2, 1),
    ("2025-01-02", "Host", "Other", 1, 0),
    ("2025-01-03", "Host", "Third", 3, 1),
    ("2025-01-04", "Host", "Visitor", 1, 1),
    ("2025-01-05", "Host", "Other", 2, 0),
    ("2025-01-06", "Visitor", "Host", 0, 2),
    ("2025-01-07", "Other", "Visitor", 1, 2),
    ("2025-01-08", "Third", "Visitor", 0, 1),
    ("2025-01-09", "Other", "Visitor", 2, 1),
    ("2025-01-10", "Third", "Visitor", 1, 0),
]


def _pmf(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


class InsufficientDataTest(unittest.TestCase):
    def test_raises_when_home_team_has_fewer_than_five_home_fixtures(self):
        results = [row for row in RESULTS if not (row[1] == "Host" and row[0] == "2025-01-05")]
        with self.assertRaises(ValueError):
            predict(results, "Host", "Visitor")

    def test_raises_when_visitor_has_fewer_than_five_away_fixtures(self):
        results = [row for row in RESULTS if not (row[2] == "Visitor" and row[0] == "2025-01-10")]
        results = [row for row in results if not (row[2] == "Visitor" and row[0] == "2025-01-07")]
        with self.assertRaises(ValueError):
            predict(results, "Host", "Visitor")

    def test_raises_for_unknown_team(self):
        with self.assertRaises(ValueError):
            predict(RESULTS, "Nobody", "Visitor")

    def test_raises_for_empty_results(self):
        with self.assertRaises(ValueError):
            predict([], "Host", "Visitor")


class PredictTest(unittest.TestCase):
    def setUp(self):
        self.out = predict(RESULTS, "Host", "Visitor")

    def test_returns_expected_keys(self):
        self.assertEqual(
            set(self.out),
            {"home_goals", "away_goals", "probabilities", "scores", "grid"},
        )

    def test_expected_goals_follow_smoothed_rates(self):
        # League baselines over 10 fixtures: home 13/10, away 9/10.
        # Host home: attack 9 goals in 5, concession 3 goals in 5.
        # Visitor away: attack 6 goals in 6, concession 7 goals in 6.
        # Smoothing prior is 8 matches at the league baseline.
        lh = 1.3 * ((9 + 8 * 1.3) / ((5 + 8) * 1.3)) * ((7 + 8 * 1.3) / ((6 + 8) * 1.3))
        la = 0.9 * ((6 + 8 * 0.9) / ((6 + 8) * 0.9)) * ((3 + 8 * 0.9) / ((5 + 8) * 0.9))
        self.assertAlmostEqual(self.out["home_goals"], lh, places=12)
        self.assertAlmostEqual(self.out["away_goals"], la, places=12)
        self.assertIsInstance(self.out["home_goals"], float)
        self.assertIsInstance(self.out["away_goals"], float)

    def test_grid_is_six_by_six_exact_score_probabilities(self):
        lh = self.out["home_goals"]
        la = self.out["away_goals"]
        grid = self.out["grid"]
        self.assertEqual(len(grid), 6)
        for i in range(6):
            self.assertEqual(len(grid[i]), 6)
            for j in range(6):
                self.assertAlmostEqual(grid[i][j], _pmf(lh, i) * _pmf(la, j), places=12)

    def test_probabilities_sum_to_one_and_match_outcomes(self):
        probs = self.out["probabilities"]
        self.assertIsInstance(probs, tuple)
        self.assertEqual(len(probs), 3)
        for p in probs:
            self.assertGreaterEqual(p, 0.0)
            self.assertLessEqual(p, 1.0)
        self.assertAlmostEqual(sum(probs), 1.0, places=12)

        lh = self.out["home_goals"]
        la = self.out["away_goals"]
        home = draw = away = 0.0
        for i in range(40):
            for j in range(40):
                p = _pmf(lh, i) * _pmf(la, j)
                if i > j:
                    home += p
                elif i == j:
                    draw += p
                else:
                    away += p
        self.assertAlmostEqual(probs[0], home, places=9)
        self.assertAlmostEqual(probs[1], draw, places=9)
        self.assertAlmostEqual(probs[2], away, places=9)

    def test_scores_are_top_five_strict_scores(self):
        scores = self.out["scores"]
        grid = self.out["grid"]
        self.assertEqual(len(scores), 5)
        for home, away, prob in scores:
            self.assertIsInstance(home, int)
            self.assertIsInstance(away, int)
            self.assertIsInstance(prob, float)
            self.assertTrue(0 <= home <= 5)
            self.assertTrue(0 <= away <= 5)
            self.assertAlmostEqual(prob, grid[home][away], places=12)
        values = [prob for _, _, prob in scores]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertAlmostEqual(values[0], max(max(row) for row in grid), places=12)

    def test_probabilities_are_overall_favourite_when_mean_is_larger(self):
        probs = self.out["probabilities"]
        self.assertGreater(probs[0], probs[2])

    def test_is_deterministic_and_does_not_mutate_results(self):
        before = list(RESULTS)
        first = predict(RESULTS, "Host", "Visitor")
        second = predict(RESULTS, "Host", "Visitor")
        self.assertEqual(first, second)
        self.assertEqual(RESULTS, before)

    def test_order_of_results_does_not_change_the_output(self):
        self.assertEqual(predict(list(reversed(RESULTS)), "Host", "Visitor"), self.out)


if __name__ == "__main__":
    unittest.main()
