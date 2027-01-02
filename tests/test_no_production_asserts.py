"""Shipped code must never depend on ``assert``.

``python -O`` strips assert statements, so a production guard written as an
assert stops guarding without any test noticing. The M3 hand check had exactly
that hole; this scan keeps the rest of the shipped code honest and fails as
soon as a new assert appears outside the test suite.
"""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "courtpitch"
SCRIPT_DIRS = (ROOT / "scripts", ROOT / "tools")
ROOT_MODULE_GLOBS = ("run_*.py", "build_*.py")


def production_files() -> list[Path]:
    """Every Python file that ships, excluding tests and bytecode caches."""

    files = sorted(PACKAGE.rglob("*.py"))
    for directory in SCRIPT_DIRS:
        files.extend(sorted(directory.rglob("*.py")))
    for pattern in ROOT_MODULE_GLOBS:
        files.extend(sorted(ROOT.glob(pattern)))
    return [path for path in files if "__pycache__" not in path.parts]


def assert_lines(path: Path) -> list[int]:
    """Line numbers of assert statements in ``path``."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return sorted(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Assert))


class ProductionAssertScanTest(unittest.TestCase):
    def test_the_scan_reaches_the_shipped_modules(self):
        names = {path.name for path in production_files()}

        for expected in ("jobs.py", "slip_store.py", "store.py", "m3_hand_check.py"):
            self.assertIn(expected, names)

    def test_no_shipped_module_contains_an_assert(self):
        offenders = {}
        for path in production_files():
            lines = assert_lines(path)
            if lines:
                offenders[str(path.relative_to(ROOT))] = lines

        self.assertEqual(
            offenders,
            {},
            "assert vanishes under python -O; raise a real error instead",
        )

    def test_scan_flags_a_file_that_uses_assert(self):
        with tempfile.TemporaryDirectory() as raw:
            sample = Path(raw) / "sample.py"
            sample.write_text(
                "def guard(value):\n    assert value, 'boom'\n    return value\n",
                encoding="utf-8",
            )

            self.assertEqual(assert_lines(sample), [2])

    def test_scan_is_quiet_on_a_file_that_raises(self):
        with tempfile.TemporaryDirectory() as raw:
            sample = Path(raw) / "clean.py"
            sample.write_text(
                "def guard(value):\n    if value is None:\n        raise ValueError('boom')\n"
                "    return value\n",
                encoding="utf-8",
            )

            self.assertEqual(assert_lines(sample), [])


if __name__ == "__main__":
    unittest.main()
