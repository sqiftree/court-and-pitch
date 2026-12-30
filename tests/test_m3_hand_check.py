"""Tests for the M3 hand-check script.

The script is a verification tool, so the tests guard the tool itself: it must
pass on the real allocator, fail loudly when the allocator drifts, and keep
failing under ``python -O`` where ``assert`` statements disappear.
"""

from __future__ import annotations

import ast
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "m3_hand_check.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import m3_hand_check as hand_check  # noqa: E402
from courtpitch.nba.rotation import (  # noqa: E402
    AllocationResult,
    OvertimeResult,
)


def _wrong_regulation(**overrides) -> AllocationResult:
    """A plausible allocation that breaks one hand-checked property."""
    minutes = {
        "s1": 40, "s2": 40, "s3": 0, "s4": 40, "s5": 30,
        "r1": 45, "r2": 15, "r3": 15,
        "b1": 5, "b2": 5, "b3": 5,
    }
    fields = {
        "team": "HOM",
        "minutes": minutes,
        "replacements": {"s3": "r1"},
        "unavailable": ("s3",),
    }
    fields.update(overrides)
    return AllocationResult(**fields)


class HappyPathTest(unittest.TestCase):
    def test_main_returns_zero_and_reports_the_baseline(self):
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = hand_check.main()

        self.assertEqual(code, 0)
        self.assertIn("240 total", buffer.getvalue())

    def test_expected_minutes_sum_to_a_full_regulation(self):
        expected = hand_check._expected_minutes()

        self.assertEqual(sum(expected.values()), 240)
        self.assertEqual(set(expected), {player.player_id for player in hand_check.ROSTER})


class GuardTest(unittest.TestCase):
    def test_require_raises_on_a_false_condition(self):
        with self.assertRaises(hand_check.HandCheckError):
            hand_check._require(False, "should fail")

    def test_require_is_silent_on_a_true_condition(self):
        hand_check._require(True, "should not fail")

    def test_wrong_regulation_total_fails_the_check(self):
        broken = _wrong_regulation(minutes={"s1": 239})
        with mock.patch.object(hand_check, "allocate_regulation", return_value=broken):
            with self.assertRaises(hand_check.HandCheckError) as caught:
                hand_check.main()

        self.assertIn("240", str(caught.exception))

    def test_wrong_replacement_fails_the_check(self):
        broken = _wrong_regulation(replacements={"s3": "r2"})
        with mock.patch.object(hand_check, "allocate_regulation", return_value=broken):
            with self.assertRaises(hand_check.HandCheckError):
                hand_check.main()

    def test_non_allocation_result_fails_the_check(self):
        with mock.patch.object(hand_check, "allocate_regulation", return_value=None):
            with self.assertRaises(hand_check.HandCheckError):
                hand_check.main()

    def test_short_overtime_fails_the_check(self):
        short = OvertimeResult(team="HOM", periods=2, minutes={"s1": 20})
        with mock.patch.object(hand_check, "allocate_overtime", return_value=short):
            with self.assertRaises(hand_check.HandCheckError):
                hand_check.main()

    def test_minutes_that_differ_from_the_hand_computation_fail(self):
        real = hand_check.allocate_regulation(hand_check.ROSTER, cutoff=hand_check.CUTOFF)
        shifted = dict(real.minutes)
        shifted["b1"] = shifted["b1"] + 1
        shifted["b2"] = shifted["b2"] - 1
        broken = _wrong_regulation(minutes=shifted, replacements=real.replacements)
        with mock.patch.object(hand_check, "allocate_regulation", return_value=broken):
            with self.assertRaises(hand_check.HandCheckError):
                hand_check.main()


class NoAssertTest(unittest.TestCase):
    def test_script_contains_no_assert_statements(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        asserts = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Assert)]

        self.assertEqual(
            asserts,
            [],
            f"assert at lines {asserts} vanishes under python -O; use _require instead",
        )


if __name__ == "__main__":
    unittest.main()
