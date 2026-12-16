"""Acceptance tests for the synthetic single-match report builder.

The builder must use the real forecast CLI and the frozen SQLite row, not a
second implementation of the model. The report is one publishable index.html
with no database, raw feed or third-party asset next to it.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from courtpitch.forecast import forecast_upcoming, load_forecast_request

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "build_demo.py"
INPUT = ROOT / "data" / "synthetic_upcoming.json"
SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
AS_OF = "2025-09-01T12:00:00+07:00"
MARKER = "courtpitch-synthetic-match-report"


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


def embedded_report(html: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="report-data">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("report-data JSON block is missing")
    return json.loads(match.group(1))


class BuildDemoTest(unittest.TestCase):
    def build(self, output_dir: Path, *extra: str) -> str:
        result = run_build(output_dir, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (output_dir / "index.html").read_text(encoding="utf-8")

    def test_build_writes_only_index_html(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            html = self.build(output)

            files = sorted(
                str(path.relative_to(output))
                for path in output.rglob("*")
                if path.is_file()
            )
            self.assertEqual(files, ["index.html"])
            self.assertGreater(len(html), 2000)
            self.assertIn(MARKER, html)
            self.assertIn("<!doctype html>", html.lower())

    def test_probabilities_and_prediction_id_match_independent_forecast(self) -> None:
        request = load_forecast_request(INPUT, as_of=AS_OF)
        expected = forecast_upcoming(
            request.history,
            request.upcoming,
            AS_OF,
            alpha=request.alpha,
            window=request.window,
            mode=request.mode,
        )
        expected_item = next(
            item for item in expected.items if item.fixture_id == "SYN-UP-U1"
        )

        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        self.assertEqual(data["fixture"]["fixture_id"], "SYN-UP-U1")
        self.assertEqual(data["prediction"]["probs"], expected_item.probs)
        self.assertEqual(
            data["prediction"]["prediction_id"], expected_item.prediction_id
        )
        self.assertEqual(data["run"]["snapshot_hash"], expected.snapshot_hash)
        self.assertEqual(data["prediction"]["history_size"], 5)
        self.assertEqual(data["schedule"]["revision"], 1)

        # The visible percentages are derived from the stored probabilities.
        self.assertIn("37.50%", html)
        self.assertIn("25.00%", html)
        self.assertIn("0.375", html)
        self.assertIn("0.25", html)

    def test_report_is_a_synthetic_replay_with_an_explicit_warning(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        self.assertTrue(data["run"]["replay"])
        self.assertEqual(data["run"]["mode"], "synthetic")
        self.assertIn('data-run-status="synthetic-replay"', html)
        self.assertIn("Synthetic replay", html)
        self.assertIn("after kickoff", html)
        self.assertIn("not an on-time forecast", html)

    def test_render_page_can_label_a_pre_kickoff_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)
        data["run"]["replay"] = False
        data["run"]["frozen_at"] = "2025-09-05T10:00:00+00:00"
        data["run"]["status_note"] = (
            "Frozen before the first kickoff, so this snapshot is a "
            "pre-kickoff forecast."
        )

        sys.path.insert(0, str(ROOT))
        try:
            from build_demo import render_page
        finally:
            sys.path.pop(0)

        page = render_page(data)
        self.assertIn('data-run-status="pre-kickoff"', page)
        self.assertIn("Pre-kickoff", page)
        self.assertIn("before kickoff", page)
        self.assertNotIn("not an on-time forecast", page)

    def test_refuses_to_delete_unrelated_output_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            output.mkdir()
            keep = output / "keep.txt"
            keep.write_text("do not delete", encoding="utf-8")

            result = run_build(output)

            self.assertEqual(result.returncode, 2)
            self.assertIn("refusing", result.stderr.lower())
            self.assertEqual(keep.read_text(encoding="utf-8"), "do not delete")
            self.assertFalse((output / "index.html").exists())

    def test_rebuild_replaces_a_previous_report_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            self.build(output)
            first = (output / "index.html").read_text(encoding="utf-8")
            second = self.build(output)

            self.assertIn(MARKER, first)
            self.assertIn(MARKER, second)
            self.assertEqual(
                sorted(path.name for path in output.iterdir()), ["index.html"]
            )

    def test_missing_fixture_fails_with_exit_code_two(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            result = run_build(output, "--fixture", "SYN-UP-U9")

            self.assertEqual(result.returncode, 2)
            self.assertIn("SYN-UP-U9", result.stderr)
            self.assertFalse((output / "index.html").exists())

    def test_page_is_accessible_and_has_no_external_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")

        self.assertIn('<html lang="en">', html)
        self.assertIn('href="#main"', html)
        self.assertIn('<main id="main"', html)
        self.assertIn('<h1', html)
        self.assertIn("<caption>", html)
        self.assertIn('scope="col"', html)
        self.assertIn('role="img"', html)
        self.assertNotIn("<script src", html)
        self.assertNotIn("<link ", html)
        self.assertNotIn("<img", html)
        self.assertIsNone(re.search(r"""(src|href)=["']https?://""", html))
        self.assertIn("@media (max-width: 720px)", html)
        self.assertIn("prefers-reduced-motion", html)

    def test_no_em_dash_anywhere_in_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            result = run_build(output)
            html = (output / "index.html").read_text(encoding="utf-8")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\u2014", html)
        self.assertNotIn("\u2014", result.stdout)
        self.assertNotIn("\u2014", result.stderr)

    def test_traceability_shows_checksums_cutoff_and_reproduction_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        request_hash = hashlib.sha256(INPUT.read_bytes()).hexdigest()
        schedule_hash = hashlib.sha256(SCHEDULE.read_bytes()).hexdigest()

        self.assertEqual(data["inputs"]["request"]["sha256"], request_hash)
        self.assertEqual(data["inputs"]["schedule"]["sha256"], schedule_hash)
        self.assertEqual(data["run"]["as_of"], "2025-09-01T05:00:00+00:00")
        self.assertIn(request_hash, html)
        self.assertIn(schedule_hash, html)
        self.assertIn("2025-09-01T05:00:00+00:00", html)
        self.assertIn("build_demo.py --output-dir", html)
        self.assertIn("run_forecast.py", html)
        self.assertIn("--schedule", html)
        self.assertIn(data["prediction"]["prediction_id"], html)
        self.assertIn(data["run"]["snapshot_hash"], html)

    def test_late_observation_is_listed_as_excluded_from_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        used = [row["fixture_id"] for row in data["history"]["used"]]
        excluded = data["history"]["excluded"]
        self.assertEqual(used, [f"SYN-UP-H{index}" for index in range(1, 6)])
        self.assertEqual([row["fixture_id"] for row in excluded], ["SYN-UP-H6"])
        self.assertIn("observed after the cutoff", excluded[0]["reason"])
        self.assertIn("observed after the cutoff", html)

    def test_report_inspects_exactly_one_match(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        self.assertEqual(data["fixture"]["fixture_id"], "SYN-UP-U1")
        self.assertEqual(len(data["upcoming"]), 1)
        self.assertEqual(data["upcoming"][0]["fixture_id"], "SYN-UP-U1")
        self.assertNotIn("Beta vs Delta", html)

    def test_later_schedule_revision_is_visible_but_not_linked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        self.assertEqual(data["schedule"]["revision"], 1)
        self.assertEqual(data["schedule"]["status"], "scheduled")
        later = data["schedule"]["later_revisions"]
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0]["revision"], 2)
        self.assertEqual(later[0]["status"], "postponed")
        self.assertIn("not linked", html)

    def test_assistant_citations_resolve_to_clickable_evidence_anchors(self) -> None:
        from courtpitch.assistant import answer_question, suggested_questions

        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")
        data = embedded_report(html)

        probes = list(suggested_questions(data)) + [
            "What is the home win probability?",
            "What is the draw probability?",
            "What is the away win probability?",
            "What is the schedule revision?",
            "What mode is this run?",
        ]
        seen_anchors: set[str] = set()
        for question in probes:
            res = answer_question(question, data)
            self.assertFalse(res["abstain"], question)
            self.assertTrue(res["citation_links"], question)
            for link in res["citation_links"]:
                anchor_id = link["href"].lstrip("#")
                seen_anchors.add(anchor_id)
                self.assertIn(f'id="{anchor_id}"', html, f"missing anchor for {link['field']}")

        self.assertGreaterEqual(len(seen_anchors), 12)
        self.assertIn(":target", html)
        self.assertIn("cite-link", html)

    def test_responsive_grid_and_touch_target_guards_present(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            html = self.build(Path(temporary) / "report")

        self.assertIn("minmax(0, 1.15fr) minmax(0, 0.85fr)", html)
        self.assertIn("min-height: 2.75rem", html)


if __name__ == "__main__":
    unittest.main()
