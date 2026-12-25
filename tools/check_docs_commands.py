#!/usr/bin/env python3
"""Check that the commands printed in the docs point at files that exist.

Every milestone in ``docs/PRD.md`` only counts as available if it has a
reproduction command. Those commands live in fenced ``sh``, ``bash`` and
``console`` blocks inside ``README.md`` and ``docs/*.md``. Nothing executed
them, so a renamed script or a dropped data file could leave a command that
fails for a reader while the test suite stayed green.

This script reads the fences and checks three things without running anything:

1. The Python script a command invokes exists (``python run_slip.py``).
2. The module a command runs with ``-m`` resolves in this repository when its
   first segment names a local package (``python3 -m experiments.run_experiment``).
   Standard library modules such as ``unittest`` or ``http.server`` are skipped.
3. The path given to ``--builder``, ``--input`` or ``--schedule`` exists. Output
   paths (``--output-dir``, ``--db``, ``--site``) are not checked because the
   command creates them.

It also rejects absolute paths into somebody's home directory
(``/home/<name>``, ``/Users/<name>``, ``C:\\Users\\...``). A reader cannot run
those, and a public doc should not advertise a maintainer's folder layout.

Usage:
    python3 tools/check_docs_commands.py
    python3 tools/check_docs_commands.py --json
    python3 tools/check_docs_commands.py --root /path/to/copy

Exit codes: 0 when clean, 1 when a finding is reported, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PYTHON_INTERPRETERS = {"python", "python3", "python3.11", "python3.12", "python3.13", "python3.14"}
SHELL_LANGUAGES = {"sh", "bash", "console", "shell"}
INPUT_OPTIONS = {"--builder", "--input", "--schedule"}
HOME_PATH = re.compile(
    r"^(?:/home/[^/]+|/Users/[^/]+|/mnt/[a-z]/Users/[^/]+|/root)(?:/|$)"
    r"|^[A-Za-z]:\\+Users\\+"
)
FENCE = re.compile(r"^[ \t]*```([A-Za-z0-9_+-]*)[ \t]*$", re.MULTILINE)


@dataclass
class Finding:
    document: str
    line: int
    message: str

    def as_row(self) -> dict:
        return {"document": self.document, "line": self.line, "message": self.message}


@dataclass
class Scan:
    documents: list = field(default_factory=list)
    commands: int = 0
    findings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.findings


def discover_documents(root: Path) -> list:
    """README plus every markdown file under docs, in a stable order."""
    found = []
    readme = root / "README.md"
    if readme.is_file():
        found.append(readme)
    docs = root / "docs"
    if docs.is_dir():
        found.extend(sorted(docs.glob("*.md")))
    return found


def fence_blocks(text: str):
    """Yield (language, first_content_line, content) for each fenced block."""
    marks = list(FENCE.finditer(text))
    index = 0
    while index + 1 < len(marks):
        opening, closing = marks[index], marks[index + 1]
        language = opening.group(1).lower()
        start_line = text.count("\n", 0, opening.end()) + 1
        yield language, start_line, text[opening.end():closing.start()]
        index += 2


def logical_commands(text: str, start_line: int):
    """Yield (line number, joined command), honouring backslash continuations."""
    pending = ""
    pending_line = start_line
    for offset, raw in enumerate(text.split("\n")):
        stripped = raw.strip()
        if not stripped and not pending:
            continue
        if not pending:
            pending_line = start_line + offset
        if stripped.endswith("\\"):
            pending = f"{pending}{stripped[:-1].rstrip()} "
            continue
        joined = f"{pending}{stripped}".strip()
        pending = ""
        if not joined or joined.startswith("#"):
            continue
        yield pending_line, joined
    if pending.strip():
        yield pending_line, pending.strip()


def words_of(command: str) -> list:
    """Split a command into words, dropping a leading shell prompt."""
    if command.startswith("$ "):
        command = command[2:]
    if command.startswith("#"):
        return []
    return command.split()


def resolve_module(root: Path, module: str):
    """Return the local file for a dotted module name, or None when it is not ours."""
    parts = module.split(".")
    if not (root / parts[0]).is_dir() and not (root / f"{parts[0]}.py").is_file():
        return None
    target = root
    for part in parts[:-1]:
        if (target / part).is_dir():
            target = target / part
        else:
            return target / part
    module_file = target / f"{parts[-1]}.py"
    if module_file.is_file():
        return module_file
    package = target / parts[-1]
    if package.is_dir():
        return package / "__init__.py"
    return package


def clean(value: str) -> str:
    return value.strip("'\"").rstrip(",);)")


def check_command(root: Path, words: list) -> list:
    """Problems found in one documented command, as plain messages."""
    problems = []
    for word in words:
        candidate = clean(word)
        if HOME_PATH.match(candidate):
            problems.append(f"absolute home path in a documented command: {candidate}")

    if not words or words[0] not in PYTHON_INTERPRETERS:
        return problems

    rest = words[1:]
    if not rest:
        problems.append("python command with no script")
        return problems

    if rest[0] == "-m":
        if len(rest) < 2:
            problems.append("python -m with no module")
            return problems
        module = clean(rest[1])
        resolved = resolve_module(root, module)
        if resolved is not None and not resolved.exists():
            problems.append(f"documented module not found: {module}")
    elif rest[0] == "-":
        return problems
    else:
        script = clean(rest[0])
        if script.endswith(".py") and not (root / script).is_file():
            problems.append(f"documented script not found: {script}")

    for position, word in enumerate(rest):
        if "=" in word:
            flag, value = word.split("=", 1)
            if flag in INPUT_OPTIONS:
                value = clean(value)
                if not (root / value).exists():
                    problems.append(f"{flag} path not found: {value}")
        elif word in INPUT_OPTIONS and position + 1 < len(rest):
            value = clean(rest[position + 1])
            if not value.startswith("-") and not (root / value).exists():
                problems.append(f"{word} path not found: {value}")
    return problems


def scan(root: Path) -> Scan:
    result = Scan()
    for document in discover_documents(root):
        label = document.relative_to(root).as_posix()
        result.documents.append(label)
        text = document.read_text(encoding="utf-8")
        for language, start_line, body in fence_blocks(text):
            if language not in SHELL_LANGUAGES:
                continue
            for line_number, command in logical_commands(body, start_line):
                words = words_of(command)
                if not words:
                    continue
                result.commands += 1
                for message in check_command(root, words):
                    result.findings.append(Finding(label, line_number, message))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check documented shell commands against the repository.")
    parser.add_argument("--root", default=str(ROOT), help="repository root to scan (default: this checkout)")
    parser.add_argument("--json", action="store_true", help="print a JSON report instead of text")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not (root / "README.md").is_file() and not (root / "docs").is_dir():
        print(f"check_docs_commands: no README.md or docs/ under {root}", file=sys.stderr)
        return 2

    report = scan(root)
    if args.json:
        print(json.dumps({
            "documents": report.documents,
            "commands": report.commands,
            "findings": [finding.as_row() for finding in report.findings],
        }, indent=2))
    else:
        for finding in report.findings:
            print(f"{finding.document}:{finding.line}: {finding.message}")
        print(f"check_docs_commands: {len(report.documents)} documents, "
              f"{report.commands} commands, {len(report.findings)} findings")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
