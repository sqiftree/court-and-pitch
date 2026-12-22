import csv
import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import run_nba_winner
from courtpitch.nba.evaluate import (
    Evaluation,
    brier,
    constant_probs,
    evaluate,
    log_loss,
    predicted_outcome,
    reference_metrics,
    reliability_table,
)
from courtpitch.nba.winner import (
    OUTCOMES,
    Game,
    GameError,
    Prediction,
    load_games,
    probabilities,
    walk_forward,
)

TZ = timezone(timedelta(hours=-5))
HEADER = "game_id,tipoff,home,away,home_points,away_points,periods"


def write_csv(text):
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".csv", delete=False, encoding="utf-8", newline=""
    )
    handle.write(text)
    handle.close()
    return Path(handle.name)


def make(game_id, day, home_points, away_points, hour=19, periods=4):
    return Game(
        game_id=game_id,
        tipoff=datetime(2025, 11, day, hour, 0, tzinfo=TZ),
        home="Home " + game_id,
        away="Away " + game_id,
        home_points=home_points,
        away_points=away_points,
        periods=periods,
    )


class LoaderTest(unittest.TestCase):
    def test_loads_rounded_trip_csv(self):
        path = write_csv(HEADER + "\nNYK-01,2025-11-01T19:30:00-05:00,Knicks,Celtics,112,104,4\n")

        games = load_games(path)

        self.assertEqual(len(games), 1)
        game = games[0]
        self.assertEqual(game.game_id, "NYK-01")
        self.assertEqual(game.home, "Knicks")
        self.assertEqual(game.away, "Celtics")
        self.assertEqual((game.home_points, game.away_points, game.periods), (112, 104, 4))
        self.assertEqual(game.result, "H")
        self.assertFalse(game.went_to_overtime)

    def test_overtime_game_uses_final_result(self):
        path = write_csv(HEADER + "\nOT-01,2025-11-02T19:30:00-05:00,Lakers,Suns,131,128,5\n")

        game = load_games(path)[0]

        self.assertTrue(game.went_to_overtime)
        self.assertEqual(game.result, "H")

    def test_rejects_naive_tipoff(self):
        path = write_csv(HEADER + "\nG1,2025-11-01T19:30:00,Knicks,Celtics,112,104,4\n")

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_missing_column(self):
        path = write_csv("game_id,tipoff,home,away,home_points,away_points\nG1,2025-11-01T19:30:00-05:00,A,B,1,2\n")

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_duplicate_game_id(self):
        path = write_csv(
            HEADER
            + "\nG1,2025-11-01T19:30:00-05:00,A,B,112,104,4\n"
            + "G1,2025-11-02T19:30:00-05:00,C,D,101,99,4\n"
        )

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_tied_final_score(self):
        path = write_csv(HEADER + "\nG1,2025-11-01T19:30:00-05:00,A,B,100,100,4\n")

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_negative_points(self):
        path = write_csv(HEADER + "\nG1,2025-11-01T19:30:00-05:00,A,B,-1,104,4\n")

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_same_home_and_away(self):
        path = write_csv(HEADER + "\nG1,2025-11-01T19:30:00-05:00,A,A,112,104,4\n")

        with self.assertRaises(GameError):
            load_games(path)

    def test_rejects_fewer_than_four_periods(self):
        path = write_csv(HEADER + "\nG1,2025-11-01T19:30:00-05:00,A,B,112,104,3\n")

        with self.assertRaises(GameError):
            load_games(path)


class ProbabilitiesTest(unittest.TestCase):
    def test_only_home_and_away_outcomes_exist(self):
        self.assertEqual(OUTCOMES, ("H", "A"))

    def test_empty_history_is_uniform(self):
        probs = probabilities({})

        self.assertAlmostEqual(probs["H"], 0.5, places=12)
        self.assertAlmostEqual(probs["A"], 0.5, places=12)

    def test_smoothed_frequencies(self):
        probs = probabilities({"H": 3, "A": 1}, alpha=1.0)

        self.assertAlmostEqual(probs["H"], 4 / 6, places=12)
        self.assertAlmostEqual(probs["A"], 2 / 6, places=12)

    def test_rejects_unknown_outcome(self):
        with self.assertRaises(ValueError):
            probabilities({"D": 2})

    def test_rejects_non_positive_alpha(self):
        for alpha in (0, -1.0, float("nan"), float("inf")):
            with self.subTest(alpha=alpha):
                with self.assertRaises(ValueError):
                    probabilities({"H": 1}, alpha=alpha)


class WalkForwardTest(unittest.TestCase):
    def test_first_game_has_prior_and_no_history(self):
        predictions = walk_forward([make("g1", 1, 110, 100)])

        self.assertEqual(len(predictions), 1)
        self.assertIsInstance(predictions[0], Prediction)
        self.assertEqual(predictions[0].history_size, 0)
        self.assertAlmostEqual(predictions[0].probs["H"], 0.5, places=12)

    def test_uses_only_strictly_earlier_tipoffs(self):
        games = [
            make("g1", 1, 110, 100),  # H
            make("g2", 2, 95, 101),   # A
            make("g3", 3, 120, 118),  # H
        ]

        predictions = walk_forward(games)

        self.assertEqual([p.game.game_id for p in predictions], ["g1", "g2", "g3"])
        # g1: prior (1,1)/4 -> 0.5
        self.assertAlmostEqual(predictions[0].probs["H"], 0.5, places=12)
        # g2: H=1, A=0 -> (2/3, 1/3)
        self.assertAlmostEqual(predictions[1].probs["H"], 2 / 3, places=12)
        self.assertAlmostEqual(predictions[1].probs["A"], 1 / 3, places=12)
        # g3: H=1, A=1 -> (1+1)/(2+2)=0.5
        self.assertAlmostEqual(predictions[2].probs["H"], 0.5, places=12)
        self.assertEqual([p.history_size for p in predictions], [0, 1, 2])

    def test_simultaneous_games_share_history_and_do_not_leak(self):
        games = [
            make("g1", 1, 110, 100),
            make("g2", 2, 101, 99),    # H, same tipoff as g3
            make("g3", 2, 88, 120),    # A, same tipoff as g2
            make("g4", 3, 105, 106),   # A
        ]

        predictions = walk_forward(games)
        by_id = {p.game.game_id: p for p in predictions}

        self.assertEqual(by_id["g2"].probs, by_id["g3"].probs)
        self.assertEqual(by_id["g2"].history_size, 1)
        self.assertEqual(by_id["g3"].history_size, 1)
        # after g2 and g3 both results enter: H=2 (g1,g2), A=1 (g3)
        self.assertAlmostEqual(by_id["g4"].probs["H"], 3 / 5, places=12)
        self.assertAlmostEqual(by_id["g4"].probs["A"], 2 / 5, places=12)

    def test_window_keeps_most_recent_results_only(self):
        games = [
            make("g1", 1, 110, 100),  # H
            make("g2", 2, 110, 100),  # H
            make("g3", 3, 100, 110),  # A
            make("g4", 4, 100, 110),  # A
            make("g5", 5, 105, 104),  # H
        ]

        predictions = walk_forward(games, window=2)

        # g4 sees only g2(H), g3(A) -> (1+1)/(2+2)=0.5
        self.assertAlmostEqual(predictions[3].probs["H"], 0.5, places=12)
        self.assertEqual(predictions[4].history_size, 2)
        # g5 sees g3(A), g4(A) -> H=(0+1)/4=0.25, A=0.75
        self.assertAlmostEqual(predictions[4].probs["H"], 0.25, places=12)
        self.assertAlmostEqual(predictions[4].probs["A"], 0.75, places=12)

    def test_mixed_utc_offsets_order_by_instant(self):
        utc = timezone.utc
        games = [
            Game("late", datetime(2025, 11, 2, 1, 0, tzinfo=utc), "A", "B", 100, 90),
            Game(
                "early",
                datetime(2025, 11, 1, 19, 0, tzinfo=timezone(timedelta(hours=-4))),
                "C",
                "D",
                90,
                100,
            ),
        ]

        predictions = walk_forward(games)

        self.assertEqual([p.game.game_id for p in predictions], ["early", "late"])
        self.assertEqual(predictions[0].history_size, 0)
        self.assertEqual(predictions[1].history_size, 1)

    def test_overtime_result_enters_history_like_any_other(self):
        games = [
            make("g1", 1, 131, 128, periods=5),  # H in overtime
            make("g2", 2, 100, 95),
        ]

        predictions = walk_forward(games)

        self.assertAlmostEqual(predictions[1].probs["H"], 2 / 3, places=12)

    def test_rejects_invalid_window(self):
        with self.assertRaises(ValueError):
            walk_forward([make("g1", 1, 110, 100)], window=0)


def make_prediction(game_id, day, probs, home_points=110, away_points=100, periods=4):
    return Prediction(
        game=make(game_id, day, home_points, away_points, periods=periods),
        probs=probs,
        history_size=0,
    )


class MetricsTest(unittest.TestCase):
    def test_log_loss_matches_negative_log_probability(self):
        import math

        value = log_loss({"H": 0.75, "A": 0.25}, "H")

        self.assertAlmostEqual(value, -math.log(0.75), places=12)
        self.assertAlmostEqual(log_loss({"H": 0.75, "A": 0.25}, "A"), -math.log(0.25), places=12)

    def test_brier_is_sum_over_both_outcomes(self):
        # observed H with p(H)=0.75: (0.75-1)^2 + (0.25-0)^2 = 0.125
        self.assertAlmostEqual(brier({"H": 0.75, "A": 0.25}, "H"), 0.125, places=12)
        self.assertAlmostEqual(brier({"H": 0.5, "A": 0.5}, "A"), 0.5, places=12)
        self.assertAlmostEqual(brier({"H": 1.0, "A": 0.0}, "H"), 0.0, places=12)

    def test_metrics_reject_draw_and_bad_distributions(self):
        with self.assertRaises(ValueError):
            log_loss({"H": 0.5, "A": 0.5}, "D")
        with self.assertRaises(ValueError):
            brier({"H": 0.7, "A": 0.7}, "H")
        with self.assertRaises(ValueError):
            brier({"H": 0.5}, "H")
        with self.assertRaises(ValueError):
            log_loss({"H": 0.5, "A": 0.5}, "H", eps=0.0)

    def test_predicted_outcome_picks_larger_probability(self):
        self.assertEqual(predicted_outcome({"H": 0.6, "A": 0.4}), "H")
        self.assertEqual(predicted_outcome({"H": 0.4, "A": 0.6}), "A")
        self.assertEqual(predicted_outcome({"H": 0.5, "A": 0.5}), "H")

    def test_reliability_table_bins_both_outcomes(self):
        predictions = [
            make_prediction("g1", 1, {"H": 0.5, "A": 0.5}, 110, 100),
            make_prediction("g2", 2, {"H": 0.5, "A": 0.5}, 100, 110),
        ]

        table = reliability_table(predictions)

        self.assertEqual(set(table), {"H", "A"})
        self.assertEqual(len(table["H"]), 10)
        bin_five = table["H"][5]
        self.assertEqual(bin_five.count, 2)
        self.assertAlmostEqual(bin_five.mean_prob, 0.5, places=12)
        self.assertAlmostEqual(bin_five.empirical_rate, 0.5, places=12)
        self.assertIsNone(table["H"][0].mean_prob)


class EvaluateTest(unittest.TestCase):
    def test_hand_computed_two_game_walk_forward(self):
        games = [
            make("g1", 1, 110, 100),  # H: forecast 0.5 -> ll ln2, brier 0.5
            make("g2", 2, 100, 110),  # A: forecast (2/3, 1/3) -> ll ln3, brier 4/9+4/9=8/9
        ]

        result = evaluate(games)

        self.assertIsInstance(result, Evaluation)
        self.assertEqual(result.n, 2)
        import math

        self.assertAlmostEqual(result.log_loss, (math.log(2) + math.log(3)) / 2, places=12)
        self.assertAlmostEqual(result.brier, (0.5 + 8 / 9) / 2, places=12)
        self.assertAlmostEqual(result.accuracy, 0.5, places=12)
        self.assertAlmostEqual(result.home_rate, 0.5, places=12)
        self.assertEqual(result.alpha, 1.0)
        self.assertIsNone(result.window)

    def test_empty_cohort_raises(self):
        with self.assertRaises(ValueError):
            evaluate([])

    def test_evaluate_rejects_bad_window(self):
        with self.assertRaises(ValueError):
            evaluate([make("g1", 1, 110, 100)], window=0)


class ReferenceMetricsTest(unittest.TestCase):
    def test_constant_probs_are_symmetric(self):
        probs = constant_probs()

        self.assertEqual(set(probs), set(OUTCOMES))
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=12)
        self.assertEqual(probs["H"], probs["A"])

    def test_constant_probs_reject_bad_probability(self):
        for bad in (0.0, 1.0, -0.2, 1.5):
            with self.assertRaises(ValueError):
                constant_probs(bad)

    def test_hand_computed_reference_matches_uniform_forecast(self):
        predictions = walk_forward([make("g1", 1, 110, 100), make("g2", 2, 100, 110)])

        reference = reference_metrics(predictions)

        self.assertEqual(reference.n, 2)
        self.assertAlmostEqual(reference.log_loss, math.log(2), places=12)
        self.assertAlmostEqual(reference.brier, 0.5, places=12)
        self.assertAlmostEqual(reference.accuracy, 0.5, places=12)

    def test_reference_uses_the_same_games_as_the_model(self):
        games = [make("g1", 1, 110, 100), make("g2", 2, 100, 110), make("g3", 3, 120, 111)]

        result = evaluate(games)

        reference = result.reference
        assert reference is not None
        self.assertEqual(reference.n, result.n)

    def test_reference_is_beat_or_lost_by_the_model_honestly(self):
        # First game is always 0.5/0.5, so a two-game cohort cannot tie by luck
        # unless the model itself stayed uniform.
        result = evaluate([make("g1", 1, 110, 100), make("g2", 2, 100, 110)])

        reference = result.reference
        assert reference is not None
        self.assertGreater(result.log_loss, reference.log_loss)
        self.assertAlmostEqual(reference.log_loss, math.log(2), places=12)

    def test_empty_predictions_reject_reference(self):
        with self.assertRaises(ValueError):
            reference_metrics([])

    def test_reference_ignores_the_model_probabilities(self):
        # The reference is constant by definition, so a model with odd numbers
        # on the same games must not change its score.
        odd = Prediction(game=make("g1", 1, 110, 100), probs={"H": 0.9, "A": 0.1}, history_size=0)
        plain = Prediction(game=make("g1", 1, 110, 100), probs={"H": 0.5, "A": 0.5}, history_size=0)

        self.assertEqual(reference_metrics([odd]), reference_metrics([plain]))


class BundledDataTest(unittest.TestCase):
    def test_bundled_dataset_is_synthetic_and_has_overtime_games(self):
        path = Path(run_nba_winner.DEFAULT_DATA)

        games = load_games(path)

        self.assertGreaterEqual(len(games), 30)
        self.assertTrue(any(game.went_to_overtime for game in games))
        self.assertGreater(len({game.home for game in games}), 2)

    def test_cli_json_is_deterministic_and_labeled_synthetic(self):
        outputs = []
        for _ in range(2):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = run_nba_winner.main(["--json"])
            self.assertEqual(code, 0)
            outputs.append(buffer.getvalue())

        self.assertEqual(outputs[0], outputs[1])
        payload = json.loads(outputs[0])
        self.assertTrue(payload["synthetic"])
        self.assertIn("log_loss", payload)
        self.assertIn("brier", payload)
        self.assertNotIn("draw", outputs[0].lower())
        self.assertNotIn("H/D/A", outputs[0])

    def test_cli_reports_reference_floor_for_the_same_cohort(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = run_nba_winner.main(["--json"])

        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["reference_probability"], 0.5)
        self.assertAlmostEqual(payload["reference_log_loss"], math.log(2), places=12)
        self.assertAlmostEqual(payload["reference_brier"], 0.5, places=12)
        self.assertFalse(payload["beats_reference"])
        self.assertGreater(payload["log_loss"], payload["reference_log_loss"])

    def test_cli_text_is_em_dash_free(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = run_nba_winner.main([])

        self.assertEqual(code, 0)
        self.assertNotIn("\u2014", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
