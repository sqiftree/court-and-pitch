#!/usr/bin/env python3
"""Roll a published preview back, manually.

Two modes, exactly one per run:

``--to SHA``
    Repoint the preview branch at an earlier preview commit. The commit is
    accepted only when its tree passes the same artifact allowlist as a build,
    so a rollback cannot smuggle source, stores or data onto the host.
    ``--to previous`` resolves the parent of the currently published commit.

``--delete``
    Remove the preview branch. The host then serves 404 after its next build,
    which is the correct answer when the demo must disappear rather than change.

Nothing is pushed without ``--confirm``. ``main`` and ``master`` are refused,
``git checkout`` is never run, and no pull request is touched.

Usage:
    python3 tools/rollback_preview.py --to previous
    python3 tools/rollback_preview.py --to <sha> --confirm
    python3 tools/rollback_preview.py --delete --confirm
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.deploy import ArtifactError, validate_branch, validate_names  # noqa: E402


def fail(message: str) -> int:
    print(f"rollback_preview: {message}", file=sys.stderr)
    return 2


def git(git_dir: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", f"--git-dir={git_dir}", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )


def checked(git_dir: Path, *args: str, cwd: Path) -> str:
    result = git(git_dir, *args, cwd=cwd)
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


def remote_tip(git_dir: Path, repo: Path, remote: str, branch: str) -> str | None:
    result = git(git_dir, "ls-remote", "--heads", remote, f"refs/heads/{branch}", cwd=repo)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "git failed")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return lines[0].split()[0] if lines else None


def fetch_preview(git_dir: Path, repo: Path, remote: str, branch: str) -> None:
    checked(
        git_dir,
        "fetch",
        "--quiet",
        "--no-tags",
        "--force",
        remote,
        f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
        cwd=repo,
    )


def resolve_target(git_dir: Path, repo: Path, target: str, tip: str) -> str:
    if target == "previous":
        result = git(git_dir, "rev-list", "--parents", "-n", "1", tip, cwd=repo)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout).strip() or "git failed")
        parts = result.stdout.split()
        if len(parts) < 2:
            raise ArtifactError(f"{tip[:12]} is the first preview commit; nothing to roll back to")
        return parts[1]
    if not target.strip():
        raise ArtifactError("no rollback target was given")
    resolved = git(git_dir, "rev-parse", "--verify", "--quiet", f"{target}^{{commit}}", cwd=repo)
    sha = resolved.stdout.strip()
    if resolved.returncode != 0 or not sha:
        raise ArtifactError(f"unknown commit {target!r}; nothing was pushed")
    return sha


def check_tree(git_dir: Path, repo: Path, sha: str) -> list[str]:
    listing = checked(git_dir, "ls-tree", "-r", "--name-only", sha, cwd=repo)
    names = [line for line in listing.splitlines() if line.strip()]
    if "index.html" not in names:
        raise ArtifactError(f"{sha[:12]} has no index.html; refusing to publish it")
    try:
        return validate_names(names)
    except ArtifactError as exc:
        raise ArtifactError(f"{sha[:12]}: {exc}") from exc


def rollback(
    repo: Path,
    branch: str,
    remote: str,
    target: str | None,
    delete: bool,
    confirm: bool,
) -> int:
    try:
        validate_branch(branch)
    except ArtifactError:
        return fail(f"refusing to roll back {branch!r}; choose a preview branch")
    if not repo.is_dir():
        return fail(f"repository not found: {repo}")

    try:
        git_dir = find_git_dir(repo)
        tip = remote_tip(git_dir, repo, remote, branch)
    except RuntimeError as exc:
        return fail(str(exc))

    if not tip:
        return fail(f"no preview branch {remote}/{branch}; nothing to roll back")
    print(f"published {remote}/{branch} is {tip}")

    if delete:
        if not confirm:
            print(f"would delete {remote}/{branch} (currently {tip})")
            print("dry run: pass --confirm to delete the preview branch")
            return 0
        result = git(git_dir, "push", "--quiet", remote, "--delete", branch, cwd=repo)
        if result.returncode != 0:
            return fail(f"cannot delete {remote}/{branch}: {(result.stderr or result.stdout).strip()}")
        print(f"deleted {remote}/{branch}; the host should serve 404 after its next build")
        return 0

    try:
        fetch_preview(git_dir, repo, remote, branch)
    except RuntimeError as exc:
        return fail(f"cannot read preview history: {exc}")

    try:
        sha = resolve_target(git_dir, repo, target or "", tip)
        files = check_tree(git_dir, repo, sha)
    except ArtifactError as exc:
        return fail(str(exc))
    except RuntimeError as exc:
        return fail(str(exc))

    if not confirm:
        print(f"target {sha} passes the artifact allowlist ({len(files)} files)")
        print(f"would point {remote}/{branch} at {sha} (currently {tip})")
        print("dry run: pass --confirm to move the preview branch")
        return 0

    result = git(git_dir, "push", "--quiet", "--force-with-lease", remote, f"{sha}:refs/heads/{branch}", cwd=repo)
    if result.returncode != 0:
        return fail(f"cannot move {remote}/{branch}: {(result.stderr or result.stdout).strip()}")
    print(f"pointed {remote}/{branch} at {sha}")
    print("no pull request was merged and no Pages setting was changed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="preview")
    parser.add_argument("--to", metavar="SHA", default=None)
    parser.add_argument("--delete", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)

    if bool(args.to) == bool(args.delete):
        return fail("pass exactly one of --to SHA or --delete")

    return rollback(
        args.repo, args.branch, args.remote, args.to, args.delete, args.confirm
    )


if __name__ == "__main__":
    sys.exit(main())
