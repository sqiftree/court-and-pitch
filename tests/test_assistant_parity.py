"""Parity test: the in-page assistant must answer like the Python module.

The report page ships ``courtpitch/assistant_page.js`` so it works offline.
This test runs that file under node with the same payload and compares the
answers with ``courtpitch.assistant``, so the two implementations cannot
drift apart silently. Skipped when node is unavailable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from courtpitch.assistant import answer_question, suggested_questions

JS_PATH = Path(__file__).resolve().parents[1] / "courtpitch" / "assistant_page.js"

DATA = {
    "marker": "courtpitch-synthetic-match-report",
    "fixture": {
        "fixture_id": "SYN-UP-U1",
        "kickoff": "2025-09-01T12:00:00+07:00",
        "home": "Alpha",
        "away": "Gamma",
    },
    "prediction": {
        "prediction_id": "c3a02b97",
        "probs": {"H": 0.375, "D": 0.25, "A": 0.375},
        "history_size": 5,
    },
    "run": {
        "snapshot_hash": "0b91a65d",
        "mode": "cash",
        "as_of": "2025-09-01T12:00:00+07:00",
        "replay": False,
        "status_note": "",
    },
    "schedule": {"revision": 1, "status": "named"},
}

QUESTIONS = [
    "What is the home win probability?",
    "draw chance",
    "away win chance",
    "what are the frozen probabilities",
    "which fixture is this?",
    "what is the cutoff?",
    "snapshot hash",
    "how many matches are in history?",
    "mode",
    "what mode is this run?",
    "what is the away chance",
    "give me the home odds",
    "WHAT IS THE HOME WIN PROBABILITY?!",
    "who will win the world cup in 2030?",
    "   ",
    "tell me about injuries",
]


def _node() -> str:
    path = shutil.which("node")
    if not path:
        raise unittest.SkipTest("node is not installed")
    return path


def _run_node(questions: list) -> list:
    harness = (
        "const assistant = require(%s);\n"
        "const data = %s;\n"
        "const questions = %s;\n"
        "process.stdout.write(JSON.stringify(questions.map(q => assistant.answer(q, data))));\n"
    ) % (
        json.dumps(str(JS_PATH)),
        json.dumps(DATA),
        json.dumps(questions),
    )
    proc = subprocess.run(
        [_node(), "-e", harness],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


class TestJsPythonParity(unittest.TestCase):
    def test_same_answers(self):
        js_answers = _run_node(QUESTIONS)
        self.assertEqual(len(js_answers), len(QUESTIONS))
        for question, js in zip(QUESTIONS, js_answers):
            with self.subTest(question=question):
                py = answer_question(question, DATA)
                self.assertEqual(js.get("abstain"), py["abstain"])
                self.assertEqual(js.get("answer"), py["answer"])
                self.assertEqual(js.get("citations"), py["citations"])

    def test_suggested_questions_still_parity(self):
        js_answers = _run_node(suggested_questions())
        for question, js in zip(suggested_questions(), js_answers):
            with self.subTest(question=question):
                self.assertEqual(js.get("answer"), answer_question(question, DATA)["answer"])


if __name__ == "__main__":
    unittest.main()