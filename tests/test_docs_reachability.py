"""Every guide under docs/ must be reachable from the README.

A guide that no other document links to is invisible: nothing in the
README index or the guides themselves points a reader at it. The README
index was written by hand, so a new document could land in docs/ and stay
unreadable to anyone browsing the repository.
"""

import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
FENCE = re.compile(r"^```.*?^```[^\n]*$", re.MULTILINE | re.DOTALL)


def readme_docs(root):
    """Names of docs/*.md files that README.md links to."""
    text = (root / "README.md").read_text(encoding="utf-8")
    found = set()
    for match in LINK.finditer(FENCE.sub("", text)):
        target = match.group(1).strip().split("#", 1)[0].split(" ", 1)[0]
        if target.startswith("docs/") and target.endswith(".md"):
            found.add(target.rsplit("/", 1)[-1])
    return found


def guides(root):
    return sorted(path.name for path in (root / "docs").glob("*.md"))


def unlinked(root):
    return sorted(set(guides(root)) - readme_docs(root))


class DocsReachabilityTest(unittest.TestCase):
    def test_every_guide_is_linked_from_readme(self):
        self.assertGreater(len(guides(ROOT)), 0)
        self.assertEqual(unlinked(ROOT), [])

    def test_guide_without_incoming_link_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs" / "linked.md").write_text("# Linked\n", encoding="utf-8")
            (root / "docs" / "orphan.md").write_text("# Orphan\n", encoding="utf-8")
            (root / "README.md").write_text("See [linked](docs/linked.md).\n", encoding="utf-8")
            self.assertEqual(unlinked(root), ["orphan.md"])

    def test_anchor_fragment_still_counts_as_a_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (root / "README.md").write_text("[start](docs/guide.md#run)\n", encoding="utf-8")
            self.assertEqual(readme_docs(root), {"guide.md"})

    def test_fenced_code_and_external_links_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "README.md").write_text("```md\n[fake](docs/fenced.md)\n```\n[web](https://example.com/docs/web.md)\n", encoding="utf-8")
            self.assertEqual(readme_docs(root), set())

if __name__ == "__main__":
    unittest.main()
