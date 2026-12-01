import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SMOKE = ROOT / "tools" / "smoke_preview.py"

FIXTURE_BUILD = """\
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--output-dir", required=True)
args = parser.parse_args()
out = Path(args.output_dir)
(out / "assets").mkdir(parents=True)
(out / "index.html").write_text("<!doctype html><title>Demo</title><p>hello</p>", encoding="utf-8")
(out / "assets" / "demo.css").write_text("body{margin:0}", encoding="utf-8")
"""


def run_smoke(*extra, cwd=None):
    return subprocess.run(
        [sys.executable, str(SMOKE), *extra],
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
    )


class SmokePreviewTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "build_demo.py").write_text(FIXTURE_BUILD, encoding="utf-8")

    def test_builds_and_serves_the_preview_offline(self):
        market = self.root / "dist"
        result = run_smoke("--dry-run", "--output-dir", str(market), cwd=self.root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("built 2 files", result.stdout)
        self.assertIn("index.html", result.stdout)
        self.assertIn("http://127.0.0.1:", result.stdout)
        self.assertIn("GET / -> 200", result.stdout)
        self.assertIn("GET /assets/demo.css -> 200", result.stdout)
        self.assertTrue((market / "index.html").is_file())
        self.assertIn("artifact allowlist", result.stdout)

    def test_dry_run_writes_nothing_to_the_repository(self):
        result = run_smoke("--dry-run", cwd=self.root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((ROOT / "dist").exists())

    def test_missing_builder_fails_clearly(self):
        result = run_smoke("--dry-run", "--builder", "nope.py", cwd=self.root)

        self.assertEqual(result.returncode, 2)
        self.assertIn("nope.py", result.stderr)

    def test_unsafe_build_fails_the_smoke(self):
        builder = self.root / "build_demo.py"
        builder.write_text(
            FIXTURE_BUILD
            + "\n(out / 'forecast.sqlite').write_bytes(b'SQLite format 3\\x00')\n",
            encoding="utf-8",
        )
        result = run_smoke("--dry-run", cwd=self.root)

        self.assertEqual(result.returncode, 2)
        self.assertIn("artifact allowlist", result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
