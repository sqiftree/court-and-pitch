"""Unit and acceptance tests for the synthetic 1X2 parlay slip builder.

Covers the M4 first release Build and Review rules:
- distinct pre-match football 1X2 fixtures
- single vs accumulator state transitions
- double-tap idempotence, same-fixture replacement, and removal
- separation of forecast probabilities and synthetic decimal quotes
- exact combined quote calculation (2.00 * 1.50 = 3.00) with unknown joint
  win probability when no dependence model is supplied
- missing quote handling (selection stays visible, combined quote omitted)
- adversarial quote and selection validation
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.parlay import (
    ParlayError,
    ParlaySlip,
    SyntheticQuote,
    build_fixture_options,
    load_synthetic_quotes,
)

ROOT = Path(__file__).resolve().parents[1]
UPCOMING_PATH = ROOT / "data" / "synthetic_upcoming.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"


def _load_sample_options():
    request = load_forecast_request(UPCOMING_PATH, as_of=AS_OF)
    forecast = forecast_upcoming(
        request.history,
        request.upcoming,
        AS_OF,
        alpha=request.alpha,
        window=request.window,
        mode=request.mode,
    )
    quotes = load_synthetic_quotes(QUOTES_PATH)
    return build_fixture_options(forecast, quotes)


class ParlaySlipAcceptanceTest(unittest.TestCase):
    def test_sample_options_contain_two_distinct_fixtures_with_forecast_probs(self) -> None:
        options = _load_sample_options()
        self.assertEqual(len(options), 2)
        self.assertEqual([item.fixture_id for item in options], ["SYN-UP-U1", "SYN-UP-U2"])

        first, second = options
        self.assertEqual((first.home, first.away), ("Alpha", "Gamma"))
        self.assertEqual((second.home, second.away), ("Beta", "Delta"))
        self.assertAlmostEqual(first.probs["H"], 0.375, places=12)
        self.assertAlmostEqual(first.probs["D"], 0.25, places=12)
        self.assertAlmostEqual(first.probs["A"], 0.375, places=12)
        self.assertEqual(first.quotes["H"].decimal_quote, Decimal("2.00"))
        self.assertEqual(second.quotes["A"].decimal_quote, Decimal("1.50"))
        self.assertTrue(first.quotes["H"].synthetic)
        self.assertTrue(second.quotes["A"].synthetic)

    def test_prd_acceptance_two_fixtures_combined_quote_and_unknown_joint_prob(self) -> None:
        options = _load_sample_options()
        alpha_gamma, beta_delta = options

        slip = ParlaySlip()
        self.assertEqual(slip.leg_count, 0)
        self.assertEqual(slip.slip_type, "empty")
        self.assertIsNone(slip.review().combined_decimal_quote)

        first_action = slip.select(alpha_gamma, "H")
        self.assertEqual(first_action, "added")
        self.assertEqual(slip.leg_count, 1)
        self.assertEqual(slip.slip_type, "single")

        single_review = slip.review()
        self.assertEqual(single_review.combined_decimal_quote, Decimal("2.00"))
        self.assertEqual(single_review.joint_probability_status, "single_marginal")
        self.assertAlmostEqual(single_review.joint_probability, 0.375, places=12)

        second_action = slip.select(beta_delta, "A")
        self.assertEqual(second_action, "added")
        self.assertEqual(slip.leg_count, 2)
        self.assertEqual(slip.slip_type, "accumulator")

        review = slip.review()
        self.assertEqual(review.leg_count, 2)
        self.assertEqual(review.slip_type, "accumulator")
        self.assertEqual(review.combined_decimal_quote, Decimal("3.00"))
        self.assertIsNone(review.joint_probability)
        self.assertEqual(review.joint_probability_status, "not_estimable")

        # Frechet bounds for p1 = 0.375, p2 = 0.375: [max(0, 0.75 - 1), 0.375] = [0.0, 0.375].
        self.assertEqual(review.joint_probability_bounds, (0.0, 0.375))
        self.assertEqual(review.legs[0].pick_label, "Alpha win")
        self.assertEqual(review.legs[1].pick_label, "Delta win")
        self.assertEqual(review.legs[0].market, "1X2")
        self.assertEqual(review.legs[1].market, "1X2")

    def test_double_tap_same_pick_does_not_duplicate_leg(self) -> None:
        options = _load_sample_options()
        alpha_gamma = options[0]

        slip = ParlaySlip()
        self.assertEqual(slip.select(alpha_gamma, "H"), "added")
        self.assertEqual(slip.select(alpha_gamma, "H"), "unchanged")
        self.assertEqual(slip.leg_count, 1)
        self.assertEqual(slip.review().combined_decimal_quote, Decimal("2.00"))

    def test_different_pick_on_same_fixture_replaces_in_place(self) -> None:
        options = _load_sample_options()
        alpha_gamma, beta_delta = options

        slip = ParlaySlip()
        slip.select(alpha_gamma, "H")
        slip.select(beta_delta, "A")

        action = slip.select(alpha_gamma, "D")
        self.assertEqual(action, "replaced")
        self.assertEqual(slip.leg_count, 2)
        self.assertEqual([leg.fixture_id for leg in slip.legs], ["SYN-UP-U1", "SYN-UP-U2"])
        self.assertEqual(slip.legs[0].outcome, "D")
        self.assertEqual(slip.legs[0].pick_label, "Draw")
        self.assertAlmostEqual(slip.legs[0].model_probability, 0.25, places=12)

        expected_quote = alpha_gamma.quotes["D"].decimal_quote * beta_delta.quotes["A"].decimal_quote
        self.assertEqual(slip.review().combined_decimal_quote, expected_quote)

    def test_remove_leg_updates_count_type_and_quote(self) -> None:
        options = _load_sample_options()
        alpha_gamma, beta_delta = options

        slip = ParlaySlip()
        slip.select(alpha_gamma, "H")
        slip.select(beta_delta, "A")

        self.assertTrue(slip.remove("SYN-UP-U1"))
        self.assertEqual(slip.leg_count, 1)
        self.assertEqual(slip.slip_type, "single")
        self.assertEqual(slip.review().combined_decimal_quote, Decimal("1.50"))
        self.assertFalse(slip.remove("SYN-UP-U1"))

        self.assertTrue(slip.remove("SYN-UP-U2"))
        self.assertEqual(slip.leg_count, 0)
        self.assertEqual(slip.slip_type, "empty")
        self.assertIsNone(slip.review().combined_decimal_quote)

    def test_missing_quote_omits_combined_quote_but_keeps_selection(self) -> None:
        request = load_forecast_request(UPCOMING_PATH, as_of=AS_OF)
        forecast = forecast_upcoming(
            request.history,
            request.upcoming,
            AS_OF,
            alpha=request.alpha,
            window=request.window,
            mode=request.mode,
        )
        quotes = load_synthetic_quotes(QUOTES_PATH)
        # Drop the quote for Beta vs Delta away win to simulate a missing quote.
        quotes["SYN-UP-U2"]["A"] = SyntheticQuote(
            fixture_id="SYN-UP-U2",
            outcome="A",
            decimal_quote=None,
            source="synthetic-sample",
            observed_at="2025-09-01T04:55:00+00:00",
            market_rule="Football 1X2 normal time plus injury time",
            synthetic=True,
        )
        options = build_fixture_options(forecast, quotes)

        slip = ParlaySlip()
        slip.select(options[0], "H")
        slip.select(options[1], "A")

        review = slip.review()
        self.assertEqual(review.leg_count, 2)
        self.assertIsNone(review.combined_decimal_quote)
        self.assertEqual(review.missing_quote_fixtures, ("SYN-UP-U2",))
        self.assertAlmostEqual(review.legs[1].model_probability, 0.375, places=12)

    def test_review_payload_separates_quotes_and_probabilities(self) -> None:
        options = _load_sample_options()
        slip = ParlaySlip()
        slip.select(options[0], "H")
        slip.select(options[1], "A")

        payload = slip.review().to_payload()
        self.assertTrue(payload["synthetic_only"])
        self.assertEqual(payload["slip_type"], "accumulator")
        self.assertEqual(payload["leg_count"], 2)
        self.assertEqual(payload["combined_decimal_quote"], "3.00")
        self.assertIsNone(payload["joint_probability"])
        self.assertEqual(payload["joint_probability_status"], "not_estimable")
        self.assertEqual(payload["joint_probability_bounds"], [0.0, 0.375])
        self.assertEqual(len(payload["legs"]), 2)
        self.assertEqual(payload["legs"][0]["quote"]["source"], "synthetic-sample")
        self.assertEqual(payload["legs"][0]["quote"]["decimal_quote"], "2.00")
        self.assertTrue(payload["legs"][0]["quote"]["synthetic"])

    def test_invalid_outcome_raises_parlay_error(self) -> None:
        options = _load_sample_options()
        slip = ParlaySlip()
        with self.assertRaises(ParlayError):
            slip.select(options[0], "X")

    def test_quote_validation_rejects_bad_values(self) -> None:
        bad_payloads = [
            # Non-synthetic quote
            {
                "source": "live-book",
                "observed_at": "2025-09-01T11:55:00+07:00",
                "market_rule": "Football 1X2 normal time plus injury time",
                "synthetic": False,
                "fixtures": [{"fixture_id": "SYN-UP-U1", "quotes": {"H": "2.00"}}],
            },
            # Quote <= 1.0
            {
                "source": "synthetic-sample",
                "observed_at": "2025-09-01T11:55:00+07:00",
                "market_rule": "Football 1X2 normal time plus injury time",
                "synthetic": True,
                "fixtures": [{"fixture_id": "SYN-UP-U1", "quotes": {"H": "1.00"}}],
            },
            # Naive observed_at without timezone offset
            {
                "source": "synthetic-sample",
                "observed_at": "2025-09-01T11:55:00",
                "market_rule": "Football 1X2 normal time plus injury time",
                "synthetic": True,
                "fixtures": [{"fixture_id": "SYN-UP-U1", "quotes": {"H": "2.00"}}],
            },
            # Unknown outcome key
            {
                "source": "synthetic-sample",
                "observed_at": "2025-09-01T11:55:00+07:00",
                "market_rule": "Football 1X2 normal time plus injury time",
                "synthetic": True,
                "fixtures": [{"fixture_id": "SYN-UP-U1", "quotes": {"HOME": "2.00"}}],
            },
            # Missing market_rule
            {
                "source": "synthetic-sample",
                "observed_at": "2025-09-01T11:55:00+07:00",
                "market_rule": "",
                "synthetic": True,
                "fixtures": [{"fixture_id": "SYN-UP-U1", "quotes": {"H": "2.00"}}],
            },
        ]
        for idx, body in enumerate(bad_payloads):
            with self.subTest(case=idx):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "quotes.json"
                    path.write_text(json.dumps(body), encoding="utf-8")
                    with self.assertRaises(ParlayError):
                        load_synthetic_quotes(path)

    def test_non_finite_quote_is_rejected(self) -> None:
        with self.assertRaises(ParlayError):
            SyntheticQuote(
                fixture_id="SYN-UP-U1",
                outcome="H",
                decimal_quote=Decimal("NaN"),
                source="synthetic-sample",
                observed_at="2025-09-01T04:55:00+00:00",
                market_rule="Football 1X2 normal time plus injury time",
                synthetic=True,
            )


if __name__ == "__main__":
    unittest.main()
