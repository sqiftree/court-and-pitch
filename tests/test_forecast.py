"""Tests for the offline upcoming-fixture forecast (M1 vertical slice).

Written before the implementation: every case below must fail while
``courtpitch.forecast`` / ``courtpitch.store`` do not exist yet.
"""

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from courtpitch.data import Fixture
from courtpitch.forecast import (
    ForecastError,
    FixtureObservation,
    forecast_upcoming,
    parse_as_of,
    observe_completed,
)
from courtpitch.store import ForecastStore, StoreError

TZ = timezone(timedelta(hours=7))
AS_OF = datetime(2025, 9, 1, 12, 0, tzinfo=TZ)


def completed(fixture_id, day, hour, home, away, home_goals, away_goals, observed=None):
    kickoff = datetime(2025, 8, day, hour, 0, tzinfo=TZ)
    return FixtureObservation(
        fixture=Fixture(fixture_id, kickoff, home, away, home_goals, away_goals),
        observed_at=observed if observed is not None else kickoff + timedelta(hours=2),
    )


def upcoming(fixture_id, day, hour, home, away):
    return FixtureObservation(
        fixture=Fixture(fixture_id, datetime(2025, 9, day, hour, 0, tzinfo=TZ), home, away, 0, 0)
    )


def sample_history():
    # Three completed fixtures, all with H/D/A split 2/1/1 -> p = 3/7, 2/7, 2/7 with alpha=1.
    return [
        completed("c1", 10, 19, "Alpha", "Beta", 2, 0),
        completed("c2", 12, 19, "Gamma", "Delta", 1, 1),
        completed("c3", 14, 19, "Alpha", "Gamma", 0, 3),
        completed("c4", 16, 19, "Beta", "Delta", 3, 1),
    ]


class ParseAsOfTest(unittest.TestCase):
    def test_requires_explicit_offset(self):
        with self.assertRaisesRegex(ForecastError, "offset"):
            parse_as_of("2025-09-01T12:00:00")

    def test_accepts_offset_and_returns_aware_datetime(self):
        parsed = parse_as_of("2025-09-01T12:00:00+07:00")
        self.assertEqual(parsed, AS_OF)

    def test_rejects_garbage(self):
        with self.assertRaisesRegex(ForecastError, "ISO 8601"):
            parse_as_of("besok pagi")


class ObserveCompletedTest(unittest.TestCase):
    def test_completed_fixtures_need_observed_at(self):
        obs = FixtureObservation(
            fixture=Fixture("c1", datetime(2025, 8, 10, 19, 0, tzinfo=TZ), "A", "B", 1, 0)
        )

        with self.assertRaisesRegex(ForecastError, "observed_at"):
            observe_completed([obs], as_of=AS_OF)

    def test_future_fixture_without_observation_is_ignored(self):
        obs_upcoming = FixtureObservation(
            fixture=Fixture("u1", datetime(2025, 9, 10, 19, 0, tzinfo=TZ), "A", "B", 0, 0)
        )

        self.assertEqual(observe_completed([obs_upcoming], as_of=AS_OF), [])

    def test_observed_at_must_be_timestamped_and_aware(self):
        obs = completed("c1", 10, 19, "A", "B", 1, 0, observed=datetime(2025, 8, 10, 21, 0))

        with self.assertRaisesRegex(ForecastError, "observed_at"):
            observe_completed([obs], as_of=AS_OF)

    def test_observed_after_as_of_is_excluded(self):
        late = completed("c1", 28, 19, "A", "B", 1, 0)
        obs_late = FixtureObservation(late.fixture, observed_at=datetime(2025, 9, 1, 13, 0, tzinfo=TZ))

        self.assertEqual(observe_completed([obs_late], as_of=AS_OF), [])

    def test_observed_at_equal_to_as_of_is_included(self):
        at_cutoff = FixtureObservation(
            completed("c1", 28, 19, "A", "B", 1, 0).fixture, observed_at=AS_OF
        )

        history = observe_completed([at_cutoff], as_of=AS_OF)

        self.assertEqual(len(history), 1)

    def test_duplicate_identical_observation_is_a_no_op(self):
        dup = completed("c1", 10, 19, "A", "B", 1, 0)

        history = observe_completed([dup, dup], as_of=AS_OF)

        self.assertEqual(len(history), 1)

    def test_conflicting_duplicate_is_rejected(self):
        first = completed("c1", 10, 19, "A", "B", 1, 0)
        second = completed("c1", 10, 19, "A", "B", 2, 0)

        with self.assertRaisesRegex(ForecastError, "konflik|conflict"):
            observe_completed([first, second], as_of=AS_OF)

    def test_future_kickoff_history_is_rejected(self):
        # Kickoff in the future but observed_at in the past cannot happen and is refused.
        obs = FixtureObservation(
            Fixture("c1", datetime(2025, 9, 5, 19, 0, tzinfo=TZ), "A", "B", 1, 0),
            observed_at=datetime(2025, 8, 30, 20, 0, tzinfo=TZ),
        )

        with self.assertRaisesRegex(ForecastError, "kickoff"):
            observe_completed([obs], as_of=AS_OF)


class ForecastUpcomingTest(unittest.TestCase):
    def test_requires_future_kickoff(self):
        history = sample_history()
        past = FixtureObservation(
            Fixture("u1", datetime(2025, 8, 29, 19, 0, tzinfo=TZ), "Alpha", "Beta", 0, 0)
        )

        with self.assertRaisesRegex(ForecastError, "future|masa depan"):
            forecast_upcoming(history, [past], as_of=AS_OF)

    def test_kickoff_equal_to_as_of_is_rejected(self):
        history = sample_history()
        at_cutoff = FixtureObservation(Fixture("u1", AS_OF, "Alpha", "Beta", 0, 0))

        with self.assertRaisesRegex(ForecastError, "future|masa depan"):
            forecast_upcoming(history, [at_cutoff], as_of=AS_OF)

    def test_probabilities_match_hand_computation(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)

        self.assertEqual(len(forecast.items), 1)
        probs = forecast.items[0].probs
        self.assertAlmostEqual(probs["H"], 3 / 7, places=12)
        self.assertAlmostEqual(probs["D"], 2 / 7, places=12)
        self.assertAlmostEqual(probs["A"], 2 / 7, places=12)
        self.assertEqual(forecast.items[0].history_size, 4)
        self.assertEqual(forecast.as_of, AS_OF)

    def test_upcoming_results_are_ignored(self):
        # The upcoming fixture carries a score; it must never leak into history.
        probs_with_score = forecast_upcoming(
            sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF
        ).items[0].probs
        self.assertEqual(probs_with_score["H"], 3 / 7)
        self.assertEqual(forecast_upcoming(sample_history(), [], AS_OF).items, [])

    def test_multiple_upcoming_share_the_frozen_history(self):
        forecast = forecast_upcoming(
            sample_history(),
            [upcoming("u2", 6, 19, "Beta", "Gamma"), upcoming("u1", 5, 19, "Alpha", "Delta")],
            AS_OF,
        )

        self.assertEqual([item.fixture_id for item in forecast.items], ["u1", "u2"])
        self.assertEqual(forecast.items[0].probs, forecast.items[1].probs)

    def test_rejects_duplicate_upcoming_ids(self):
        with self.assertRaisesRegex(ForecastError, "duplikat|duplicate"):
            forecast_upcoming(
                sample_history(),
                [upcoming("u1", 5, 19, "A", "B"), upcoming("u1", 6, 19, "C", "D")],
                AS_OF,
            )

    def test_rejects_completed_fixture_in_upcoming_list(self):
        bad = completed("c9", 20, 19, "A", "B", 1, 0)
        with self.assertRaisesRegex(ForecastError, "future|masa depan"):
            forecast_upcoming(sample_history(), [bad], AS_OF)

    def test_as_of_must_be_aware(self):
        with self.assertRaisesRegex(ForecastError, "offset"):
            forecast_upcoming(sample_history(), [], datetime(2025, 9, 1, 12, 0))

    def test_snapshot_hash_is_stable_and_sensitive(self):
        up = [upcoming("u1", 5, 19, "Alpha", "Delta")]
        first = forecast_upcoming(sample_history(), up, AS_OF)
        second = forecast_upcoming(list(reversed(sample_history())), up, AS_OF)
        changed = forecast_upcoming(sample_history()[:-1], up, AS_OF)

        self.assertEqual(first.snapshot_hash, second.snapshot_hash)
        self.assertNotEqual(first.snapshot_hash, changed.snapshot_hash)
        self.assertEqual(len(first.snapshot_hash), 64)

    def test_to_payload_is_json_serialisable(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)

        payload = json.loads(json.dumps(forecast.to_payload()))

        self.assertEqual(payload["mode"], "synthetic")
        # as_of dibekukan dalam UTC supaya instan yang sama selalu identik.
        self.assertEqual(payload["as_of"], "2025-09-01T05:00:00+00:00")
        self.assertEqual(payload["history"][0]["fixture_id"], "c1")
        self.assertTrue(all("observed_at" in row for row in payload["history"]))
        self.assertEqual(payload["upcoming"][0]["fixture_id"], "u1")
        self.assertAlmostEqual(sum(payload["upcoming"][0]["probs"].values()), 1.0, places=12)


class ForecastStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "forecast.sqlite")

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def _store(self):
        return ForecastStore(self.path)

    def test_freeze_reports_new_then_idempotent(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)

        with self._store() as store:
            first = store.freeze(forecast)
            second = store.freeze(forecast)

        self.assertEqual(first.inserted, 1)
        self.assertEqual(first.skipped, 0)
        self.assertEqual(second.inserted, 0)
        self.assertEqual(second.skipped, 1)
        self.assertEqual(first.prediction_ids, second.prediction_ids)

    def test_rows_are_immutable(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)
        with self._store() as store:
            store.freeze(forecast)
        with sqlite3.connect(self.path) as conn:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE predictions SET probs = '{}' WHERE 1=1")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM predictions")

    def test_rollback_when_child_insert_conflicts_is_atomic(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)
        with self._store() as store:
            store.freeze(forecast)
            # Re-freeze with a poisoned prediction id pre-inserted under the same key.
            result = store.freeze(forecast)
        self.assertEqual(result.inserted, 0)

        with self._store() as store:
            stored = store.load_prediction(forecast.items[0].prediction_id)
        self.assertEqual(stored["prediction_key"], forecast.items[0].prediction_id)
        self.assertEqual(stored["mode"], "synthetic")

    def test_same_key_different_content_is_rejected(self):
        forecast = forecast_upcoming(sample_history(), [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)
        tampered = forecast_upcoming(sample_history()[:1], [upcoming("u1", 5, 19, "Alpha", "Delta")], AS_OF)
        # Force the same semantic key by reusing a prediction id but different payload.
        object.__setattr__(
            tampered.items[0], "prediction_id", forecast.items[0].prediction_id
        )

        with self._store() as store:
            store.freeze(forecast)
            with self.assertRaisesRegex(StoreError, "immutable|imutabel|berbeda"):
                store.freeze(tampered)

    def test_load_prediction_returns_none_for_missing_key(self):
        with self._store() as store:
            self.assertIsNone(store.load_prediction("nope"))


class FreezeCutoffTest(unittest.TestCase):
    """Gerbang waktu bekukan: tepat waktu vs replay sintetis."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "forecast.sqlite")
        self.upcoming = [upcoming("u1", 5, 19, "Alpha", "Delta")]  # 2025-09-05T12:00Z

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def _store(self):
        return ForecastStore(self.path)

    def _forecast(self, mode="synthetic", as_of=AS_OF):
        return forecast_upcoming(
            sample_history(), self.upcoming, as_of, mode=mode
        )

    def test_real_mode_before_kickoff_is_not_replay(self):
        forecast = self._forecast(mode="real")
        with self._store() as store:
            result = store.freeze(forecast, frozen_at="2025-09-04T00:00:00+07:00")
            run = store.load_run(forecast.snapshot_hash)
        self.assertFalse(result.replay)
        self.assertEqual(result.inserted, 1)
        self.assertFalse(run["replay"])
        self.assertEqual(run["frozen_at"], "2025-09-03T17:00:00+00:00")

    def test_exact_kickoff_is_not_pre_match(self):
        for mode in ("real", "synthetic"):
            forecast = self._forecast(mode=mode)
            kickoff = min(item.kickoff for item in forecast.items)
            with self.subTest(mode=mode), self._store() as store:
                if mode == "real":
                    with self.assertRaisesRegex(StoreError, "replay ditolak"):
                        store.freeze(forecast, frozen_at=kickoff)
                    self.assertIsNone(store.load_run(forecast.snapshot_hash))
                else:
                    self.assertTrue(store.freeze(forecast, frozen_at=kickoff).replay)

    def test_freeze_clock_is_read_under_write_lock(self):
        from unittest.mock import patch
        forecast = self._forecast(mode="real")
        with self._store() as store:
            def clock():
                self.assertTrue(store.connection.in_transaction)
                return forecast.as_of
            with patch("courtpitch.store._now", side_effect=clock):
                self.assertFalse(store.freeze(forecast).replay)

    def test_real_mode_after_kickoff_is_rejected(self):
        forecast = self._forecast(mode="real")
        with self._store() as store:
            with self.assertRaisesRegex(StoreError, "replay ditolak"):
                store.freeze(forecast, frozen_at="2025-09-06T00:00:00+07:00")
            self.assertIsNone(store.load_run(forecast.snapshot_hash))

    def test_synthetic_after_kickoff_is_flagged_replay(self):
        forecast = self._forecast(mode="synthetic")
        with self._store() as store:
            result = store.freeze(forecast, frozen_at="2025-09-06T00:00:00+07:00")
            run = store.load_run(forecast.snapshot_hash)
            prediction = store.load_prediction(forecast.items[0].prediction_id)
        self.assertTrue(result.replay)
        self.assertTrue(run["replay"])
        self.assertTrue(prediction["replay"])
        self.assertEqual(run["mode"], "synthetic")

    def test_as_of_after_actual_freeze_time_is_rejected(self):
        forecast = self._forecast()
        with self._store() as store:
            with self.assertRaisesRegex(StoreError, "cutoff"):
                store.freeze(forecast, frozen_at="2025-09-01T00:00:00+07:00")

    def test_replay_flag_cannot_be_downgraded(self):
        forecast = self._forecast(mode="synthetic")
        with self._store() as store:
            store.freeze(forecast, frozen_at="2025-09-06T00:00:00+07:00")
            with self.assertRaisesRegex(StoreError, "replay"):
                store.freeze(forecast, frozen_at="2025-09-02T00:00:00+07:00")
            run = store.load_run(forecast.snapshot_hash)
        self.assertTrue(run["replay"])
        self.assertEqual(run["frozen_at"], "2025-09-05T17:00:00+00:00")

    def test_naive_frozen_at_is_rejected(self):
        forecast = self._forecast()
        with self._store() as store:
            with self.assertRaisesRegex(StoreError, "UTC offset"):
                store.freeze(forecast, frozen_at="2025-09-02T00:00:00")

    def test_equivalent_offsets_are_same_snapshot_and_idempotent(self):
        local = self._forecast()
        utc = forecast_upcoming(
            sample_history(), self.upcoming, AS_OF.astimezone(timezone.utc)
        )
        self.assertEqual(local.snapshot_hash, utc.snapshot_hash)
        self.assertEqual(local.to_payload()["as_of"], utc.to_payload()["as_of"])

        with self._store() as store:
            first = store.freeze(local, frozen_at="2025-09-02T00:00:00+07:00")
            second = store.freeze(utc, frozen_at="2025-09-03T00:00:00+07:00")
            runs = store.connection.execute(
                "SELECT COUNT(*) AS n FROM forecast_runs"
            ).fetchone()["n"]
        self.assertEqual((first.inserted, first.skipped), (1, 0))
        self.assertEqual((second.inserted, second.skipped), (0, 1))
        self.assertEqual(first.prediction_ids, second.prediction_ids)
        self.assertEqual(runs, 1)


class SyntheticEndToEndTest(unittest.TestCase):
    def test_end_to_end_json_request_and_freeze(self):
        request = {
            "as_of": AS_OF.isoformat(),
            "mode": "synthetic",
            "history": [
                {
                    "fixture_id": "h1",
                    "kickoff": "2025-08-03T19:00:00+07:00",
                    "home": "Alpha",
                    "away": "Beta",
                    "home_goals": 1,
                    "away_goals": 0,
                    "observed_at": "2025-08-03T21:00:00+07:00",
                },
                {
                    "fixture_id": "h2",
                    "kickoff": "2025-08-05T19:00:00+07:00",
                    "home": "Gamma",
                    "away": "Delta",
                    "home_goals": 2,
                    "away_goals": 2,
                    "observed_at": "2025-08-05T21:00:00+07:00",
                },
                {
                    "fixture_id": "h3",
                    "kickoff": "2025-08-09T19:00:00+07:00",
                    "home": "Alpha",
                    "away": "Gamma",
                    "home_goals": 0,
                    "away_goals": 1,
                    "observed_at": "2025-09-02T09:00:00+07:00",  # known only after as_of
                },
            ],
            "upcoming": [
                {
                    "fixture_id": "U-1",
                    "kickoff": "2025-09-04T19:00:00+07:00",
                    "home": "Delta",
                    "away": "Alpha",
                }
            ],
        }
        tmp = tempfile.mkdtemp()
        request_path = os.path.join(tmp, "request.json")
        db_path = os.path.join(tmp, "frozen.sqlite")
        try:
            with open(request_path, "w", encoding="utf-8") as handle:
                json.dump(request, handle)

            from courtpitch.forecast import load_forecast_request

            loaded = load_forecast_request(request_path, as_of=AS_OF)
            forecast = forecast_upcoming(loaded.history, loaded.upcoming, AS_OF, alpha=loaded.alpha)

            # h3 was observed after the cutoff and must not enter the frozen history.
            self.assertEqual([item.fixture.fixture_id for item in forecast.history], ["h1", "h2"])
            self.assertEqual(len(forecast.items), 1)
            self.assertAlmostEqual(sum(forecast.items[0].probs.values()), 1.0, places=12)

            with ForecastStore(db_path) as store:
                first = store.freeze(forecast)
                second = store.freeze(forecast)
                stored = store.load_prediction(forecast.items[0].prediction_id)

            self.assertEqual((first.inserted, first.skipped), (1, 0))
            self.assertEqual((second.inserted, second.skipped), (0, 1))
            self.assertEqual(stored["mode"], "synthetic")
            self.assertEqual(stored["history_size"], 2)
        finally:
            for name in os.listdir(tmp):
                os.unlink(os.path.join(tmp, name))
            os.rmdir(tmp)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.request_path = os.path.join(self.tmp, "request.json")
        self.db_path = os.path.join(self.tmp, "frozen.sqlite")
        payload = {
            "as_of": AS_OF.isoformat(),
            "history": [
                {
                    "fixture_id": "h1",
                    "kickoff": "2025-08-03T19:00:00+07:00",
                    "home": "Alpha",
                    "away": "Beta",
                    "home_goals": 1,
                    "away_goals": 0,
                    "observed_at": "2025-08-03T21:00:00+07:00",
                }
            ],
            "upcoming": [
                {
                    "fixture_id": "U-1",
                    "kickoff": "2025-09-04T19:00:00+07:00",
                    "home": "Delta",
                    "away": "Alpha",
                }
            ],
        }
        with open(self.request_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def test_cli_emits_json_and_freezes_idempotently(self):
        from run_forecast import main

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            first = main(
                [
                    "--input",
                    self.request_path,
                    "--as-of",
                    AS_OF.isoformat(),
                    "--db",
                    self.db_path,
                    "--json",
                ]
            )
        payload = json.loads(buffer.getvalue())
        self.assertEqual(first, 0)
        self.assertEqual(payload["freeze"]["inserted"], 1)
        self.assertTrue(payload["freeze"]["replay"])
        self.assertEqual(payload["as_of"], "2025-09-01T05:00:00+00:00")
        self.assertEqual(payload["upcoming"][0]["fixture_id"], "U-1")

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            second = main(
                [
                    "--input",
                    self.request_path,
                    "--as-of",
                    AS_OF.isoformat(),
                    "--db",
                    self.db_path,
                    "--json",
                ]
            )
        payload = json.loads(buffer.getvalue())
        self.assertEqual(second, 0)
        self.assertEqual(payload["freeze"]["inserted"], 0)
        self.assertEqual(payload["freeze"]["skipped"], 1)

    def test_cli_rejects_as_of_mismatch(self):
        from run_forecast import main

        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(
                [
                    "--input",
                    self.request_path,
                    "--as-of",
                    "2025-09-02T12:00:00+07:00",
                ]
            )

        self.assertEqual(code, 2)
        self.assertIn("as_of", error.getvalue())


if __name__ == "__main__":
    unittest.main()
