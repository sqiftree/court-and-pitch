import sqlite3
import unittest

from courtpitch.schedule import import_schedule, schedule_at


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.first = dict(fixture_id="demo-1", revision=1, status="scheduled",
                          first_seen_at="2025-02-01T01:00:00+01:00",
                          kickoff="2025-02-03T12:00:00Z")
        self.delay = dict(self.first, revision=2, status="postponed", kickoff=None,
                          first_seen_at="2025-02-02T00:00:00Z")

    def test_postponement_only_visible_from_observation_time(self):
        self.assertEqual(import_schedule(self.db, [self.delay, self.first]), 2)
        self.assertEqual(import_schedule(self.db, [self.first]), 0)
        def lookup(cutoff):
            return schedule_at(self.db, "demo-1", cutoff)
        self.assertIsNone(lookup("2025-01-31T23:59:59Z"))
        self.assertEqual(lookup("2025-02-01T00:00:00Z")["revision"], 1)
        self.assertIsNone(lookup("2025-02-02T00:00:00Z")["kickoff"])

    def test_conflict_rolls_back_batch(self):
        import_schedule(self.db, [self.first])
        with self.assertRaisesRegex(ValueError, "conflict"):
            import_schedule(self.db, [self.delay, dict(self.first, kickoff=self.delay["first_seen_at"])])
        self.assertEqual(schedule_at(self.db, "demo-1", self.delay["first_seen_at"])["revision"], 1)

    def test_invalid_revision_rejected(self):
        for changes in [dict(revision=True), dict(status="played"), dict(kickoff=None),
                        dict(first_seen_at="2025-02-01"), dict(fixture_id="")]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                import_schedule(self.db, [dict(self.first, **changes)])
