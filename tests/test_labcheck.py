import unittest
from unittest.mock import patch
from courtpitch import labcheck


class LabCheckTests(unittest.TestCase):
    def test_same_day_is_never_used(self):
        rows = [("2025-01-01", "A", "B", 1, 0)] * 5
        today = [("2025-01-02", "A", "B", 2, 1)] * 2
        with patch.object(labcheck, "predict", return_value={"probabilities": (.5, .3, .2)}) as model:
            report = labcheck.evaluate(today + rows)
        self.assertEqual(report["played"], 2)
        self.assertAlmostEqual(report["loss"], 0.69314718)
        self.assertEqual(model.call_count, 2)
        for call in model.call_args_list:
            self.assertEqual(call.args[0], rows)

    def test_no_eligible_games(self):
        with self.assertRaises(ValueError):
            labcheck.evaluate([])
