"""Regression tests for exact synthetic quote arithmetic and client parity.

A quote may be stored with more than two decimals (for example ``1.235``). The
page shows it rounded half-up to two decimals (``1.24``), but the combined
accumulator quote must be the product of the exact stored quotes, rounded once
at the end. Multiplying the rounded display values instead inflated
``1.235 * 1.235`` from ``1.53`` to ``1.54``.

These tests
- pin the payload contract: ``decimal_quote`` stays a two-decimal display
  string while ``decimal_quote_exact`` carries the exact stored value, and
- run the JavaScript that ships in ``index.html`` under Node.js, comparing
  every reachable two-leg combination against ``ParlaySlip.review()``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.parlay import (
    OUTCOMES,
    ParlaySlip,
    SyntheticQuote,
    build_fixture_options,
    load_synthetic_quotes,
)

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "build_slip_demo.py"
UPCOMING_PATH = ROOT / "data" / "synthetic_upcoming.json"
QUOTES_PATH = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
NODE = shutil.which("node")

THREE_DECIMAL_QUOTES = {
    "source": "synthetic-sample",
    "observed_at": "2025-09-01T11:55:00+07:00",
    "market": "1X2",
    "market_rule": "Football 1X2 normal time plus injury time",
    "synthetic": True,
    "fixtures": [
        {
            "fixture_id": "SYN-UP-U1",
            "quotes": {"H": "1.235", "D": "2.475", "A": "3.335"},
        },
        {
            "fixture_id": "SYN-UP-U2",
            "quotes": {"H": "1.235", "D": "2.555", "A": "4.065"},
        },
    ],
}

CLIENT_DRIVER = """
const fs = require("fs");
const math = require(process.argv[2]);
const legSets = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const results = legSets.map(function (legs) {
  const summary = math.computeCombinedQuote(legs);
  return { value: summary.value, missing: summary.missing };
});
process.stdout.write(JSON.stringify(results));
"""


def build_page(output_dir: Path, quotes_path: Path | None = None) -> str:
    command = [sys.executable, str(BUILDER), "--output-dir", str(output_dir)]
    if quotes_path is not None:
        command.extend(["--quotes", str(quotes_path)])
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    return (output_dir / "index.html").read_text(encoding="utf-8")


def embedded_slip_data(html: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="slip-data">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("slip-data JSON block is missing")
    return json.loads(match.group(1))


def inline_client_script(html: str) -> str:
    blocks = re.findall(r"<script>\n(.*?)</script>", html, re.DOTALL)
    if not blocks:
        raise AssertionError("inline client script is missing")
    return blocks[-1]


def expected_combinations(
    quotes_path: Path,
) -> list[tuple[str, tuple[str, ...], list[dict], str | None]]:
    """Return (label, fixture_ids, client legs, Python review quote) per case."""

    request = load_forecast_request(UPCOMING_PATH, as_of=AS_OF)
    forecast = forecast_upcoming(
        request.history,
        request.upcoming,
        AS_OF,
        alpha=request.alpha,
        window=request.window,
        mode=request.mode,
    )
    options = build_fixture_options(forecast, load_synthetic_quotes(quotes_path))
    by_id = {option.fixture_id: option for option in options}
    first, second = options[0].fixture_id, options[1].fixture_id

    cases = []
    for outcome_a in OUTCOMES:
        for outcome_b in OUTCOMES:
            slip = ParlaySlip()
            slip.select(by_id[first], outcome_a)
            slip.select(by_id[second], outcome_b)
            legs = [
                {"fixture_id": first, "quote": by_id[first].quotes[outcome_a].to_payload()},
                {"fixture_id": second, "quote": by_id[second].quotes[outcome_b].to_payload()},
            ]
            cases.append(
                (
                    f"{first}.{outcome_a}+{second}.{outcome_b}",
                    (first, second),
                    legs,
                    slip.review().to_payload()["combined_decimal_quote"],
                )
            )
    return cases


@unittest.skipUnless(NODE, "Node.js is required to execute the shipped client script")
class ClientParityTest(unittest.TestCase):
    def run_client(self, html: str, cases) -> list[dict]:
        client_js = inline_client_script(html)
        self.assertIn("computeCombinedQuote", client_js)
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "client.js").write_text(client_js, encoding="utf-8")
            (work / "driver.js").write_text(CLIENT_DRIVER, encoding="utf-8")
            (work / "legs.json").write_text(
                json.dumps([case[2] for case in cases]), encoding="utf-8"
            )
            result = subprocess.run(
                [
                    NODE,
                    str(work / "driver.js"),
                    str(work / "client.js"),
                    str(work / "legs.json"),
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_three_decimal_quotes_match_python_review(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            quotes_path = work / "quotes_three_decimals.json"
            quotes_path.write_text(json.dumps(THREE_DECIMAL_QUOTES), encoding="utf-8")
            html = build_page(work / "slip", quotes_path)
            cases = expected_combinations(quotes_path)
            results = self.run_client(html, cases)

        self.assertEqual(len(results), len(cases))
        for (label, _fixtures, _legs, expected), actual in zip(cases, results):
            self.assertEqual(actual["value"], expected, label)
            self.assertEqual(actual["missing"], [], label)

        by_label = {
            label: expected for label, _fixtures, _legs, expected in cases
        }
        self.assertEqual(by_label["SYN-UP-U1.H+SYN-UP-U2.H"], "1.53")

    def test_three_decimal_display_stays_rounded_but_arithmetic_is_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            quotes_path = work / "quotes_three_decimals.json"
            quotes_path.write_text(json.dumps(THREE_DECIMAL_QUOTES), encoding="utf-8")
            html = build_page(work / "slip", quotes_path)
            data = embedded_slip_data(html)

        first = next(
            item for item in data["fixtures"] if item["fixture_id"] == "SYN-UP-U1"
        )
        self.assertEqual(first["quotes"]["H"]["decimal_quote"], "1.24")
        self.assertEqual(first["quotes"]["H"]["decimal_quote_exact"], "1.235")
        # Multiplying the two displayed legs gives 1.5376, which rounds to 1.54.
        self.assertEqual(Decimal("1.24") * Decimal("1.24"), Decimal("1.5376"))

    def test_sample_quotes_match_python_review(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            html = build_page(work / "slip")
            cases = expected_combinations(QUOTES_PATH)
            results = self.run_client(html, cases)

        for (label, _fixtures, _legs, expected), actual in zip(cases, results):
            self.assertEqual(actual["value"], expected, label)
        combined = {
            label: expected for label, _fixtures, _legs, expected in cases
        }
        self.assertEqual(combined["SYN-UP-U1.H+SYN-UP-U2.A"], "3.00")

    def test_missing_quote_omits_combined_quote_in_client(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            html = build_page(work / "slip")
            legs = [
                {
                    "fixture_id": "SYN-UP-U1",
                    "quote": {
                        "decimal_quote": "2.00",
                        "decimal_quote_exact": "2.00",
                    },
                },
                {"fixture_id": "SYN-UP-U2", "quote": None},
            ]
            results = self.run_client(html, [("missing", (), legs, None)])

        self.assertEqual(
            results[0],
            {"value": None, "missing": ["SYN-UP-U2"]},
        )


class ExactQuotePayloadTest(unittest.TestCase):
    def make_quote(self, value: str | None) -> SyntheticQuote:
        return SyntheticQuote(
            fixture_id="SYN-UP-U1",
            outcome="H",
            decimal_quote=value,
            source="synthetic-sample",
            observed_at="2025-09-01T11:55:00+07:00",
            market_rule="Football 1X2 normal time plus injury time",
        )

    def test_payload_keeps_two_decimal_display_and_exposes_exact_quote(self) -> None:
        payload = self.make_quote("1.235").to_payload()
        self.assertEqual(payload["decimal_quote"], "1.24")
        self.assertEqual(payload["decimal_quote_exact"], "1.235")

    def test_exact_quote_is_plain_decimal_without_exponent(self) -> None:
        payload = self.make_quote("2.00").to_payload()
        self.assertEqual(payload["decimal_quote"], "2.00")
        self.assertEqual(payload["decimal_quote_exact"], "2.00")
        self.assertEqual(Decimal(payload["decimal_quote_exact"]), Decimal("2.00"))

    def test_missing_quote_has_null_exact_value(self) -> None:
        payload = self.make_quote(None).to_payload()
        self.assertIsNone(payload["decimal_quote"])
        self.assertIsNone(payload["decimal_quote_exact"])


if __name__ == "__main__":
    unittest.main()
