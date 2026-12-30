"""Tests for M3 NBA rotation allocation: the 240-minute constraint, overtime
as a separate process, no double-allocated replacements, and leakage gates."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from unittest import mock

from courtpitch.nba import rotation
from courtpitch.nba.rotation import (
    MINUTES_PER_TEAM,
    ROTATION_STATUSES,
    RotationConstraintError,
    RotationError,
    RotationPlayer,
    TemporalLeakageError,
    allocate_overtime,
    allocate_regulation,
    chance_of_playing,
    run_negative_controls,
    with_substitution,
)

CUTOFF = datetime(2026, 1, 10, 18, 0)


def _roster() -> list[RotationPlayer]:
    return [
        RotationPlayer("s1", "HOM", "starter"),
        RotationPlayer("s2", "HOM", "starter"),
        RotationPlayer("s3", "HOM", "starter"),
        RotationPlayer("s4", "HOM", "starter"),
        RotationPlayer("s5", "HOM", "starter"),
        RotationPlayer("r1", "HOM", "rotation"),
        RotationPlayer("r2", "HOM", "rotation"),
        RotationPlayer("r3", "HOM", "rotation"),
        RotationPlayer("b1", "HOM", "bench"),
        RotationPlayer("b2", "HOM", "bench"),
        RotationPlayer("b3", "HOM", "bench"),
    ]


class RegulationMinutesTest(unittest.TestCase):
    def test_minutes_sum_to_240(self):
        result = allocate_regulation(_roster(), cutoff=CUTOFF)
        self.assertEqual(result.total, MINUTES_PER_TEAM)
        self.assertEqual(sum(result.minutes.values()), 240)
        self.assertTrue(all(m >= 0 for m in result.minutes.values()))

    def test_starter_gets_more_than_bench(self):
        result = allocate_regulation(_roster(), cutoff=CUTOFF)
        self.assertGreater(result.minutes["s1"], result.minutes["b1"])

    def test_team_required_when_roster_spans_two_teams(self):
        road = [RotationPlayer(f"x{i}", "AWY", "starter" if i < 5 else "bench") for i in range(6)]
        rows = _roster() + road
        with self.assertRaises(RotationConstraintError):
            allocate_regulation(rows, cutoff=CUTOFF)
        result = allocate_regulation(rows, cutoff=CUTOFF, team="AWY")
        self.assertEqual(result.total, 240)
        self.assertTrue(all(pid.startswith("x") for pid in result.minutes))

    def test_deterministic(self):
        first = allocate_regulation(_roster(), cutoff=CUTOFF)
        second = allocate_regulation(list(reversed(_roster())), cutoff=CUTOFF)
        self.assertEqual(first.minutes, second.minutes)

    def test_unknown_status_is_not_out(self):
        roster = _roster()
        roster[0] = replace(roster[0], status="unknown")
        result = allocate_regulation(roster, cutoff=CUTOFF)
        self.assertGreater(result.minutes["s1"], 0)
        self.assertNotIn("s1", result.unavailable)
        self.assertGreater(chance_of_playing("unknown"), 0.0)
        self.assertEqual(chance_of_playing("confirmed_out"), 0.0)
        self.assertEqual(set(ROTATION_STATUSES), {"available", "uncertain", "confirmed_out", "unknown"})

    def test_confirmed_out_gets_zero_minutes(self):
        roster = _roster()
        roster[0] = replace(roster[0], status="confirmed_out")
        result = allocate_regulation(roster, cutoff=CUTOFF)
        self.assertEqual(result.minutes["s1"], 0)
        self.assertIn("s1", result.unavailable)
        self.assertIn("s1", result.replacements)
        self.assertEqual(result.total, 240)

    def test_two_absences_do_not_double_allocate(self):
        roster = _roster()
        roster[0] = replace(roster[0], status="confirmed_out")
        roster[1] = replace(roster[1], status="confirmed_out")
        result = allocate_regulation(roster, cutoff=CUTOFF)
        self.assertEqual(result.total, 240)
        self.assertEqual(len(result.replacements), 2)
        replacements = list(result.replacements.values())
        self.assertEqual(len(set(replacements)), 2)
        self.assertNotIn("s1", replacements)
        self.assertNotIn("s2", replacements)
        self.assertEqual(result.minutes["s1"], 0)
        self.assertEqual(result.minutes["s2"], 0)
        for pid in replacements:
            self.assertGreater(result.minutes[pid], 0)

    def test_too_few_eligible_players_raises(self):
        roster = [
            RotationPlayer("p1", "HOM", "starter", status="confirmed_out"),
            RotationPlayer("p2", "HOM", "starter", status="confirmed_out"),
            RotationPlayer("p3", "HOM", "starter", status="confirmed_out"),
            RotationPlayer("p4", "HOM", "rotation"),
            RotationPlayer("p5", "HOM", "rotation"),
            RotationPlayer("p6", "HOM", "rotation"),
            RotationPlayer("p7", "HOM", "rotation"),
        ]
        with self.assertRaises(RotationConstraintError):
            allocate_regulation(roster, cutoff=CUTOFF)


class OvertimeTest(unittest.TestCase):
    def test_overtime_is_separate_process(self):
        regulation = allocate_regulation(_roster(), cutoff=CUTOFF)
        overtime = allocate_overtime(_roster(), cutoff=CUTOFF, periods=1)
        self.assertEqual(regulation.total, 240)
        self.assertEqual(overtime.total, 5 * 5)
        self.assertEqual(len(overtime.minutes), 5)
        self.assertTrue(set(overtime.minutes).issubset(set(regulation.minutes)))
        again = allocate_regulation(_roster(), cutoff=CUTOFF)
        self.assertEqual(regulation.minutes, again.minutes)

    def test_overtime_scales_with_periods(self):
        one = allocate_overtime(_roster(), cutoff=CUTOFF, periods=1)
        two = allocate_overtime(_roster(), cutoff=CUTOFF, periods=2)
        for pid, minutes in two.minutes.items():
            self.assertEqual(minutes, 2 * one.minutes[pid])
        self.assertEqual(two.total, 50)

    def test_overtime_zero_periods_raises(self):
        with self.assertRaises(RotationConstraintError):
            allocate_overtime(_roster(), cutoff=CUTOFF, periods=0)

    def test_overtime_skips_confirmed_out(self):
        roster = _roster()
        roster[0] = replace(roster[0], status="confirmed_out")
        overtime = allocate_overtime(roster, cutoff=CUTOFF, periods=1)
        self.assertNotIn("s1", overtime.minutes)


class SubstitutionTest(unittest.TestCase):
    def test_substitution_preserves_total(self):
        result = allocate_regulation(_roster(), cutoff=CUTOFF)
        swapped = with_substitution(result, "s1", "b2")
        self.assertEqual(swapped.total, 240)
        self.assertEqual(swapped.minutes["s1"], result.minutes["b2"])
        self.assertEqual(swapped.minutes["b2"], result.minutes["s1"])

    def test_substitution_rejects_confirmed_out_incoming(self):
        roster = _roster()
        roster[-1] = replace(roster[-1], status="confirmed_out")
        result = allocate_regulation(roster, cutoff=CUTOFF)
        with self.assertRaises(RotationConstraintError):
            with_substitution(result, "s1", "b3")

    def test_substitution_rejects_self_swap(self):
        result = allocate_regulation(_roster(), cutoff=CUTOFF)
        with self.assertRaises(RotationConstraintError):
            with_substitution(result, "s1", "s1")


class LeakageGateTest(unittest.TestCase):
    def test_status_published_after_cutoff_is_rejected(self):
        roster = _roster()
        roster[0] = replace(roster[0], published_at=CUTOFF + timedelta(minutes=1))
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_first_seen_after_cutoff_is_rejected(self):
        roster = _roster()
        roster[1] = replace(roster[1], first_seen_at=CUTOFF + timedelta(minutes=2))
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_starter_xi_after_cutoff_is_rejected(self):
        roster = _roster()
        roster[2] = replace(roster[2], starter_announced_at=CUTOFF + timedelta(minutes=1))
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_actual_minutes_after_cutoff_is_rejected(self):
        roster = _roster()
        roster[3] = replace(
            roster[3],
            actual_minutes=31,
            observed_at=CUTOFF + timedelta(hours=1),
        )
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_actual_minutes_without_timestamp_is_rejected(self):
        roster = _roster()
        roster[3] = replace(roster[3], actual_minutes=31)
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_unverified_timestamp_is_rejected(self):
        roster = _roster()
        roster[4] = replace(roster[4], timestamp_verified=False)
        with self.assertRaises(TemporalLeakageError):
            allocate_regulation(roster, cutoff=CUTOFF)

    def test_observed_before_cutoff_is_allowed(self):
        roster = _roster()
        roster[3] = replace(
            roster[3],
            actual_minutes=0,
            observed_at=CUTOFF - timedelta(hours=3),
        )
        result = allocate_regulation(roster, cutoff=CUTOFF)
        self.assertEqual(result.total, 240)


class NegativeControlsTest(unittest.TestCase):
    def test_all_negative_controls_rejected(self):
        checks = run_negative_controls()
        self.assertEqual(len(checks), 7)
        for check in checks:
            self.assertTrue(check["rejected"], check)

    def test_a_baseline_that_cannot_allocate_stops_the_run(self):
        # Seven rejections prove nothing if the clean roster is rejected too.
        with mock.patch.object(
            rotation,
            "allocate_regulation",
            side_effect=RotationConstraintError("baseline roster rejected"),
        ):
            with self.assertRaisesRegex(
                RotationError, "negative-control baseline does not allocate"
            ):
                run_negative_controls()


if __name__ == "__main__":
    unittest.main()
