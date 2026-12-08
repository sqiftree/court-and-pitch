import unittest

from courtpitch.baseline import probabilities


class PriorTests(unittest.TestCase):
    def test_nonfinite_prior_rejected(self):
        for alpha in (float('nan'), float('inf')):
            with self.subTest(alpha=alpha), self.assertRaises(ValueError):
                probabilities({}, alpha)
