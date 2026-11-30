import unittest
from datetime import datetime, timedelta, timezone

from courtpitch.baseline import Prediction, walk_forward
from courtpitch.data import Fixture

TZ = timezone(timedelta(hours=7))
BASE = datetime(2025, 8, 1, 19, 0, tzinfo=TZ)


def make(fixture_id, day, home_goals, away_goals, hour=19):
    return Fixture(
        fixture_id=fixture_id,
        kickoff=datetime(2025, 8, day, hour, 0, tzinfo=TZ),
        home="Home " + fixture_id,
        away="Away " + fixture_id,
        home_goals=home_goals,
        away_goals=away_goals,
    )


class WalkForwardTest(unittest.TestCase):
    def test_first_fixture_without_history_is_uniform(self):
        predictions = walk_forward([make("m1", 1, 3, 0)])

        self.assertEqual(len(predictions), 1)
        self.assertIsInstance(predictions[0], Prediction)
        self.assertEqual(predictions[0].fixture.fixture_id, "m1")
        for outcome in ("H", "D", "A"):
            self.assertAlmostEqual(predictions[0].probs[outcome], 1 / 3, places=12)

    def test_probabilities_are_smoothed_result_frequencies(self):
        history = [
            make("h1", 1, 2, 0),  # H
            make("h2", 2, 1, 0),  # H
            make("h3", 3, 0, 1),  # A
            make("h4", 4, 1, 1),  # D
            make("h5", 5, 3, 1),  # H
            make("h6", 6, 0, 2),  # A
        ]
        target = make("m7", 7, 2, 2)

        probs = walk_forward(history + [target])[-1].probs

        self.assertAlmostEqual(probs["H"], 4 / 9, places=12)
        self.assertAlmostEqual(probs["D"], 2 / 9, places=12)
        self.assertAlmostEqual(probs["A"], 3 / 9, places=12)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=12)


class LeakageTest(unittest.TestCase):
    def test_same_kickoff_fixtures_share_history_and_probabilities(self):
        fixtures = [
            make("m1", 1, 2, 0),
            make("m2", 2, 1, 0),
            make("m3", 2, 0, 1),
        ]

        predictions = {p.fixture.fixture_id: p for p in walk_forward(fixtures)}

        for fixture_id in ("m2", "m3"):
            self.assertEqual(predictions[fixture_id].history_size, 1)
            self.assertAlmostEqual(predictions[fixture_id].probs["H"], 2 / 4, places=12)
            self.assertAlmostEqual(predictions[fixture_id].probs["D"], 1 / 4, places=12)
            self.assertAlmostEqual(predictions[fixture_id].probs["A"], 1 / 4, places=12)

    def test_simultaneous_fixtures_get_identical_probabilities(self):
        fixtures = [
            make("m1", 1, 1, 0),
            make("m2", 2, 3, 0, hour=19),
            make("m3", 2, 0, 3, hour=19),
        ]

        predictions = {p.fixture.fixture_id: p for p in walk_forward(fixtures)}

        self.assertEqual(predictions["m2"].probs, predictions["m3"].probs)

    def test_simultaneous_result_cannot_change_its_siblings_prediction(self):
        early = make("m1", 1, 1, 0)
        later = make("m4", 4, 1, 0)
        first = walk_forward([early, make("m2", 2, 3, 0), make("m3", 2, 1, 1), later])
        second = walk_forward([early, make("m2", 2, 3, 0), make("m3", 2, 0, 3), later])

        first_sibling = {p.fixture.fixture_id: p.probs for p in first}["m3"]
        second_sibling = {p.fixture.fixture_id: p.probs for p in second}["m3"]
        self.assertEqual(first_sibling, second_sibling)

    def test_prediction_never_uses_its_own_result(self):
        earlier = [make("m1", 1, 1, 0), make("m2", 2, 0, 1)]
        as_home_win = walk_forward(earlier + [make("m3", 3, 4, 0)])
        as_away_win = walk_forward(earlier + [make("m3", 3, 0, 4)])

        self.assertEqual(as_home_win[2].probs, as_away_win[2].probs)
        self.assertEqual(as_home_win[2].history_size, 2)

    def test_changing_a_later_result_leaves_earlier_distributions_alone(self):
        base = [make("m1", 1, 1, 0), make("m2", 2, 0, 1), make("m3", 3, 1, 1)]
        changed = base[:2] + [make("m3", 3, 5, 0)]

        before = [p.probs for p in walk_forward(base)][:2]
        after = [p.probs for p in walk_forward(changed)][:2]

        self.assertEqual(before, after)

    def test_input_order_does_not_change_any_prediction(self):
        fixtures = [
            make("m1", 1, 1, 0),
            make("m2", 2, 0, 1),
            make("m3", 3, 1, 1),
            make("m4", 3, 2, 1),
            make("m5", 5, 0, 2),
        ]

        straight = {p.fixture.fixture_id: p.probs for p in walk_forward(fixtures)}
        shuffled = {p.fixture.fixture_id: p.probs for p in walk_forward(list(reversed(fixtures)))}

        self.assertEqual(straight, shuffled)

    def test_predictions_are_returned_in_chronological_order(self):
        fixtures = [
            make("m3", 3, 0, 1),
            make("m1", 1, 1, 0),
            make("m2", 2, 1, 1),
        ]

        ids = [p.fixture.fixture_id for p in walk_forward(fixtures)]

        self.assertEqual(ids, ["m1", "m2", "m3"])


class WindowTest(unittest.TestCase):
    def test_window_uses_only_the_most_recent_results(self):
        fixtures = [
            make("m1", 1, 1, 0),  # H, falls outside the window
            make("m2", 2, 1, 1),  # D
            make("m3", 3, 0, 2),  # A
            make("m4", 4, 0, 0),  # target
        ]

        prediction = walk_forward(fixtures, window=1)[-1]

        self.assertEqual(prediction.history_size, 1)
        self.assertAlmostEqual(prediction.probs["H"], 1 / 4, places=12)
        self.assertAlmostEqual(prediction.probs["D"], 1 / 4, places=12)
        self.assertAlmostEqual(prediction.probs["A"], 2 / 4, places=12)


if __name__ == "__main__":
    unittest.main()
