import math
import unittest
from datetime import datetime, timedelta, timezone

from courtpitch.data import Fixture
from courtpitch.evaluate import Evaluation, brier, evaluate, log_loss, predicted_outcome

TZ = timezone(timedelta(hours=7))


def make(fixture_id, day, home_goals, away_goals, hour=19):
    return Fixture(
        fixture_id=fixture_id,
        kickoff=datetime(2025, 8, day, hour, 0, tzinfo=TZ),
        home="Home " + fixture_id,
        away="Away " + fixture_id,
        home_goals=home_goals,
        away_goals=away_goals,
    )


PROBS = {"H": 0.5, "D": 0.3, "A": 0.2}


class LogLossTest(unittest.TestCase):
    def test_scores_negative_log_of_the_actual_outcome(self):
        self.assertAlmostEqual(log_loss(PROBS, "H"), -math.log(0.5), places=12)
        self.assertAlmostEqual(log_loss(PROBS, "D"), -math.log(0.3), places=12)

    def test_zero_probability_is_clipped_instead_of_infinite(self):
        score = log_loss({"H": 1.0, "D": 0.0, "A": 0.0}, "A")

        self.assertTrue(math.isfinite(score))
        self.assertAlmostEqual(score, -math.log(1e-15), places=6)

    def test_rejects_unknown_outcome(self):
        with self.assertRaises(ValueError):
            log_loss(PROBS, "draw")

    def test_rejects_probabilities_that_do_not_sum_to_one(self):
        with self.assertRaisesRegex(ValueError, "sum"):
            log_loss({"H": 0.5, "D": 0.3, "A": 0.3}, "H")

    def test_rejects_negative_probability(self):
        with self.assertRaises(ValueError):
            log_loss({"H": 1.2, "D": -0.1, "A": -0.1}, "H")

    def test_rejects_nan_probability(self):
        with self.assertRaises(ValueError):
            log_loss({"H": float("nan"), "D": 0.5, "A": 0.5}, "H")

    def test_rejects_infinite_probability(self):
        with self.assertRaises(ValueError):
            log_loss({"H": float("inf"), "D": 0.0, "A": 0.0}, "H")

    def test_rejects_missing_outcome_key(self):
        with self.assertRaises(ValueError):
            log_loss({"H": 1.0, "D": 0.0}, "H")


class BrierTest(unittest.TestCase):
    def test_sums_squared_error_over_all_three_outcomes(self):
        self.assertAlmostEqual(brier(PROBS, "H"), 0.38, places=12)
        self.assertAlmostEqual(brier(PROBS, "A"), 0.25 + 0.09 + 0.64, places=12)

    def test_perfect_prediction_scores_zero(self):
        self.assertAlmostEqual(brier({"H": 1.0, "D": 0.0, "A": 0.0}, "H"), 0.0, places=12)


class AccuracyTest(unittest.TestCase):
    def test_picks_the_most_likely_outcome(self):
        self.assertEqual(predicted_outcome({"H": 0.2, "D": 0.3, "A": 0.5}), "A")

    def test_uniform_tie_falls_back_to_home_first(self):
        self.assertEqual(predicted_outcome({"H": 1 / 3, "D": 1 / 3, "A": 1 / 3}), "H")


class EvaluateTest(unittest.TestCase):
    def test_evaluates_walk_forward_predictions(self):
        fixtures = [
            make("m1", 1, 1, 0),  # H, uniform 1/3
            make("m2", 2, 0, 0),  # D, H=2/4 D=1/4 A=1/4
        ]

        result = evaluate(fixtures)

        self.assertIsInstance(result, Evaluation)
        self.assertEqual(result.n, 2)
        expected_log_loss = (
            -math.log(1 / 3) + -math.log(1 / 4)
        ) / 2
        self.assertAlmostEqual(result.log_loss, expected_log_loss, places=12)
        expected_brier = (
            (1 - 1 / 3) ** 2 + 2 * (1 / 3) ** 2 + (1 / 2) ** 2 + (1 - 1 / 4) ** 2 + (1 / 4) ** 2
        ) / 2
        self.assertAlmostEqual(result.brier, expected_brier, places=12)
        # m1 is a uniform tie that still resolves to H; m2 predicts H but ends D.
        self.assertAlmostEqual(result.accuracy, 0.5, places=12)

    def test_rejects_empty_fixture_list(self):
        with self.assertRaisesRegex(ValueError, "at least one fixture"):
            evaluate([])

    def test_passes_alpha_and_window_through(self):
        fixtures = [make("m1", 1, 1, 0), make("m2", 2, 0, 1), make("m3", 3, 1, 1)]

        default = evaluate(fixtures)
        windowed = evaluate(fixtures, alpha=0.5, window=1)

        self.assertNotEqual(default.log_loss, windowed.log_loss)
        self.assertEqual(windowed.window, 1)
        self.assertEqual(windowed.alpha, 0.5)


if __name__ == "__main__":
    unittest.main()
