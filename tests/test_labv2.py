"""Tests for the experimental v1.2 Match Lab challenger."""

from __future__ import annotations

import math
import unittest
from datetime import date, timedelta
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.labv2 import (  # noqa: E402
    MIN_CALIBRATION_SAMPLES,
    MIN_FIXTURES,
    apply_calibration,
    elo_probabilities,
    elo_ratings,
    expected_goals,
    fit_model,
    fit_temperature,
    predict,
    tau,
)


def make_rows(rounds=36, teams=8):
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


ROWS_MANY = make_rows(36)
ROWS_SHORT = make_rows(16)


class ChallengerPredictionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = predict(ROWS_MANY, "Club 01", "Club 02")

    def test_returns_baseline_shape_and_experimental_fields(self):
        for key in ("home_goals", "away_goals", "probabilities", "scores", "grid"):
            self.assertIn(key, self.out)
        for key in (
            "raw_probabilities",
            "rho",
            "elo_probabilities",
            "home_elo",
            "away_elo",
            "factors",
            "calibration",
        ):
            self.assertIn(key, self.out)
        self.assertEqual(len(self.out["grid"]), 6)
        self.assertTrue(all(len(row) == 6 for row in self.out["grid"]))
        self.assertEqual(len(self.out["scores"]), 5)
        self.assertGreater(self.out["home_goals"], 0.0)
        self.assertGreater(self.out["away_goals"], 0.0)

    def test_probabilities_and_raw_probabilities_are_valid(self):
        for key in ("probabilities", "raw_probabilities", "elo_probabilities"):
            probs = self.out[key]
            self.assertEqual(len(probs), 3)
            self.assertTrue(all(p >= 0.0 for p in probs))
            self.assertAlmostEqual(sum(probs), 1.0, places=12)

    def test_uses_calibration_when_enough_history(self):
        calibration = self.out["calibration"]
        self.assertTrue(calibration["applied"])
        self.assertGreaterEqual(calibration["samples"], MIN_CALIBRATION_SAMPLES)
        self.assertEqual(calibration["min_samples"], MIN_CALIBRATION_SAMPLES)
        expected = apply_calibration(self.out["raw_probabilities"], calibration["temperature"])
        for got, want in zip(self.out["probabilities"], expected):
            self.assertAlmostEqual(got, want, places=12)

    def test_calibration_abstains_when_history_is_too_short(self):
        out = predict(ROWS_SHORT, "Club 01", "Club 02")
        calibration = out["calibration"]
        self.assertFalse(calibration["applied"])
        self.assertLess(calibration["samples"], MIN_CALIBRATION_SAMPLES)
        self.assertIn("insufficient calibration history", calibration["reason"])
        self.assertEqual(out["probabilities"], out["raw_probabilities"])
        self.assertEqual(calibration["temperature"], 1.0)

    def test_factors_are_readable_and_have_no_em_dash(self):
        factors = self.out["factors"]
        self.assertIsInstance(factors, list)
        self.assertGreaterEqual(len(factors), 5)
        text = "\n".join(factors)
        self.assertNotIn("\u2014", text)
        for phrase in (
            "Elo comparator",
            "Opponent strength",
            "Recency weighting",
            "Dixon-Coles",
            "Probability calibration",
        ):
            self.assertIn(phrase, text)

    def test_insufficient_team_history_raises(self):
        with self.assertRaises(ValueError):
            predict([], "Club 01", "Club 02")
        with self.assertRaises(ValueError):
            predict(make_rows(3), "Club 01", "Club 02")
        with self.assertRaises(ValueError):
            predict(ROWS_MANY, "Nobody", "Club 02")

    def test_cutoff_only_uses_strictly_earlier_rows(self):
        cutoff = ROWS_MANY[28 * 4][0]
        first = predict(ROWS_MANY, "Club 01", "Club 02", cutoff_day=cutoff)
        changed = []
        for day, home, away, hg, ag in ROWS_MANY:
            if day >= cutoff:
                changed.append((day, home, away, 9, 0))
            else:
                changed.append((day, home, away, hg, ag))
        second = predict(changed, "Club 01", "Club 02", cutoff_day=cutoff)
        self.assertEqual(first, second)

    def test_is_deterministic_order_invariant_and_does_not_mutate_results(self):
        before = list(ROWS_MANY)
        first = predict(ROWS_MANY, "Club 01", "Club 02", calibrate=False)
        second = predict(list(reversed(ROWS_MANY)), "Club 01", "Club 02", calibrate=False)
        self.assertEqual(first, second)
        self.assertEqual(ROWS_MANY, before)


class ModelFactorTest(unittest.TestCase):
    def test_opponent_strength_adjusts_attack_and_defence(self):
        rows = []
        start = date(2025, 1, 10)
        for i in range(10):
            day = (start + timedelta(days=i)).isoformat()
            rows.append((day, "Strong", "Weak", 4, 0))
            rows.append((day, "Weak", "Strong", 0, 4))
        params = fit_model(rows)
        self.assertGreater(params.attack["Strong"], params.attack["Weak"])
        self.assertLess(params.defense["Strong"], params.defense["Weak"])

    def test_recency_weighting_favors_recent_scoring(self):
        rows = []
        start = date(2025, 1, 1)
        for i in range(20):
            day = (start + timedelta(days=i)).isoformat()
            rows.append((day, "Recent", "Rival", 0, 1))
        for i in range(6):
            day = (start + timedelta(days=20 + i)).isoformat()
            rows.append((day, "Recent", "Rival", 4, 1))
        cutoff = (start + timedelta(days=27)).isoformat()
        recent = fit_model(rows, cutoff_day=cutoff, half_life_days=5.0)
        uniform = fit_model(rows, cutoff_day=cutoff, half_life_days=100000.0)
        recent_goals, _ = expected_goals(recent, "Recent", "Rival")
        uniform_goals, _ = expected_goals(uniform, "Recent", "Rival")
        self.assertGreater(recent_goals, uniform_goals)

    def test_dixon_coles_tau_and_fitted_rho(self):
        lam_h, lam_a, rho = 1.4, 1.1, -0.1
        self.assertAlmostEqual(tau(0, 0, lam_h, lam_a, rho), 1.0 - lam_h * lam_a * rho, places=12)
        self.assertAlmostEqual(tau(1, 0, lam_h, lam_a, rho), 1.0 + lam_a * rho, places=12)
        self.assertAlmostEqual(tau(0, 1, lam_h, lam_a, rho), 1.0 + lam_h * rho, places=12)
        self.assertAlmostEqual(tau(1, 1, lam_h, lam_a, rho), 1.0 - rho, places=12)
        self.assertEqual(tau(2, 2, lam_h, lam_a, rho), 1.0)
        rows = []
        start = date(2025, 1, 1)
        for i in range(20):
            day = (start + timedelta(days=i)).isoformat()
            rows.append((day, "A", "B", 1, 1))
        params = fit_model(rows)
        self.assertLess(params.rho, 0.0)

    def test_elo_comparator_ratings_and_probabilities(self):
        rows = [
            ("2025-01-01", "A", "B", 3, 0),
            ("2025-01-08", "A", "C", 2, 0),
            ("2025-01-15", "B", "C", 1, 0),
        ]
        ratings = elo_ratings(rows)
        self.assertGreater(ratings["A"], ratings["C"])
        self.assertLess(ratings["B"], ratings["A"])
        probs = elo_probabilities(rows, "A", "B")
        self.assertEqual(len(probs), 3)
        self.assertAlmostEqual(sum(probs), 1.0, places=12)
        self.assertGreater(probs[0], probs[2])
        self.assertGreater(elo_probabilities([], "A", "B")[0], elo_probabilities([], "A", "B")[2])
        same_day = [
            ("2025-01-01", "A", "B", 2, 0),
            ("2025-01-01", "C", "D", 1, 1),
            ("2025-01-01", "E", "F", 0, 3),
        ]
        self.assertEqual(elo_ratings(same_day), elo_ratings(list(reversed(same_day))))

    def test_calibration_abstains_below_minimum_samples(self):
        pairs = [((0.8, 0.1, 0.1), 0) for _ in range(59)]
        fit = fit_temperature(pairs, min_samples=60)
        self.assertFalse(fit.applied)
        self.assertEqual(fit.samples, 59)
        self.assertEqual(fit.temperature, 1.0)
        self.assertIn("insufficient calibration history", fit.reason)
        self.assertIsNone(fit.log_loss_before)
        self.assertIsNone(fit.log_loss_after)

    def test_calibration_fit_improves_overconfident_predictions(self):
        pairs = [((0.8, 0.1, 0.1), index % 3) for index in range(90)]
        fit = fit_temperature(pairs, min_samples=60)
        self.assertTrue(fit.applied)
        self.assertGreaterEqual(fit.samples, 60)
        self.assertLess(fit.temperature, 1.0)
        self.assertLess(fit.log_loss_after, fit.log_loss_before)
        calibrated = apply_calibration((0.8, 0.1, 0.1), fit.temperature)
        self.assertAlmostEqual(sum(calibrated), 1.0, places=12)
        self.assertLess(calibrated[0], 0.8)

    def test_constants_match_baseline_contract(self):
        self.assertEqual(MIN_FIXTURES, 5)
        self.assertEqual(MIN_CALIBRATION_SAMPLES, 60)
        self.assertTrue(math.isfinite(tau(0, 0, 1.0, 1.0, 0.0)))


if __name__ == "__main__":
    unittest.main()
