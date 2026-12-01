"""Allowlist for static preview artifacts.

The preview deploy publishes a build directory as a static site. Only files
that are safe to serve publicly may leave that directory: pages, styles,
scripts, images and fonts. Source data, stores, notes, environment files and
anything that looks like a credential are refused even when a caller asks for
them explicitly.

This module is imported by ``tools/print_artifact.py`` and by the CI smoke
check. It never copies or uploads anything; it only lists approved files.
"""

from __future__ import annotations

import re
from pathlib import Path

# Extensions that are inert in a browser and cannot expose the project's data.
STATIC_PATTERNS = (
    "**/*.html",
    "**/*.css",
    "**/*.js",
    "**/*.mjs",
    "**/*.svg",
    "**/*.png",
    "**/*.jpg",
    "**/*.jpeg",
    "**/*.gif",
    "**/*.webp",
    "**/*.avif",
    "**/*.ico",
    "**/*.woff",
    "**/*.woff2",
    "**/*.txt",
    "**/*.webmanifest",
    "**/*.map",
    "**/.nojekyll",
)

ALLOWED_SUFFIXES = frozenset(
    {
        ".html",
        ".css",
        ".js",
        ".mjs",
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".ico",
        ".woff",
        ".woff2",
        ".txt",
        ".webmanifest",
        ".map",
    }
)

# Never served, even if a future pattern change would otherwise include them.
BLOCKED_SUFFIXES = (
    ".sqlite",
    ".sqlite3",
    ".db",
    ".sql",
    ".csv",
    ".tsv",
    ".parquet",
    ".json",
    ".ndjson",
    ".xlsx",
    ".xls",
    ".env",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".md",
    ".py",
    ".pyc",
    ".toml",
    ".ini",
)

BLOCKED_NAMES = {"id_rsa", "id_ed25519", ".env", ".env.local", ".env.production"}
ALLOWED_DOTFILES = {".nojekyll"}

RESERVED_BRANCHES = {"main", "master", "head"}
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")

TEXT_SUFFIXES = {".html", ".css", ".js", ".mjs", ".svg", ".txt", ".webmanifest", ".map"}

SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
)


class ArtifactError(Exception):
    """A build output cannot be published safely."""


def validate_branch(branch: str) -> None:
    """Raise when a branch name may not be used for a preview publication.

    The publication and rollback tools share this guard so neither can point a
    real branch at a static preview or push a name that git would refuse.
    """

    if (
        not branch
        or branch.lower() in RESERVED_BRANCHES
        or not BRANCH_PATTERN.match(branch)
        or ".." in branch
        or branch.endswith((".", "/", ".lock"))
    ):
        raise ArtifactError(f"{branch!r} is not a preview branch name")


def format_count(count: int, noun: str) -> str:
    """Return ``1 file`` or ``2 files`` for user-facing messages."""

    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def validate_names(names: list[str]) -> list[str]:
    """Validate artifact paths taken from a source tree, without file access.

    ``git ls-tree`` output is checked with the same rules as a build directory
    so a rollback cannot repoint the preview branch at a commit that carries
    source, stores or data.
    """

    checked: list[str] = []
    for raw in names:
        relative = Path(raw)
        if (
            not raw
            or relative.is_absolute()
            or ".." in relative.parts
            or raw.startswith("/")
        ):
            raise ArtifactError(f"{raw} is not in the preview artifact allowlist")
        name = relative.name
        if _is_blocked(name):
            raise ArtifactError(
                f"{name} is not publishable and is not in the preview artifact allowlist"
            )
        if name not in ALLOWED_DOTFILES and relative.suffix.lower() not in ALLOWED_SUFFIXES:
            raise ArtifactError(
                f"{name} has no allowed static extension; refusing to publish"
            )
        checked.append(relative.as_posix())
    return sorted(checked)


def _is_blocked(name: str) -> bool:
    lowered = name.lower()
    if lowered in BLOCKED_NAMES:
        return True
    if lowered.startswith(".env"):
        return True
    if lowered.endswith(BLOCKED_SUFFIXES):
        return True
    # SQLite sidecar files: app.sqlite-wal, app.db-shm.
    return bool(re.search(r"\.(?:sqlite3?|db)(?:-wal|-shm|-journal)?$", lowered))


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except ValueError:
        return False


def _check_content(path: Path) -> None:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # pragma: no cover - unreadable file is a build error
        raise ArtifactError(f"cannot read {path.name}: {exc}") from exc
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise ArtifactError(
                f"{path.name} contains secret-like content; refusing to publish"
            )


def _default_files(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pattern in STATIC_PATTERNS:
        for path in root.glob(pattern):
            if path.is_file():
                found.add(path)
    return sorted(found, key=lambda item: item.relative_to(root).as_posix())


def _validate(root: Path, path: Path) -> None:
    if path.is_symlink() and not _inside(root, path):
        raise ArtifactError(f"{path.name} points outside the build output")
    if not path.is_file():
        raise ArtifactError(f"{path} is not a file")
    if _is_blocked(path.name):
        raise ArtifactError(
            f"{path.name} is not publishable and is not in the preview artifact allowlist"
        )
    if path.name not in ALLOWED_DOTFILES and path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ArtifactError(
            f"{path.name} has no allowed static extension; refusing to publish"
        )


def _scan_build(root: Path) -> None:
    """Fail closed on anything that must never leave the build directory."""

    for path in sorted(root.rglob("*")):
        if path.is_symlink() and not _inside(root, path):
            raise ArtifactError(f"{path.name} points outside the build output")
        if not path.is_file():
            continue
        if _is_blocked(path.name):
            raise ArtifactError(
                f"{path.name} is not publishable and is not in the preview artifact allowlist"
            )
        _check_content(path)


def collect(root: Path | str, matches: list[str] | None = None) -> list[str]:
    """Return approved relative paths, sorted, using forward slashes."""

    root = Path(root).resolve()
    if not root.is_dir():
        raise ArtifactError(f"build output not found: {root}")

    _scan_build(root)

    if matches:
        selected: list[Path] = []
        for raw in matches:
            relative = Path(raw)
            if relative.is_absolute() or ".." in relative.parts:
                raise ArtifactError(f"{raw} is not in the preview artifact allowlist")
            path = root / relative
            if not _inside(root, path):
                raise ArtifactError(f"{raw} points outside the build output")
            _validate(root, path)
            selected.append(path)
    else:
        selected = _default_files(root)
        for path in selected:
            _validate(root, path)
        if not selected:
            raise ArtifactError("no files matched the preview artifact allowlist")
        if not any(path.name == "index.html" for path in selected):
            raise ArtifactError("index.html is missing from the build output")

    names = {path.relative_to(root).as_posix() for path in selected}
    return sorted(names)
