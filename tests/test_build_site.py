"""Acceptance tests for the two-page static preview builder.

``tools/build_site.py`` runs the match and slip builders, adds a navigation
bar linking the two pages, and writes ``index.html`` and ``slip.html``. Both
pages stay self-contained with no external assets.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "tools" / "build_site.py"
SMOKE = ROOT / "tools" / "smoke_preview.py"


def run_build(output_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BUILDER), "--output-dir", str(output_dir)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


class BuildSiteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "site"

    def test_build_writes_both_pages(self) -> None:
        result = run_build(self.out)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.html", "slip.html"])

    def test_navigation_links_the_two_pages(self) -> None:
        result = run_build(self.out)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, other in (("index.html", "slip.html"), ("slip.html", "index.html")):
            page = (self.out / name).read_text(encoding="utf-8")
            nav = re.search(r'<nav aria-label="Demo pages".*?</nav>', page, re.DOTALL)
            assert nav is not None, f"{name}: navigation bar is missing"
            self.assertIn(f'href="{name}"', nav.group(0))
            self.assertIn(f'href="{other}"', nav.group(0))
            self.assertIn('aria-current="page"', nav.group(0))

    def test_pages_stay_offline_and_self_contained(self) -> None:
        result = run_build(self.out)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("index.html", "slip.html"):
            page = (self.out / name).read_text(encoding="utf-8")
            self.assertNotIn("http://", page)
            self.assertNotIn("https://", page)
            self.assertNotIn("file://", page)

    def test_refuses_to_overwrite_unrelated_files(self) -> None:
        self.out.mkdir(parents=True)
        (self.out / "notes.txt").write_text("keep me", encoding="utf-8")
        result = run_build(self.out)
        self.assertEqual(result.returncode, 2)
        self.assertIn("other entries", result.stderr)
        self.assertEqual((self.out / "notes.txt").read_text(encoding="utf-8"), "keep me")

    def test_smoke_preview_accepts_site_builder(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SMOKE), "--builder", str(BUILDER), "--dry-run"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("built 2 files", result.stdout)


if __name__ == "__main__":
    unittest.main()
