import os
from unittest.mock import patch
from tools import publish_preview
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "publish_preview.py"

PAGE = "<!doctype html><title>Preview</title><p>verified</p>"


def git(*args, cwd, env=None):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


class PublishPreviewTest(unittest.TestCase):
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
        (self.site / "index.html").write_text(PAGE, encoding="utf-8")
        (self.site / "assets" / "demo.css").write_text("body{margin:0}", encoding="utf-8")

    def run_publish(self, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--site",
                str(self.site),
                "--repo",
                str(self.repo),
                "--branch",
                "preview",
                *extra,
            ],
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

    def test_dry_run_does_not_push(self):
        result = self.run_publish()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 files", result.stdout)
        self.assertIn("--confirm", result.stdout)
        self.assertIsNone(self.ref("preview"))

    def test_confirmed_push_contains_only_allowlisted_artifacts(self):
        result = self.run_publish("--confirm")

        self.assertEqual(result.returncode, 0, result.stderr)
        preview = self.ref("preview")
        self.assertIsNotNone(preview)
        self.assertEqual(self.ref("main"), self.main_sha)

        tree = git("ls-tree", "-r", "--name-only", preview, cwd=self.remote).stdout.splitlines()
        self.assertEqual(sorted(tree), ["assets/demo.css", "index.html"])
        self.assertNotIn("README.md", tree)
        self.assertNotIn("data/synthetic_fixtures.csv", tree)

    def test_refuses_main_branch(self):
        result = self.run_publish("--confirm", "--branch", "main")

        self.assertEqual(result.returncode, 2)
        self.assertIn("refusing", result.stderr)
        self.assertEqual(self.ref("main"), self.main_sha)

    def test_refuses_unsafe_site(self):
        (self.site / "forecast.sqlite").write_bytes(b"SQLite format 3\x00")

        result = self.run_publish("--confirm")

        self.assertEqual(result.returncode, 2)
        self.assertIn("artifact allowlist", result.stderr)
        self.assertIsNone(self.ref("preview"))

    def test_refuses_missing_site(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--site",
                str(self.base / "absent"),
                "--repo",
                str(self.repo),
                "--branch",
                "preview",
                "--confirm",
            ],
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)

    def test_first_publish_has_no_parent(self):
        result = self.run_publish("--confirm")

        self.assertEqual(result.returncode, 0, result.stderr)
        sha = re.search(r"^commit ([0-9a-f]{40})$", result.stdout, re.MULTILINE).group(1)
        parents = git("log", "-1", "--format=%P", sha, cwd=self.repo).stdout.strip()
        self.assertEqual(parents, "")

    def test_refuses_to_overwrite_a_concurrent_publication(self):
        first = self.run_publish("--confirm")
        self.assertEqual(first.returncode, 0, first.stderr)

        rival = self.base / "rival"
        git("clone", "--quiet", str(self.remote), str(rival), cwd=self.base)
        git("config", "user.email", "rival@example.invalid", cwd=rival)
        git("config", "user.name", "Rival", cwd=rival)
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(self.base / "rival-index")
        git("read-tree", "--empty", cwd=rival, env=env)
        (rival / "index.html").write_text(PAGE + "<!-- rival -->", encoding="utf-8")
        git(
            f"--work-tree={rival}", "add", "-f", "--", "index.html", cwd=rival, env=env
        )
        tree = git(
            f"--work-tree={rival}", "write-tree", cwd=rival, env=env
        ).stdout.strip()
        rival_commit = git(
            "commit-tree", tree, "-m", "rival preview", cwd=rival, env=env
        ).stdout.strip()
        read_tip = publish_preview.remote_tip

        def concurrent_push(*args):
            tip = read_tip(*args)
            git("push", "--quiet", "--force", "origin", f"{rival_commit}:refs/heads/preview", cwd=rival)
            return tip

        (self.site / "index.html").write_text(PAGE + "<!-- mine -->", encoding="utf-8")
        with patch.object(publish_preview, "remote_tip", concurrent_push):
            result = publish_preview.publish(self.site, self.repo, "preview", "origin", True)

        self.assertEqual(result, 2)
        self.assertEqual(self.ref("preview"), rival_commit)

    def test_second_publish_keeps_the_previous_preview_as_parent(self):
        first = self.run_publish("--confirm")
        first_sha = re.search(
            r"^commit ([0-9a-f]{40})$", first.stdout, re.MULTILINE
        ).group(1)

        (self.site / "index.html").write_text(PAGE + "<p>second</p>", encoding="utf-8")
        second = self.run_publish("--confirm")

        self.assertEqual(second.returncode, 0, second.stderr)
        second_sha = re.search(
            r"^commit ([0-9a-f]{40})$", second.stdout, re.MULTILINE
        ).group(1)
        self.assertNotEqual(first_sha, second_sha)
        self.assertEqual(self.ref("preview"), second_sha)
        parents = git(
            "log", "-1", "--format=%P", second_sha, cwd=self.repo
        ).stdout.split()
        self.assertEqual(parents, [first_sha])
        self.assertIn(first_sha, second.stdout)


if __name__ == "__main__":
    unittest.main()