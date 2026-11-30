import os
import tempfile
import unittest
from pathlib import Path

from courtpitch.data import Fixture, FixtureError, load_fixtures

HEADER = "fixture_id,kickoff,home,away,home_goals,away_goals\n"


def write_csv(rows):
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(HEADER + "".join(row + "\n" for row in rows))
    return path


class LoadFixturesTest(unittest.TestCase):
    def tearDown(self):
        for path in getattr(self, "_paths", []):
            try:
                os.unlink(path)
            except OSError:
                pass

    def _csv(self, *rows):
        path = write_csv(rows)
        self._paths = getattr(self, "_paths", []) + [path]
        return path

    def test_loads_fixture_and_derives_result(self):
        path = self._csv(
            "m1,2025-08-01T19:00:00+07:00,Alpha,Beta,2,0",
        )

        fixtures = load_fixtures(path)

        self.assertEqual(len(fixtures), 1)
        fixture = fixtures[0]
        self.assertIsInstance(fixture, Fixture)
        self.assertEqual(fixture.fixture_id, "m1")
        self.assertEqual(fixture.home, "Alpha")
        self.assertEqual(fixture.away, "Beta")
        self.assertEqual(fixture.home_goals, 2)
        self.assertEqual(fixture.away_goals, 0)
        self.assertEqual(fixture.result, "H")
        self.assertAlmostEqual(fixture.kickoff.utcoffset().total_seconds(), 7 * 3600)

    def test_checked_in_synthetic_dataset_is_consistent(self):
        path = Path(__file__).resolve().parent.parent / "data" / "synthetic_fixtures.csv"

        fixtures = load_fixtures(str(path))

        self.assertEqual(len(fixtures), 30)
        kickoffs = [fixture.kickoff for fixture in fixtures]
        self.assertEqual(len(set(kickoffs)), 10)
        for kickoff in set(kickoffs):
            self.assertEqual(kickoffs.count(kickoff), 3)
        self.assertTrue(all(fixture.fixture_id.startswith("SYN-") for fixture in fixtures))

    def test_rejects_naive_kickoff(self):
        path = self._csv("m1,2025-08-01T19:00:00,Alpha,Beta,2,0")

        with self.assertRaisesRegex(FixtureError, "offset"):
            load_fixtures(path)

    def test_rejects_duplicate_fixture_id(self):
        path = self._csv(
            "m1,2025-08-01T19:00:00+07:00,Alpha,Beta,2,0",
            "m1,2025-08-02T19:00:00+07:00,Beta,Alpha,0,0",
        )

        with self.assertRaisesRegex(FixtureError, "duplicate"):
            load_fixtures(path)

    def test_rejects_team_playing_itself(self):
        path = self._csv("m1,2025-08-01T19:00:00+07:00,Alpha,Alpha,1,0")

        with self.assertRaisesRegex(FixtureError, "same team"):
            load_fixtures(path)

    def test_rejects_negative_goals(self):
        path = self._csv("m1,2025-08-01T19:00:00+07:00,Alpha,Beta,-1,0")

        with self.assertRaisesRegex(FixtureError, "home_goals.*>= 0"):
            load_fixtures(path)

    def test_rejects_blank_team_name(self):
        path = self._csv("m1,2025-08-01T19:00:00+07:00,Alpha,,1,0")

        with self.assertRaisesRegex(FixtureError, "home.*away"):
            load_fixtures(path)


if __name__ == "__main__":
    unittest.main()
