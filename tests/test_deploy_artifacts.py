import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "print_artifact.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.deploy import (  # noqa: E402
    ArtifactError,
    format_count,
    validate_names,
)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Demo</title></head>
<body><p>Court and Pitch preview</p></body></html>
"""


def make_site(root):
    site = Path(root) / "site"
    (site / "assets").mkdir(parents=True)
    (site / "index.html").write_text(PAGE, encoding="utf-8")
    (site / "matches").mkdir()
    (site / "matches" / "match-1.html").write_text(PAGE, encoding="utf-8")
    (site / "assets" / "demo.css").write_text("body{color:#111}", encoding="utf-8")
    (site / "assets" / "demo.js").write_text("console.log('ok')", encoding="utf-8")
    return site


def run_print(site, *extra):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--site", str(site), *extra],
        capture_output=True,
        text=True,
    )


class ArtifactAllowlistTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.site = make_site(self._tmp.name)

    def test_default_prints_static_artifacts(self):
        result = run_print(self.site)

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(
            lines,
            [
                "assets/demo.css",
                "assets/demo.js",
                "index.html",
                "matches/match-1.html",
            ],
        )
        self.assertTrue(all("\\" not in line for line in lines), lines)

    def test_customizer_can_pass_multiple_paths(self):
        result = run_print(self.site, "--match", "index.html", "--match", "assets/demo.css")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(result.stdout.splitlines()), ["assets/demo.css", "index.html"])

    def test_customizer_cannot_add_new_patterns(self):
        result = run_print(
            self.site,
            "--glob",
            "**/*.html",
            "--glob",
            "**/*",
            "--match",
            "index.html",
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown argument", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_build_with_data_or_store_files_is_rejected(self):
        (self.site / "data").mkdir()
        (self.site / "data" / "raw").mkdir()
        (self.site / "data" / "raw" / "matches.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (self.site / "app.sqlite").write_bytes(b"SQLite format 3\x00")
        (self.site / "forecast.sqlite-wal").write_bytes(b"wal")
        (self.site / ".env").write_text("TOKEN=secret\n", encoding="utf-8")

        result = run_print(self.site)
        forced = run_print(self.site, "--match", "app.sqlite")

        for case in (result, forced):
            self.assertEqual(case.returncode, 2)
            self.assertIn("artifact allowlist", case.stderr)
            self.assertEqual(case.stdout, "")

    def test_legacy_htm_is_not_served(self):
        (self.site / "assets" / "index.htm").write_text(PAGE, encoding="utf-8")

        result = run_print(self.site)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("assets/index.htm", result.stdout.splitlines())

    def test_rejects_symlinks_that_leave_the_site(self):
        outside = Path(self._tmp.name) / "outside.html"
        outside.write_text(PAGE, encoding="utf-8")
        try:
            os.symlink(outside, self.site / "leak.html")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available on this platform")

        result = run_print(self.site)

        self.assertEqual(result.returncode, 2)
        self.assertIn("outside the build output", result.stderr)
        self.assertNotIn("leak.html", result.stdout)

    def test_rejects_secret_like_content(self):
        (self.site / "matches" / "match-2.html").write_text(
            "<script>const gh='ghp_" + "A" * 36 + "';</script>", encoding="utf-8"
        )

        result = run_print(self.site)

        self.assertEqual(result.returncode, 2)
        self.assertIn("secret-like", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_rejects_empty_site(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        result = run_print(empty)

        self.assertEqual(result.returncode, 2)
        self.assertIn("artifact allowlist", result.stderr)

    def test_rejects_missing_site(self):
        result = run_print(Path(self._tmp.name) / "absent")

        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)


class TreeNameAllowlistTest(unittest.TestCase):
    def test_accepts_static_artifacts_in_a_tree(self):
        names = validate_names(["index.html", "matches/match-1.html", "assets/demo.css"])

        self.assertEqual(
            names, ["assets/demo.css", "index.html", "matches/match-1.html"]
        )

    def test_rejects_source_store_and_data_names(self):
        for name in (
            "README.md",
            "app.sqlite",
            "forecast.sqlite-wal",
            "data/synthetic_fixtures.csv",
            "build_demo.py",
            ".env",
        ):
            with self.subTest(name=name):
                with self.assertRaises(ArtifactError):
                    validate_names(["index.html", name])

    def test_rejects_escaping_and_absolute_names(self):
        for name in ("../index.html", "/etc/passwd", "assets/../../index.html"):
            with self.subTest(name=name):
                with self.assertRaises(ArtifactError):
                    validate_names(["index.html", name])

    def test_rejects_unknown_extension(self):
        with self.assertRaises(ArtifactError):
            validate_names(["index.html", "archive.zip"])

    def test_formats_file_counts_for_messages(self):
        self.assertEqual(format_count(1, "file"), "1 file")
        self.assertEqual(format_count(2, "file"), "2 files")


if __name__ == "__main__":
    unittest.main()
