"""Acceptance tests for the read-only forecast assistant.

The assistant answers questions about one frozen match report. It must not
invent probabilities or sources: every answer either quotes a field of the
report and cites it, or abstains because the report has no evidence.
"""

from __future__ import annotations

import unittest

from courtpitch.assistant import answer_question, suggested_questions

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


def _ask(question: str):
    return answer_question(question, DATA)


class TestAnswerQuestion(unittest.TestCase):
    def test_home_win_probability(self):
        result = _ask("What is the home win probability?")
        self.assertFalse(result["abstain"])
        self.assertIn("37.50%", result["answer"])
        self.assertIn("prediction.probs.H", result["citations"])

    def test_draw_and_away_probability(self):
        self.assertIn("25.00%", _ask("draw chance")["answer"])
        self.assertIn("37.50%", _ask("away win chance")["answer"])

    def test_fixture_names(self):
        result = _ask("which fixture is this?")
        self.assertIn("Alpha vs Gamma", result["answer"])
        self.assertIn("SYN-UP-U1", result["answer"])

    def test_cutoff_and_snapshot(self):
        self.assertIn("2025-09-01T12:00:00+07:00", _ask("what is the cutoff?")["answer"])
        self.assertIn("0b91a65d", _ask("snapshot hash")["answer"])

    def test_history_size(self):
        self.assertIn("5", _ask("how many matches are in history?")["answer"])

    def test_case_insensitive_and_punctuation(self):
        self.assertFalse(_ask("WHAT IS THE HOME WIN PROBABILITY?!")["abstain"])

    def test_unknown_question_abstains(self):
        result = _ask("who will win the world cup in 2030?")
        self.assertTrue(result["abstain"])
        self.assertEqual(result["citations"], [])

    def test_empty_question_abstains(self):
        self.assertTrue(_ask("   ")["abstain"])

    def test_answer_is_grounded_in_report_fields(self):
        result = _ask("mode")
        self.assertIn("cash", result["answer"])
        self.assertIn("run.mode", result["citations"])

    def test_suggested_questions_are_answerable(self):
        for question in suggested_questions():
            self.assertFalse(_ask(question)["abstain"], question)


if __name__ == "__main__":
    unittest.main()