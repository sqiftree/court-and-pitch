import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "check_docs_commands.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import check_docs_commands  # noqa: E402


def make_repo(root, readme_body, extra_docs=None):
    root = Path(root)
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text(readme_body, encoding="utf-8")
    for name, body in (extra_docs or {}).items():
        (root / "docs" / name).write_text(body, encoding="utf-8")
    return root


def run_script(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
    )


class DocumentDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_readme_and_docs_are_scanned_in_order(self):
        make_repo(self.root, "# Demo\n", {"b.md": "# B\n", "a.md": "# A\n"})
        found = check_docs_commands.discover_documents(self.root)
        labels = [path.relative_to(self.root).as_posix() for path in found]
        self.assertEqual(labels, ["README.md", "docs/a.md", "docs/b.md"])

    def test_missing_docs_directory_is_tolerated(self):
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        found = check_docs_commands.discover_documents(self.root)
        self.assertEqual([path.name for path in found], ["README.md"])


class CommandParsingTest(unittest.TestCase):
    def test_continuation_lines_join_into_one_command(self):
        body = "\npython run_slip.py demo \\\n    --db build/x.sqlite\n"
        commands = list(check_docs_commands.logical_commands(body, 10))
        self.assertEqual(len(commands), 1)
        line, command = commands[0]
        self.assertEqual(line, 11)
        self.assertEqual(command, "python run_slip.py demo --db build/x.sqlite")

    def test_continuation_line_number_points_at_the_first_line(self):
        body = "\n\npython a.py \\\n  --x 1\npython b.py\n"
        commands = list(check_docs_commands.logical_commands(body, 1))
        self.assertEqual([line for line, _ in commands], [3, 5])

    def test_comment_and_blank_lines_are_dropped(self):
        body = "\n# a note\n\npython a.py\n"
        commands = list(check_docs_commands.logical_commands(body, 1))
        self.assertEqual([command for _, command in commands], ["python a.py"])

    def test_console_prompt_is_stripped(self):
        self.assertEqual(check_docs_commands.words_of("$ python run_baseline.py"), ["python", "run_baseline.py"])

    def test_non_shell_blocks_are_ignored(self):
        text = "```python\nprint('not a command')\n```\n\n```bash\npython run_baseline.py\n```\n"
        blocks = list(check_docs_commands.fence_blocks(text))
        self.assertEqual([language for language, _, _ in blocks], ["python", "bash"])


class FindingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "docs").mkdir(parents=True, exist_ok=True)
        (self.root / "run_ok.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "build_slip_demo.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "experiments").mkdir()
        (self.root / "experiments" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "experiments" / "run_experiment.py").write_text("", encoding="utf-8")

    def messages(self, body):
        (self.root / "README.md").write_text(f"# Demo\n\n```bash\n{body}\n```\n", encoding="utf-8")
        return [finding.message for finding in check_docs_commands.scan(self.root).findings]

    def test_existing_script_passes(self):
        self.assertEqual(self.messages("python run_ok.py --flag 1"), [])

    def test_missing_script_is_reported(self):
        messages = self.messages("python run_gone.py demo")
        self.assertEqual(messages, ["documented script not found: run_gone.py"])

    def test_missing_local_module_is_reported(self):
        messages = self.messages("python3 -m experiments.run_gone")
        self.assertEqual(messages, ["documented module not found: experiments.run_gone"])

    def test_existing_local_module_passes(self):
        self.assertEqual(self.messages("python3 -m experiments.run_experiment --no-download"), [])

    def test_standard_library_module_is_skipped(self):
        self.assertEqual(self.messages("python3 -m unittest discover -s tests -v"), [])

    def test_missing_builder_path_is_reported(self):
        messages = self.messages("python run_ok.py --builder missing_demo.py --dry-run")
        self.assertEqual(messages, ["--builder path not found: missing_demo.py"])

    def test_existing_builder_path_passes(self):
        self.assertEqual(self.messages("python run_ok.py --builder build_slip_demo.py --dry-run"), [])

    def test_missing_input_and_schedule_paths_are_reported(self):
        messages = self.messages("python run_ok.py --input data/gone.csv --schedule data/gone.json")
        self.assertEqual(messages, [
            "--input path not found: data/gone.csv",
            "--schedule path not found: data/gone.json",
        ])

    def test_equals_form_of_input_option_is_checked(self):
        messages = self.messages("python run_ok.py --input=data/gone.csv")
        self.assertEqual(messages, ["--input path not found: data/gone.csv"])

    def test_output_paths_are_not_required_to_exist(self):
        self.assertEqual(self.messages("python run_ok.py --output-dir build/demo --db build/x.sqlite"), [])

    def test_absolute_home_paths_are_reported_for_each_shell(self):
        for path in (
            "/home/someone/project",
            "/Users/someone/project",
            "/mnt/c/Users/someone/project",
            "/root/project",
            "C:\\Users\\someone\\project",
        ):
            with self.subTest(path=path):
                messages = self.messages(f"cd {path}")
                self.assertTrue(messages, path)
                self.assertIn("absolute home path in a documented command", messages[0])

    def test_relative_cd_is_allowed(self):
        self.assertEqual(self.messages("cd court-and-pitch"), [])

    def test_python_from_stdin_is_not_treated_as_a_script(self):
        self.assertEqual(self.messages("python - <<'PY'\nprint('hi')\nPY"), [])

    def test_line_number_points_inside_the_fence(self):
        (self.root / "docs" / "GUIDE.md").write_text(
            "# Guide\n\n```bash\npython run_ok.py\npython run_gone.py\n```\n", encoding="utf-8"
        )
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        findings = check_docs_commands.scan(self.root).findings
        self.assertEqual([(finding.document, finding.line) for finding in findings],
                         [("docs/GUIDE.md", 5)])


class RealRepositoryTest(unittest.TestCase):
    def test_documented_commands_resolve(self):
        report = check_docs_commands.scan(ROOT)
        self.assertGreaterEqual(len(report.documents), 10)
        self.assertGreater(report.commands, 20)
        self.assertEqual([finding.as_row() for finding in report.findings], [])

    def test_text_output_is_clean_and_reports_counts(self):
        result = run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("commands", result.stdout)
        self.assertIn("0 findings", result.stdout)
        self.assertNotIn("\u2014", result.stdout)
        self.assertNotIn("\u2014", result.stderr)

    def test_json_output_shape(self):
        result = run_script("--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("README.md", payload["documents"])
        self.assertEqual(payload["findings"], [])
        self.assertIsInstance(payload["commands"], int)

    def test_finding_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(tmp, "# Demo\n\n```bash\npython gone.py\n```\n")
            result = run_script("--root", str(root))
        self.assertEqual(result.returncode, 1)
        self.assertIn("documented script not found: gone.py", result.stdout)
        self.assertNotIn("\u2014", result.stdout)

    def test_empty_root_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_script("--root", tmp)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no README.md or docs/", result.stderr)


if __name__ == "__main__":
    unittest.main()
