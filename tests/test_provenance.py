"""Tests for linking frozen predictions to the schedule revision known at cutoff.

Written before ``ForecastStore.freeze(link_schedule=...)`` exists. Each test
must fail until the store resolves the revision through the schedule ledger.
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
from courtpitch.forecast import FixtureObservation, forecast_upcoming
from courtpitch.schedule import import_schedule, schedule_at
from courtpitch.store import ForecastStore, StoreError

TZ = timezone(timedelta(hours=7))
AS_OF = datetime(2025, 9, 1, 12, 0, tzinfo=TZ)
KICKOFF = datetime(2025, 9, 6, 19, 0, tzinfo=TZ)


def record(revision, seen, kickoff=KICKOFF, status="scheduled", fixture_id="u1"):
    return {
        "fixture_id": fixture_id,
        "revision": revision,
        "first_seen_at": seen.isoformat(),
        "status": status,
        "kickoff": None if kickoff is None else kickoff.isoformat(),
    }


def make_forecast(kickoff=KICKOFF, as_of=AS_OF):
    history = [
        FixtureObservation(
            Fixture("h1", datetime(2025, 8, 10, 19, 0, tzinfo=TZ), "Alpha", "Beta", 1, 0),
            observed_at=datetime(2025, 8, 10, 21, 0, tzinfo=TZ),
        )
    ]
    upcoming = [
        FixtureObservation(Fixture("u1", kickoff, "Alpha", "Gamma", 0, 0))
    ]
    return forecast_upcoming(history, upcoming, as_of)


class LinkCycleOneTest(unittest.TestCase):
    """The revision is the newest one the cutoff could see."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "frozen.sqlite")

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def _store(self):
        return ForecastStore(self.path)

    def test_real_forecast_cannot_link_to_synthetic_schedule(self):
        from dataclasses import replace

        forecast = replace(make_forecast(), mode="real")
        with self._store() as store:
            import_schedule(store.connection, [record(1, AS_OF)])
            with self.assertRaisesRegex(StoreError, "synthetic schedule"):
                store.freeze(forecast, frozen_at=AS_OF, link_schedule=True)
            self.assertEqual(store.freeze(forecast, frozen_at=AS_OF).inserted, 1)

    def test_links_the_revision_known_at_the_cutoff(self):
        original = datetime(2025, 9, 6, 19, 0, tzinfo=TZ)
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)
        records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), original),
            record(2, datetime(2025, 8, 29, 9, 0, tzinfo=TZ), moved),
        ]
        forecast = make_forecast(moved)

        with self._store() as store:
            import_schedule(store.connection, records)
            result = store.freeze(forecast, link_schedule=True)
            stored = store.load_prediction(forecast.items[0].prediction_id)

        self.assertEqual(result.schedule_revisions, {"u1": 2})
        self.assertEqual(stored["fixture_revision"], 2)

    def test_earlier_cutoff_links_the_earlier_revision(self):
        original = datetime(2025, 9, 6, 19, 0, tzinfo=TZ)
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)
        records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), original),
            record(2, datetime(2025, 8, 29, 9, 0, tzinfo=TZ), moved),
        ]
        forecast = make_forecast(original, as_of=datetime(2025, 8, 26, 12, 0, tzinfo=TZ))

        with self._store() as store:
            import_schedule(store.connection, records)
            store.freeze(forecast, link_schedule=True)
            stored = store.load_prediction(forecast.items[0].prediction_id)

        self.assertEqual(stored["fixture_revision"], 1)

    def test_revision_first_seen_after_cutoff_is_not_linked(self):
        original = datetime(2025, 9, 6, 19, 0, tzinfo=TZ)
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)
        records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), original),
            record(2, datetime(2025, 9, 3, 9, 0, tzinfo=TZ), moved),
        ]
        forecast = make_forecast(original)

        with self._store() as store:
            import_schedule(store.connection, records)
            store.freeze(forecast, link_schedule=True)
            stored = store.load_prediction(forecast.items[0].prediction_id)
            visible_later = schedule_at(store.connection, "u1", "2025-09-05T00:00:00+07:00")

        self.assertEqual(stored["fixture_revision"], 1)
        self.assertEqual(visible_later["revision"], 2)

    def test_without_a_ledger_the_link_stays_empty(self):
        forecast = make_forecast()

        with self._store() as store:
            store.freeze(forecast)
            stored = store.load_prediction(forecast.items[0].prediction_id)

        self.assertIsNone(stored["fixture_revision"])

    def test_opening_an_older_database_adds_the_link_column(self):
        forecast = make_forecast()
        legacy = sqlite3.connect(self.path)
        legacy.executescript(
            """
            CREATE TABLE forecast_runs (
                snapshot_hash TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                as_of TEXT NOT NULL,
                alpha REAL NOT NULL,
                window_value INTEGER,
                payload TEXT NOT NULL,
                frozen_at TEXT NOT NULL,
                replay INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE predictions (
                prediction_id TEXT PRIMARY KEY,
                snapshot_hash TEXT NOT NULL REFERENCES forecast_runs(snapshot_hash),
                fixture_id TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                home TEXT NOT NULL,
                away TEXT NOT NULL,
                probs TEXT NOT NULL,
                history_size INTEGER NOT NULL,
                frozen_at TEXT NOT NULL
            );
            INSERT INTO forecast_runs VALUES
                ('old-run', 'synthetic', '2025-08-01T05:00:00+00:00', 1.0, NULL, '{}',
                 '2025-08-02T05:00:00+00:00', 0);
            INSERT INTO predictions VALUES
                ('old-prediction', 'old-run', 'legacy', '2025-08-03T05:00:00+00:00',
                 'Alpha', 'Beta', '{}', 1, '2025-08-02T05:00:00+00:00');
            """
        )
        legacy.close()

        with self._store() as store:
            columns = {
                row["name"]
                for row in store.connection.execute("PRAGMA table_info(predictions)")
            }
            migrated = store.load_prediction("old-prediction")
            store.freeze(forecast)

        self.assertIn("fixture_revision", columns)
        self.assertIsNone(migrated["fixture_revision"])
        self.assertEqual(migrated["fixture_id"], "legacy")


class LinkCycleTwoTest(unittest.TestCase):
    """A schedule link is frozen with the prediction and cannot be revised later."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "frozen.sqlite")
        self.records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), KICKOFF),
        ]

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def test_unlinked_prediction_cannot_gain_a_link_later(self):
        forecast = make_forecast()

        with ForecastStore(self.path) as store:
            store.freeze(forecast)
            import_schedule(store.connection, self.records)
            with self.assertRaises(StoreError) as caught:
                store.freeze(forecast, link_schedule=True)

        self.assertIn("schedule link", str(caught.exception))

    def test_linked_prediction_cannot_drop_its_link(self):
        forecast = make_forecast()

        with ForecastStore(self.path) as store:
            import_schedule(store.connection, self.records)
            store.freeze(forecast, link_schedule=True)
            with self.assertRaises(StoreError) as caught:
                store.freeze(forecast)

        self.assertIn("schedule link", str(caught.exception))

    def test_a_second_linked_freeze_is_idempotent(self):
        forecast = make_forecast()

        with ForecastStore(self.path) as store:
            import_schedule(store.connection, self.records)
            first = store.freeze(forecast, link_schedule=True)
            second = store.freeze(forecast, link_schedule=True)

        self.assertEqual(first.inserted, 1)
        self.assertEqual(second.inserted, 0)
        self.assertEqual(second.skipped, 1)
        self.assertEqual(second.schedule_revisions, {"u1": 1})


class LinkGateTest(unittest.TestCase):
    """The link fails closed instead of freezing unverified provenance."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "frozen.sqlite")

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def _freeze_with(self, records):
        forecast = make_forecast()
        with ForecastStore(self.path) as store:
            if records is not None:
                import_schedule(store.connection, records)
            with self.assertRaises(StoreError) as caught:
                store.freeze(forecast, link_schedule=True)
            rows = store.connection.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
        return caught.exception, rows

    def test_linking_without_a_ledger_fails(self):
        error, rows = self._freeze_with(None)

        self.assertIn("schedule ledger", str(error))
        self.assertEqual(rows, 0)

    def test_fixture_missing_from_the_ledger_fails(self):
        error, rows = self._freeze_with([])

        self.assertIn("no schedule revision", str(error))
        self.assertEqual(rows, 0)

    def test_postponed_revision_fails(self):
        records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), KICKOFF),
            record(
                2,
                datetime(2025, 8, 29, 9, 0, tzinfo=TZ),
                None,
                status="postponed",
            ),
        ]
        error, rows = self._freeze_with(records)

        self.assertIn("without a confirmed kickoff", str(error))
        self.assertEqual(rows, 0)

    def test_moved_kickoff_fails(self):
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)
        records = [
            record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), moved),
        ]
        error, rows = self._freeze_with(records)

        self.assertIn("kicks off at", str(error))
        self.assertEqual(rows, 0)

    def test_a_failed_link_leaves_no_run_row(self):
        forecast = make_forecast()
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)

        with ForecastStore(self.path) as store:
            import_schedule(
                store.connection, [record(1, datetime(2025, 8, 25, 9, 0, tzinfo=TZ), moved)]
            )
            with self.assertRaises(StoreError):
                store.freeze(forecast, link_schedule=True)

        with ForecastStore(self.path) as store:
            self.assertIsNone(store.load_run(forecast.snapshot_hash))
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM predictions").fetchone()[0],
                0,
            )


class CliLinkTest(unittest.TestCase):
    """The CLI is the supported way to freeze predictions with a schedule link."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "frozen.sqlite")
        self.schedule = os.path.join(self.tmp, "schedule.json")
        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.input = os.path.join(self.root, "data", "synthetic_upcoming.json")

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.unlink(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def _write_schedule(self, records):
        with open(self.schedule, "w", encoding="utf-8") as handle:
            json.dump(records, handle)

    def _run(self, *extra):
        import run_forecast

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_forecast.main(
                ["--input", self.input, "--as-of", AS_OF.isoformat(), "--db", self.db, *extra]
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_links_each_upcoming_fixture_and_reports_it(self):
        self._write_schedule(
            [
                record(
                    1,
                    datetime(2025, 8, 25, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 6, 19, 0, tzinfo=TZ),
                    fixture_id="SYN-UP-U1",
                ),
                record(
                    1,
                    datetime(2025, 8, 26, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 7, 16, 30, tzinfo=TZ),
                    fixture_id="SYN-UP-U2",
                ),
            ]
        )

        code, out, err = self._run("--schedule", self.schedule, "--json")

        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(
            payload["freeze"]["schedule"]["revisions"],
            {"SYN-UP-U1": 1, "SYN-UP-U2": 1},
        )
        self.assertEqual(payload["freeze"]["schedule"]["imported"], 2)
        with ForecastStore(self.db) as store:
            for prediction_id in payload["freeze"]["prediction_ids"]:
                self.assertEqual(store.load_prediction(prediction_id)["fixture_revision"], 1)

    def test_cli_ignores_a_revision_first_seen_after_the_cutoff(self):
        moved = datetime(2025, 9, 6, 20, 30, tzinfo=TZ)
        self._write_schedule(
            [
                record(
                    1,
                    datetime(2025, 8, 25, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 6, 19, 0, tzinfo=TZ),
                    fixture_id="SYN-UP-U1",
                ),
                record(
                    2,
                    datetime(2025, 9, 3, 9, 0, tzinfo=TZ),
                    moved,
                    fixture_id="SYN-UP-U1",
                ),
                record(
                    1,
                    datetime(2025, 8, 26, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 7, 16, 30, tzinfo=TZ),
                    fixture_id="SYN-UP-U2",
                ),
            ]
        )

        code, out, err = self._run("--schedule", self.schedule, "--json")

        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["freeze"]["schedule"]["revisions"]["SYN-UP-U1"], 1)
        self.assertEqual(payload["freeze"]["schedule"]["imported"], 3)

    def test_corrected_schedule_can_retry_after_failed_freeze(self):
        with open(os.path.join(self.root, "data", "synthetic_schedule.json")) as feed:
            records = json.load(feed)
        self._write_schedule([dict(records[0], kickoff="2025-09-10T12:00:00Z"), *records[1:]])
        code, _, err = self._run("--schedule", self.schedule)
        self.assertEqual(code, 2)
        self.assertIn("kicks off at", err)

        self._write_schedule(records)
        code, out, err = self._run("--schedule", self.schedule, "--json")
        self.assertEqual(code, 0, err)
        result = json.loads(out)["freeze"]
        self.assertEqual(result["schedule"]["imported"], len(records))
        self.assertEqual(result["inserted"], 2)

    def test_cli_schedule_requires_a_database(self):
        import run_forecast

        self._write_schedule([])
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = run_forecast.main(
                ["--input", self.input, "--as-of", AS_OF.isoformat(), "--schedule", self.schedule]
            )

        self.assertEqual(code, 2)
        self.assertIn("--schedule requires --db", stderr.getvalue())

    def test_cli_without_schedule_keeps_the_legacy_payload(self):
        code, out, err = self._run("--json")

        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertNotIn("schedule", payload["freeze"])
        self.assertEqual(payload["freeze"]["inserted"], 2)

    def test_shipped_schedule_file_links_every_upcoming_fixture(self):
        code, out, err = self._run(
            "--schedule", os.path.join(self.root, "data", "synthetic_schedule.json"), "--json"
        )

        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        # The shipped feed also carries a later revision for SYN-UP-U1 that was
        # first seen after the cutoff, so the link must stay on revision 1.
        self.assertEqual(
            payload["freeze"]["schedule"]["revisions"],
            {"SYN-UP-U1": 1, "SYN-UP-U2": 1},
        )

    def test_cli_second_linked_run_is_idempotent(self):
        self._write_schedule(
            [
                record(
                    1,
                    datetime(2025, 8, 25, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 6, 19, 0, tzinfo=TZ),
                    fixture_id="SYN-UP-U1",
                ),
                record(
                    1,
                    datetime(2025, 8, 26, 9, 0, tzinfo=TZ),
                    datetime(2025, 9, 7, 16, 30, tzinfo=TZ),
                    fixture_id="SYN-UP-U2",
                ),
            ]
        )

        first = self._run("--schedule", self.schedule, "--json")
        second = self._run("--schedule", self.schedule, "--json")

        self.assertEqual(first[0], 0, first[2])
        self.assertEqual(second[0], 0, second[2])
        self.assertEqual(json.loads(second[1])["freeze"]["inserted"], 0)
        self.assertEqual(json.loads(second[1])["freeze"]["skipped"], 2)


if __name__ == "__main__":
    unittest.main()
