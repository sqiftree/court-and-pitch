"""Relative markdown links must point at files that exist.

README.md and docs/*.md link to guides, screenshots and scripts by relative
path. Nothing checked those links, so moving a file could leave a reader with
a dead link while the test suite stayed green.
"""

import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
FENCE = re.compile(r"^```.*?^```[^\n]*$", re.MULTILINE | re.DOTALL)
SKIP_PREFIXES = ("http://", "https://", "mailto:", "#")


def markdown_files(root):
    files = sorted(root.glob("*.md"))
    docs = root / "docs"
    if docs.is_dir():
        files.extend(sorted(docs.glob("*.md")))
    return files


def relative_links(text):
    text = FENCE.sub("", text)
    for match in LINK.finditer(text):
        target = match.group(1).strip()
        if not target or target.startswith(SKIP_PREFIXES):
            continue
        target = target.split("#", 1)[0].split(" ", 1)[0]
        if target:
            yield target


class DocsLinksTest(unittest.TestCase):
    def test_repository_links_resolve(self):
        checked = 0
        broken = []
        for path in markdown_files(ROOT):
            for target in relative_links(path.read_text(encoding="utf-8")):
                checked += 1
                resolved = (path.parent / target).resolve()
                if not resolved.exists():
                    broken.append((path.relative_to(ROOT).as_posix(), target))
        self.assertGreater(checked, 0)
        self.assertEqual(broken, [])

    def test_missing_target_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            doc = root / "docs" / "guide.md"
            doc.write_text("See [the map](../missing.md).\n", encoding="utf-8")
            targets = list(relative_links(doc.read_text(encoding="utf-8")))
            self.assertEqual(targets, ["../missing.md"])
            self.assertFalse((doc.parent / targets[0]).resolve().exists())

    def test_external_links_and_anchors_are_skipped(self):
        text = "[web](https://example.com) [mail](mailto:a@b.c) [here](#section)\n"
        self.assertEqual(list(relative_links(text)), [])

    def test_fenced_code_is_ignored(self):
        text = "```md\n[fake](missing.md)\n```\n[real](README.md)\n"
        self.assertEqual(list(relative_links(text)), ["README.md"])
