"""Acceptance tests for the synthetic two-fixture parlay slip HTML builder.

The builder calls the real forecast CLI, reads both frozen predictions back
from SQLite, validates synthetic sample quotes, and writes one self-contained
index.html with no external assets or database files.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "build_slip_demo.py"
SMOKE = ROOT / "tools" / "smoke_preview.py"
INPUT = ROOT / "data" / "synthetic_upcoming.json"
AS_OF = "2025-09-01T12:00:00+07:00"
MARKER = "courtpitch-synthetic-parlay-slip"


def run_build(output_dir: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(BUILDER),
            "--output-dir",
            str(output_dir),
            *extra,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def embedded_slip_data(html: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="slip-data">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("slip-data JSON block is missing")
    return json.loads(match.group(1))


class BuildSlipDemoTest(unittest.TestCase):
    def build(self, output_dir: Path, *extra: str) -> str:
        result = run_build(output_dir, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (output_dir / "index.html").read_text(encoding="utf-8")

    def test_build_writes_only_index_html(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "slip"
            html = self.build(output)

            files = sorted(
                str(path.relative_to(output))
                for path in output.rglob("*")
                if path.is_file()
            )
            self.assertEqual(files, ["index.html"])
            self.assertIn(MARKER, html)
            self.assertIn("<!doctype html>", html.lower())

    def test_embedded_fixtures_match_independent_forecast_and_quotes(self) -> None:
        request = load_forecast_request(INPUT, as_of=AS_OF)
        expected = forecast_upcoming(
            request.history,
            request.upcoming,
            AS_OF,
            alpha=request.alpha,
            window=request.window,
            mode=request.mode,
        )
        expected_by_id = {item.fixture_id: item for item in expected.items}

        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "slip")
        data = embedded_slip_data(html)

        self.assertEqual(data["marker"], MARKER)
        self.assertEqual(data["run"]["snapshot_hash"], expected.snapshot_hash)
        self.assertEqual(data["run"]["mode"], "synthetic")
        self.assertTrue(data["run"]["replay"])
        self.assertEqual(len(data["fixtures"]), 2)

        for fixture in data["fixtures"]:
            fid = fixture["fixture_id"]
            self.assertIn(fid, expected_by_id)
            self.assertEqual(fixture["probs"], expected_by_id[fid].probs)
            self.assertEqual(fixture["prediction_id"], expected_by_id[fid].prediction_id)
            self.assertEqual(fixture["schedule_revision"], 1)

        u1 = next(item for item in data["fixtures"] if item["fixture_id"] == "SYN-UP-U1")
        u2 = next(item for item in data["fixtures"] if item["fixture_id"] == "SYN-UP-U2")
        self.assertEqual(u1["quotes"]["H"]["decimal_quote"], "2.00")
        self.assertEqual(u2["quotes"]["A"]["decimal_quote"], "1.50")

        self.assertIn("Alpha vs Gamma", html)
        self.assertIn("Beta vs Delta", html)
        self.assertIn("Synthetic replay", html)
        self.assertIn("Synthetic sample", html)

    def test_page_has_no_staking_payout_or_external_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "slip")

        self.assertIn('<html lang="en">', html)
        self.assertIn('href="#main"', html)
        self.assertIn('<main id="main"', html)
        self.assertIn("aria-live=", html)
        self.assertIn("aria-pressed=", html)
        self.assertIn("@media (max-width: 720px)", html)
        self.assertIn("prefers-reduced-motion", html)
        self.assertNotIn("<script src", html)
        self.assertNotIn("<link ", html)
        self.assertNotIn("<img", html)
        self.assertIsNone(re.search(r"""(src|href)=["']https?://""", html))
        self.assertNotIn("\u2014", html)
        self.assertNotIn('type="number"', html)

    def test_refuses_to_overwrite_unrelated_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "slip"
            output.mkdir()
            keep = output / "keep.txt"
            keep.write_text("keep", encoding="utf-8")

            result = run_build(output)
            self.assertEqual(result.returncode, 2)
            self.assertIn("refusing", result.stderr.lower())
            self.assertEqual(keep.read_text(encoding="utf-8"), "keep")

    def test_missing_quote_renders_without_failing(self) -> None:
        quotes_body = json.loads((ROOT / "data" / "synthetic_quotes.json").read_text(encoding="utf-8"))
        quotes_body["fixtures"][1]["quotes"]["A"] = None
        with tempfile.TemporaryDirectory() as temporary:
            quotes_path = Path(temporary) / "quotes_missing.json"
            quotes_path.write_text(json.dumps(quotes_body), encoding="utf-8")
            html = self.build(Path(temporary) / "slip", "--quotes", str(quotes_path))
        data = embedded_slip_data(html)
        u2 = next(item for item in data["fixtures"] if item["fixture_id"] == "SYN-UP-U2")
        self.assertIsNone(u2["quotes"]["A"]["decimal_quote"])
        self.assertIn("No quote", html)

    def test_inlined_css_and_js_assets_produce_single_html_and_preserve_export(self) -> None:
        css_src = (ROOT / "courtpitch" / "assets" / "slip_demo.css").read_text(encoding="utf-8").strip()
        js_src = (ROOT / "courtpitch" / "assets" / "slip_demo.js").read_text(encoding="utf-8").strip()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "slip"
            html = self.build(output)
            self.assertEqual(sorted(p.name for p in output.iterdir()), ["index.html"])
        self.assertIn(css_src, html)
        self.assertIn(js_src, html)
        self.assertIn("module.exports = { computeCombinedQuote: computeCombinedQuote };", html)

    def test_smoke_preview_accepts_slip_builder(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(SMOKE),
                "--builder",
                str(BUILDER),
                "--dry-run",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("artifact allowlist and loopback smoke passed", result.stdout)

    def test_slip_page_embeds_assistant_and_clickable_evidence_anchors_in_draft_and_replay(self) -> None:
        from courtpitch.assistant import answer_question, suggested_questions

        with tempfile.TemporaryDirectory() as temporary:
            draft_dir = Path(temporary) / "draft"
            draft_html = self.build(draft_dir)
            draft_data = embedded_slip_data(draft_html)

            self.assertIn('id="ask-form"', draft_html)
            self.assertIn('id="ask-input"', draft_html)
            self.assertIn("Ask this report", draft_html)
            self.assertIn("CourtPitchAssistant", draft_html)
            self.assertIn(":target", draft_html)

            draft_probes = list(suggested_questions(draft_data)) + [
                "What is the Delta win probability?",
                "How many matches are in the history?",
                "What is the schedule revision?",
                "What mode is this run?",
            ]
            for question in draft_probes:
                res = answer_question(question, draft_data)
                self.assertFalse(res["abstain"], question)
                for link in res["citation_links"]:
                    anchor_id = link["href"].lstrip("#")
                    self.assertIn(f'id="{anchor_id}"', draft_html, f"draft missing {link['field']}")

            # Also build with an embedded frozen slip replay via run_slip.py demo-lifecycle.
            db_path = Path(temporary) / "slips.sqlite"
            replay_dir = Path(temporary) / "replay"
            lifecycle = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "run_slip.py"),
                    "demo-lifecycle",
                    "--db",
                    str(db_path),
                    "--output-dir",
                    str(replay_dir),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(lifecycle.returncode, 0, lifecycle.stderr)
            replay_html = (replay_dir / "index.html").read_text(encoding="utf-8")
            replay_data = embedded_slip_data(replay_html)

            replay_probes = list(suggested_questions(replay_data)) + [
                "What is the combined win probability?",
                "What is the slip settlement status?",
                "Why was a leg void?",
            ]
            for question in replay_probes:
                res = answer_question(question, replay_data)
                self.assertFalse(res["abstain"], question)
                for link in res["citation_links"]:
                    anchor_id = link["href"].lstrip("#")
                    self.assertIn(f'id="{anchor_id}"', replay_html, f"replay missing {link['field']}")


if __name__ == "__main__":
    unittest.main()
