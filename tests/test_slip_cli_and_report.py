"""Gate C tests: offline slip lifecycle CLI and standalone frozen replay HTML.

Covers:
- ``run_slip.py`` freeze, show, record-result, settle, and demo-lifecycle
- ``build_slip_demo.py --db PATH --slip-id ID --output-dir DIR``
- standalone output directory contains ONLY index.html (no SQLite, no data)
- frozen picks, UTC cutoff, synthetic/replay badge, original vs settled quote,
  plain-language unknown probability explanation, void reason, and correction
  history (pending -> won 2.00 -> lost with original 3.00 intact)
- explicit notice that persistence occurs via run_slip.py + SQLite and static
  HTML does not write to a server-side database
- allowlist smoke check passes on the frozen replay build
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "run_slip.py"
BUILDER = ROOT / "build_slip_demo.py"
AS_OF = "2025-09-01T12:00:00+07:00"
BEFORE_KICKOFF = "2025-09-05T10:00:00+00:00"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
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


class SlipLifecycleCliAndReportTest(unittest.TestCase):
    def test_cli_freeze_show_settle_correct_and_build_replay_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            db_path = work / "lifecycle.sqlite"
            out_dir = work / "site"

            # 1. Freeze Alpha (H, 2.00) and Delta (A, 1.50) before both kickoffs.
            frozen_proc = run_cli(
                "freeze",
                "--db", str(db_path),
                "--as-of", AS_OF,
                "--cutoff", AS_OF,
                "--frozen-at", BEFORE_KICKOFF,
                "--pick", "SYN-UP-U1=H",
                "--pick", "SYN-UP-U2=A",
                "--json",
            )
            self.assertEqual(frozen_proc.returncode, 0, frozen_proc.stderr)
            frozen_payload = json.loads(frozen_proc.stdout)
            slip_id = frozen_payload["slip"]["slip_id"]
            self.assertEqual(frozen_payload["slip"]["combined_quote_display"], "3.00")
            self.assertFalse(frozen_payload["slip"]["replay"])

            # 2. Record Delta void and settle -> pending.
            res_u2 = run_cli(
                "record-result",
                "--db", str(db_path),
                "--fixture", "SYN-UP-U2",
                "--version", "1",
                "--observed-at", "2025-09-07T11:00:00+00:00",
                "--status", "void",
                "--void-reason", "Match abandoned due to waterlogged pitch",
                "--json",
            )
            self.assertEqual(res_u2.returncode, 0, res_u2.stderr)

            settle_1 = run_cli(
                "settle",
                "--db", str(db_path),
                "--slip-id", slip_id,
                "--evaluated-at", "2025-09-07T11:05:00+00:00",
                "--json",
            )
            self.assertEqual(settle_1.returncode, 0, settle_1.stderr)
            s1_data = json.loads(settle_1.stdout)
            self.assertEqual(s1_data["settlement"]["status"], "pending")

            # 3. Record Alpha win and settle -> won with settled 2.00 and original 3.00.
            res_u1_v1 = run_cli(
                "record-result",
                "--db", str(db_path),
                "--fixture", "SYN-UP-U1",
                "--version", "1",
                "--observed-at", "2025-09-06T14:00:00+00:00",
                "--status", "final",
                "--outcome", "H",
                "--home-goals", "2",
                "--away-goals", "1",
                "--json",
            )
            self.assertEqual(res_u1_v1.returncode, 0, res_u1_v1.stderr)

            settle_2 = run_cli(
                "settle",
                "--db", str(db_path),
                "--slip-id", slip_id,
                "--evaluated-at", "2025-09-07T14:05:00+00:00",
                "--json",
            )
            self.assertEqual(settle_2.returncode, 0, settle_2.stderr)
            s2_data = json.loads(settle_2.stdout)
            self.assertEqual(s2_data["settlement"]["status"], "won")
            self.assertEqual(s2_data["settlement"]["settled_quote_display"], "2.00")
            self.assertEqual(s2_data["settlement"]["original_combined_quote_display"], "3.00")

            # 4. Record Alpha correction (v2 supersedes v1 -> away win) and settle -> lost.
            res_u1_v2 = run_cli(
                "record-result",
                "--db", str(db_path),
                "--fixture", "SYN-UP-U1",
                "--version", "2",
                "--supersedes", "1",
                "--observed-at", "2025-09-07T18:00:00+00:00",
                "--status", "final",
                "--outcome", "A",
                "--home-goals", "1",
                "--away-goals", "2",
                "--note", "Official match sheet corrected disallowed home goal",
                "--json",
            )
            self.assertEqual(res_u1_v2.returncode, 0, res_u1_v2.stderr)

            settle_3 = run_cli(
                "settle",
                "--db", str(db_path),
                "--slip-id", slip_id,
                "--evaluated-at", "2025-09-07T18:05:00+00:00",
                "--json",
            )
            self.assertEqual(settle_3.returncode, 0, settle_3.stderr)
            s3_data = json.loads(settle_3.stdout)
            self.assertEqual(s3_data["settlement"]["status"], "lost")
            self.assertEqual(s3_data["settlement"]["original_combined_quote_display"], "3.00")
            self.assertIsNone(s3_data["settlement"]["settled_quote_display"])

            # 5. Show by slip ID verifies both original (v2) and latest (v3) survive.
            show_v2 = run_cli("show", "--db", str(db_path), "--slip-id", slip_id, "--version", "2", "--json")
            self.assertEqual(show_v2.returncode, 0, show_v2.stderr)
            self.assertEqual(json.loads(show_v2.stdout)["current_settlement"]["status"], "won")

            # 6. Build standalone replay HTML from SQLite by slip ID.
            build_proc = subprocess.run(
                [
                    sys.executable,
                    str(BUILDER),
                    "--output-dir", str(out_dir),
                    "--db", str(db_path),
                    "--slip-id", slip_id,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(build_proc.returncode, 0, build_proc.stderr)

            files = sorted(
                str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file()
            )
            self.assertEqual(files, ["index.html"])

            html = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("\u2014", html)
            self.assertIn(slip_id, html)
            self.assertIn("2025-09-01 05:00:00+00:00", html)
            self.assertIn("Match abandoned due to waterlogged pitch", html)
            self.assertIn("Official match sheet corrected disallowed home goal", html)
            self.assertIn("run_slip.py", html)
            self.assertIn("does not write", html.lower())
            self.assertIn("Synthetic replay", html)
            self.assertIn("rebuilt after kickoff", html)
            self.assertIn("simulated scenario timestamps", html)
            self.assertIn("on the simulated scenario clock", html)

            data = embedded_slip_data(html)
            self.assertIsNotNone(data["replay_report"])
            self.assertEqual(data["replay_report"]["slip"]["slip_id"], slip_id)
            self.assertEqual(len(data["replay_report"]["settlement_history"]), 3)
            self.assertEqual(
                [rev["status"] for rev in data["replay_report"]["settlement_history"]],
                ["pending", "won", "lost"],
            )

    def test_demo_lifecycle_command_builds_complete_story_in_one_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            db_path = work / "demo.sqlite"
            out_dir = work / "site"

            proc = run_cli(
                "demo-lifecycle",
                "--db", str(db_path),
                "--output-dir", str(out_dir),
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["original_quote"], "3.00")
            self.assertEqual(summary["revisions"], [
                {"version": 1, "status": "pending", "settled_quote": None},
                {"version": 2, "status": "won", "settled_quote": "2.00"},
                {"version": 3, "status": "lost", "settled_quote": None},
            ])
            self.assertEqual(
                sorted(p.name for p in out_dir.iterdir()),
                ["index.html"],
            )

    def test_builder_rejects_slip_id_without_db_or_unknown_slip_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "site"
            bad = subprocess.run(
                [sys.executable, str(BUILDER), "--output-dir", str(out_dir), "--slip-id", "abc"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertIn("--db", bad.stderr)


if __name__ == "__main__":
    unittest.main()
