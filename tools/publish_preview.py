#!/usr/bin/env python3
"""Publish an already-built preview to a throwaway branch, manually.

This is the guarded publish step, never a CI step. It copies only the static
files approved by ``courtpitch.deploy`` into a commit built from a temporary
index, chained onto the previous preview commit, on a ``preview``-style branch.
Source, stores and notes never enter that commit, so the branch can be reviewed
or, later and with separate approval, be selected as a static host source.

Nothing is pushed without ``--confirm``. The script refuses ``main`` and
``master`` and never runs ``git checkout``, so the current worktree is
untouched and no pull request is merged.

Usage:
    python3 tools/publish_preview.py --site dist
    python3 tools/publish_preview.py --site dist --confirm
    python3 tools/publish_preview.py --site dist --branch preview --confirm
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.deploy import (  # noqa: E402
    ArtifactError,
    collect,
    format_count,
    validate_branch,
)


def fail(message: str) -> int:
    print(f"publish_preview: {message}", file=sys.stderr)
    return 2


def git(git_dir: Path, *args: str, cwd: Path, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", f"--git-dir={git_dir}", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
    )


def checked(git_dir: Path, *args: str, cwd: Path, env=None) -> str:
    result = git(git_dir, *args, cwd=cwd, env=env)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "git failed")
    return result.stdout.strip()


def find_git_dir(repo: Path) -> Path:
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{repo} is not a git repository")
    return Path(result.stdout.strip())


def identity(git_dir: Path, repo: Path) -> dict[str, str]:
    env = os.environ.copy()
    for variable, key, fallback in (
        ("GIT_AUTHOR_NAME", "user.name", "Court and Pitch Preview"),
        ("GIT_AUTHOR_EMAIL", "user.email", "preview@localhost"),
        ("GIT_COMMITTER_NAME", "user.name", "Court and Pitch Preview"),
        ("GIT_COMMITTER_EMAIL", "user.email", "preview@localhost"),
    ):
        value = subprocess.run(
            ["git", f"--git-dir={git_dir}", "config", "--get", key],
            capture_output=True,
            text=True,
        ).stdout.strip()
        env[variable] = value or fallback
    return env


def remote_tip(git_dir: Path, repo: Path, remote: str, branch: str) -> str | None:
    """Return the commit the preview branch currently points at, if any."""

    result = git(
        git_dir, "ls-remote", "--heads", remote, f"refs/heads/{branch}", cwd=repo
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "git failed")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return lines[0].split()[0] if lines else None


def publish(site: Path, repo: Path, branch: str, remote: str, confirm: bool) -> int:
    try:
        validate_branch(branch)
    except ArtifactError:
        return fail(f"refusing to publish to {branch!r}; choose a preview branch name")

    if not site.is_dir():
        return fail(f"build output not found: {site}")

    try:
        files = collect(site)
    except ArtifactError as exc:
        return fail(f"artifact allowlist rejected the build: {exc}")

    try:
        git_dir = find_git_dir(repo)
    except RuntimeError as exc:
        return fail(str(exc))

    env = identity(git_dir, repo)
    try:
        parent = remote_tip(git_dir, repo, remote, branch)
    except RuntimeError as exc:
        return fail(f"cannot read {remote}/{branch}: {exc}")

    if parent:
        fetched = git(
            git_dir,
            "fetch",
            "--quiet",
            "--no-tags",
            remote,
            f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
            cwd=repo,
            env=env,
        )
        if fetched.returncode != 0:
            return fail(
                f"cannot fetch the current preview commit: "
                f"{(fetched.stderr or fetched.stdout).strip()}"
            )

    with tempfile.TemporaryDirectory(prefix="courtpitch-index-") as tmp:
        index = Path(tmp) / "index"
        env["GIT_INDEX_FILE"] = str(index)
        try:
            checked(git_dir, "read-tree", "--empty", cwd=site, env=env)
            checked(
                git_dir,
                f"--work-tree={site}",
                "add",
                "-f",
                "--",
                *files,
                cwd=site,
                env=env,
            )
            tree = checked(git_dir, "write-tree", cwd=site, env=env)
            message = f"preview: publish {format_count(len(files), 'static file')}"
            arguments = ["commit-tree", tree]
            if parent:
                arguments += ["-p", parent]
            arguments += ["-m", message]
            commit = checked(
                git_dir,
                *arguments,
                cwd=site,
                env=env,
            )
        except RuntimeError as exc:
            return fail(f"cannot prepare the preview commit: {exc}")

    print(f"prepared {format_count(len(files), 'file')} for {remote}/{branch}")
    print(f"commit {commit}")
    if parent:
        print(f"parent {parent}")
    if not confirm:
        print("dry run: pass --confirm to push this preview branch")
        return 0

    lease = f"--force-with-lease=refs/heads/{branch}:{parent or ''}"
    pushed = git(
        git_dir, "push", lease, remote, f"{commit}:refs/heads/{branch}", cwd=repo
    )
    if pushed.returncode != 0:
        return fail(f"push failed: {(pushed.stderr or pushed.stdout).strip()}")

    print(f"pushed {commit} to {remote}/{branch}")
    print("no pull request was merged and no Pages setting was changed")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Publish an allowlisted preview to a throwaway branch.")
    parser.add_argument("--site", required=True, help="directory produced by build_demo.py")
    parser.add_argument("--repo", default=".", help="repository that owns the remote (default: .)")
    parser.add_argument("--branch", default="preview", help="throwaway branch name (default: preview)")
    parser.add_argument("--remote", default="origin", help="git remote (default: origin)")
    parser.add_argument("--confirm", action="store_true", help="actually push; otherwise dry run")
    args = parser.parse_args(argv)

    return publish(
        site=Path(args.site).expanduser().resolve(),
        repo=Path(args.repo).expanduser().resolve(),
        branch=args.branch,
        remote=args.remote,
        confirm=args.confirm,
    )


if __name__ == "__main__":
    raise SystemExit(main())