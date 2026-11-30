"""Offline tests for the EPL learning-curve runner.

The fixtures and scorelines are synthetic: this file verifies the split and
selection machinery, never the football.  No network access is used.
"""

import json
import unittest
from datetime import datetime, timedelta, timezone

from courtpitch.evaluate import log_loss
from experiments.epldata import Match
from experiments.models import DixonColesPoisson, PoissonStrength
from experiments.run_experiment import (
    ExperimentError,
    format_table,
    score_predictions,
    run_study,
)
from experiments.splits import split_matches

SEASON_STARTS = {
    "2018-19": 2018,
    "2020-21": 2020,
    "2021-22": 2021,
    "2022-23": 2022,
    "2023-24": 2023,
    "2024-25": 2024,
}
TEAMS = [f"Club {i:02d}" for i in range(20)]
OUTCOME_ORDER = ("H", "D", "A")


def make_match(season, kickoff, home, away, home_goals, away_goals):
    match = Match(season, kickoff, home, away, home_goals, away_goals)
    return match


def synthetic_season(season, year, salt=0):
    matches = []
    start = datetime(year, 8, 1, 15, 0, tzinfo=timezone.utc)
    for round_number in range(38):
        for pair in range(10):
            home = TEAMS[(round_number + pair) % 20]
            away = TEAMS[(round_number + pair + 10) % 20]
            kickoff = start + timedelta(days=7 * round_number, hours=pair % 3)
            home_goals = (round_number * 3 + pair + year + salt) % 4
            away_goals = (round_number + pair * 2 + year % 3 + salt) % 3
            matches.append(make_match(season, kickoff, home, away, home_goals, away_goals))
    return matches


def synthetic_dataset():
    matches = []
    for offset, (season, year) in enumerate(sorted(SEASON_STARTS.items(), key=lambda kv: kv[1])):
        matches.extend(synthetic_season(season, year, salt=offset))
    return matches


class ConstantModel:
    """Opponent-blind model used to isolate split and selection behaviour."""

    def __init__(self, name, probs):
        self.name = name
        self.probs = dict(probs)
        self.fitted_on = None

    def fit(self, matches):
        self.fitted_on = list(matches)
        return self

    def predict(self, home, away):
        return dict(self.probs)


def constant_factories(**probs_by_name):
    return {
        name: (lambda p=probs: (lambda: ConstantModel(name, p)))()
        for name, probs in probs_by_name.items()
    }


GOOD_VALIDATION = {"H": 0.55, "D": 0.25, "A": 0.20}
BAD_VALIDATION = {"H": 0.34, "D": 0.33, "A": 0.33}


class ScorePredictionsTest(unittest.TestCase):
    def test_matches_courtpitch_log_loss_and_brier(self):
        matches = synthetic_season("2023-24", 2023)[:3]
        probs = [{"H": 0.5, "D": 0.3, "A": 0.2} for _ in matches]

        score = score_predictions(probs, matches)

        expected_log_loss = sum(log_loss(p, m.outcome) for p, m in zip(probs, matches)) / len(matches)
        self.assertAlmostEqual(score.log_loss, expected_log_loss, places=12)
        self.assertEqual(score.n, 3)
        self.assertGreaterEqual(score.brier, 0.0)

    def test_rejects_mismatched_lengths(self):
        matches = synthetic_season("2023-24", 2023)[:2]
        with self.assertRaises(ExperimentError):
            score_predictions([{"H": 0.5, "D": 0.3, "A": 0.2}], matches)


class IdenticalCohortTest(unittest.TestCase):
    def test_every_candidate_scores_the_same_380_fixtures(self):
        matches = synthetic_dataset()
        output = run_study(
            matches,
            histories=(1, 2),
            model_factories=constant_factories(good=GOOD_VALIDATION, bad=BAD_VALIDATION),
        )

        self.assertEqual(output["n_validation"], 380)
        self.assertEqual(output["n_holdout"], 380)
        for row in output["candidates"]:
            self.assertEqual(row["validation"]["n"], 380)
            self.assertEqual(row["holdout"]["n"], 380)

            _, validation = split_matches(matches, "2023-24", row["history"])
            _, holdout = split_matches(matches, "2024-25", row["history"])
            self.assertEqual(len(validation), row["validation"]["n"])
            self.assertEqual(len(holdout), row["holdout"]["n"])

    def test_validation_split_never_contains_holdout_matches(self):
        matches = synthetic_dataset()
        for history in (1, 2, 4):
            train, validation = split_matches(matches, "2023-24", history)
            _, holdout = split_matches(matches, "2024-25", history)

            self.assertLess(max(m.kickoff for m in train), min(m.kickoff for m in validation))
            self.assertTrue({m.season for m in validation} == {"2023-24"})
            self.assertTrue({m.season for m in holdout} == {"2024-25"})
            self.assertFalse(
                {(m.season, m.kickoff, m.home, m.away) for m in train}
                & {(m.season, m.kickoff, m.home, m.away) for m in validation}
            )


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.matches = synthetic_dataset()

    def test_selection_is_minimum_validation_log_loss(self):
        output = run_study(
            self.matches,
            histories=(1, 2, 4),
            model_factories=constant_factories(good=GOOD_VALIDATION, bad=BAD_VALIDATION),
        )

        best = min(
            output["candidates"],
            key=lambda row: (row["validation"]["log_loss"], row["validation"]["brier"], row["model"], row["history"]),
        )
        self.assertEqual(output["selected"], best["key"])
        self.assertEqual(best["model"], "good")

    def test_holdout_results_do_not_change_the_selected_candidate(self):
        flipped = [
            make_match(m.season, m.kickoff, m.home, m.away, m.away_goals, m.home_goals)
            if m.season == "2024-25"
            else m
            for m in self.matches
        ]
        kwargs: dict = dict(
            histories=(1, 2),
            model_factories=constant_factories(good=GOOD_VALIDATION, bad=BAD_VALIDATION),
        )

        original = run_study(self.matches, **kwargs)
        perturbed = run_study(flipped, **kwargs)

        self.assertEqual(original["selected"], perturbed["selected"])
        validation = {
            (row["model"], row["history"]): row["validation"] for row in original["candidates"]
        }
        validation_flipped = {
            (row["model"], row["history"]): row["validation"] for row in perturbed["candidates"]
        }
        self.assertEqual(validation, validation_flipped)

    def test_history_windows_are_strictly_prior_seasons(self):
        output = run_study(
            self.matches,
            histories=(2,),
            model_factories=constant_factories(good=GOOD_VALIDATION),
        )

        row = output["candidates"][0]
        self.assertEqual(row["train_seasons_validation"], ["2021-22", "2022-23"])

    def test_duplicate_and_empty_histories_are_rejected(self):
        factories = constant_factories(good=GOOD_VALIDATION)
        for histories in ([], (1, 1), (0,)):
            with self.assertRaises(ExperimentError):
                run_study(self.matches, histories=histories, model_factories=factories)


class ReportTest(unittest.TestCase):
    def test_holdout_metrics_reported_for_every_candidate_and_serialisable(self):
        matches = synthetic_dataset()
        output = run_study(
            matches,
            histories=(1, 2),
            model_factories=constant_factories(good=GOOD_VALIDATION, bad=BAD_VALIDATION),
        )

        self.assertEqual(len(output["candidates"]), 4)
        for row in output["candidates"]:
            self.assertTrue(0.0 <= row["holdout"]["brier"] <= 2.0)
            self.assertGreater(row["holdout"]["log_loss"], 0.0)
            self.assertEqual(row["holdout"]["n"], 380)
        self.assertIn(output["selected"], {row["key"] for row in output["candidates"]})
        self.assertIn("test logloss", format_table(output))
        json.dumps(output, sort_keys=True)

    def test_result_is_deterministic(self):
        matches = synthetic_dataset()
        kwargs = dict(
            histories=(1,),
            model_factories=constant_factories(good=GOOD_VALIDATION, bad=BAD_VALIDATION),
        )

        self.assertEqual(run_study(matches, **kwargs), run_study(matches, **kwargs))


class RealModelIntegrationTest(unittest.TestCase):
    """Runs all four models end to end with a reduced optimiser budget."""

    def test_all_models_fit_and_score_offline(self):
        matches = synthetic_dataset()
        factories = {
            "league_frequency": lambda: __import__(
                "experiments.models", fromlist=["LeagueFrequency"]
            ).LeagueFrequency(),
            "team_frequency": lambda: __import__(
                "experiments.models", fromlist=["TeamFrequency"]
            ).TeamFrequency(),
            "poisson": lambda: PoissonStrength(iterations=40),
            "poisson_dc": lambda: DixonColesPoisson(iterations=40),
        }

        output = run_study(matches, histories=(1,), model_factories=factories)

        self.assertEqual({row["model"] for row in output["candidates"]}, set(factories))
        self.assertEqual(len(output["candidates"]), 4)
        self.assertIn(output["selected"], {row["key"] for row in output["candidates"]})


if __name__ == "__main__":
    unittest.main()
