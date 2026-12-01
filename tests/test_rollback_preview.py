import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "rollback_preview.py"
PUBLISH = ROOT / "tools" / "publish_preview.py"

PAGE_V1 = "<!doctype html><title>Preview v1</title><p>one</p>"
PAGE_V2 = "<!doctype html><title>Preview v2</title><p>two</p>"


def git(*args, cwd, env=None):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


class RollbackPreviewTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.remote = self.base / "remote.git"
        self.repo = self.base / "repo"
        self.site = self.base / "site"

        self.remote.mkdir()
        git("init", "--bare", "-b", "main", cwd=self.remote)
        self.repo.mkdir()
        git("init", "-b", "main", cwd=self.repo)
        git("config", "user.email", "test@example.invalid", cwd=self.repo)
        git("config", "user.name", "Test", cwd=self.repo)
        (self.repo / "README.md").write_text("# source stays private\n", encoding="utf-8")
        git("add", "README.md", cwd=self.repo)
        git("commit", "-m", "source", cwd=self.repo)
        git("remote", "add", "origin", str(self.remote), cwd=self.repo)
        git("push", "-u", "origin", "main", cwd=self.repo)
        self.main_sha = git("rev-parse", "HEAD", cwd=self.repo).stdout.strip()

        (self.site / "assets").mkdir(parents=True)
        (self.site / "index.html").write_text(PAGE_V1, encoding="utf-8")
        (self.site / "assets" / "demo.css").write_text("body{margin:0}", encoding="utf-8")

    def publish(self, label="publish"):
        result = subprocess.run(
            [
                sys.executable,
                str(PUBLISH),
                "--site",
                str(self.site),
                "--repo",
                str(self.repo),
                "--branch",
                "preview",
                "--confirm",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, f"{label}: {result.stderr}")
        return re.search(
            r"^commit ([0-9a-f]{40})$", result.stdout, re.MULTILINE
        ).group(1)

    def run_rollback(self, *extra):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), *extra],
            capture_output=True,
            text=True,
        )

    def ref(self, branch):
        result = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/heads/{branch}"],
            cwd=str(self.remote),
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def file_at(self, sha, name):
        return git("show", f"{sha}:{name}", cwd=self.repo).stdout

    def test_previous_dry_run_reports_without_moving_the_branch(self):
        self.publish("first")
        (self.site / "index.html").write_text(PAGE_V2, encoding="utf-8")
        second = self.publish("second")

        result = self.run_rollback("--to", "previous")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would point", result.stdout)
        self.assertIn("--confirm", result.stdout)
        self.assertEqual(self.ref("preview"), second)

    def test_confirmed_rollback_to_previous_restores_the_first_tree(self):
        first = self.publish("first")
        (self.site / "index.html").write_text(PAGE_V2, encoding="utf-8")
        self.publish("second")

        result = self.run_rollback("--to", "previous", "--confirm")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ref("preview"), first)
        self.assertIn("one", self.file_at(self.ref("preview"), "index.html"))
        self.assertEqual(self.ref("main"), self.main_sha)

    def test_confirmed_rollback_to_an_explicit_commit(self):
        first = self.publish("first")
        (self.site / "index.html").write_text(PAGE_V2, encoding="utf-8")
        self.publish("second")

        result = self.run_rollback("--to", first, "--confirm")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ref("preview"), first)

    def test_delete_dry_run_keeps_the_branch(self):
        tip = self.publish()

        result = self.run_rollback("--delete")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would delete", result.stdout)
        self.assertEqual(self.ref("preview"), tip)

    def test_confirmed_delete_removes_the_branch(self):
        self.publish()

        result = self.run_rollback("--delete", "--confirm")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.ref("preview"))
        self.assertEqual(self.ref("main"), self.main_sha)

    def test_refuses_main_branch(self):
        self.publish()

        result = self.run_rollback("--delete", "--branch", "main", "--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("refusing", result.stderr)
        self.assertEqual(self.ref("main"), self.main_sha)

    def test_refuses_a_commit_without_index_html(self):
        self.publish()

        result = self.run_rollback("--to", self.main_sha, "--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("index.html", result.stderr)
        self.assertEqual(
            self.file_at(self.ref("preview"), "index.html"), PAGE_V1
        )

    def test_refuses_a_commit_that_contains_source_or_store_files(self):
        page = self.site / "index.html"
        page.write_text(PAGE_V2, encoding="utf-8")
        keep = page.read_text(encoding="utf-8")
        (self.site / "app.sqlite").write_bytes(b"SQLite format 3\x00")

        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(self.base / "bad-index")
        try:
            git("read-tree", "--empty", cwd=self.repo, env=env)
            git(
                f"--work-tree={self.site}",
                "add",
                "-f",
                "--",
                "index.html",
                "app.sqlite",
                cwd=self.repo,
                env=env,
            )
            tree = git(
                f"--work-tree={self.site}", "write-tree", cwd=self.repo, env=env
            ).stdout.strip()
            bad = git(
                "commit-tree", tree, "-m", "leaky preview", cwd=self.repo, env=env
            ).stdout.strip()
        finally:
            (self.site / "app.sqlite").unlink()
            page.write_text(keep, encoding="utf-8")

        tip = self.publish()

        result = self.run_rollback("--to", bad, "--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("artifact allowlist", result.stderr)
        self.assertEqual(self.ref("preview"), tip)

    def test_refuses_unknown_commit(self):
        self.publish()

        result = self.run_rollback("--to", "0" * 40, "--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown", result.stderr.lower())

    def test_requires_exactly_one_mode(self):
        self.publish()

        missing = self.run_rollback()
        both = self.run_rollback("--to", "previous", "--delete")

        for result in (missing, both):
            self.assertEqual(result.returncode, 2)
            self.assertIn("exactly one", result.stderr)

    def test_refuses_rollback_when_no_preview_branch_exists(self):
        result = self.run_rollback("--to", "previous", "--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("no preview branch", result.stderr)

    def test_rollback_runs_from_a_fresh_clone_without_local_preview_refs(self):
        first = self.publish("first")
        (self.site / "index.html").write_text(PAGE_V2, encoding="utf-8")
        self.publish("second")

        clone = self.base / "clone"
        git("clone", "--quiet", str(self.remote), str(clone), cwd=self.base)
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo",
                str(clone),
                "--to",
                "previous",
                "--confirm",
            ],
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ref("preview"), first)
        self.assertIn(
            "one",
            git("show", f"{first}:index.html", cwd=clone).stdout,
        )


if __name__ == "__main__":
    unittest.main()
