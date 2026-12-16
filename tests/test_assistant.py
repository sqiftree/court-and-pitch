"""Acceptance tests for the read-only forecast assistant.

The assistant answers questions about one frozen match report. It must not
invent probabilities or sources: every answer either quotes a field of the
report and cites it, or abstains because the report has no evidence.
"""

from __future__ import annotations

import unittest

from courtpitch.assistant import answer_question, citation_anchor, suggested_questions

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

    def test_citation_anchor_and_links_are_deterministic(self):
        self.assertEqual(citation_anchor("prediction.probs.H"), "evidence-prediction-probs-H")
        self.assertEqual(citation_anchor("run.snapshot_hash"), "evidence-run-snapshot_hash")
        result = _ask("What is the home win probability?")
        self.assertEqual(
            result["citation_links"],
            [{"field": "prediction.probs.H", "href": "#evidence-prediction-probs-H"}],
        )
        abstained = _ask("tell me about injuries")
        self.assertEqual(abstained["citation_links"], [])

    def test_schedule_revision_question_cites_schedule(self):
        data_with_later = {
            **DATA,
            "schedule": {
                "revision": 1,
                "status": "scheduled",
                "later_revisions": [{"revision": 2, "status": "postponed"}],
            },
        }
        result = answer_question("what is the schedule revision?", data_with_later)
        self.assertFalse(result["abstain"])
        self.assertIn("revision 1", result["answer"])
        self.assertIn("schedule.revision", result["citations"])
        self.assertIn("schedule.later_revisions", result["citations"])


SLIP_DRAFT_DATA = {
    "marker": "courtpitch-synthetic-parlay-slip",
    "run": {
        "snapshot_hash": "0b91a65db898",
        "mode": "synthetic",
        "as_of": "2025-09-01T05:00:00+00:00",
        "replay": True,
        "status_note": "Synthetic replay.",
    },
    "quote_meta": {
        "source": "synthetic-sample",
        "quote_version": "v1",
        "observed_at": "2025-09-01T04:55:00+00:00",
        "market_rule": "Football 1X2 normal time plus injury time",
    },
    "fixtures": [
        {
            "fixture_id": "SYN-UP-U1",
            "kickoff": "2025-09-06T12:00:00+00:00",
            "home": "Alpha",
            "away": "Gamma",
            "prediction_id": "c3a02b974b4a",
            "probs": {"H": 0.375, "D": 0.25, "A": 0.375},
            "history_size": 5,
            "schedule_revision": 1,
            "quotes": {
                "H": {"decimal_quote": "2.00", "decimal_quote_exact": "2.00"},
                "D": {"decimal_quote": "3.20", "decimal_quote_exact": "3.20"},
                "A": {"decimal_quote": "4.10", "decimal_quote_exact": "4.10"},
            },
        },
        {
            "fixture_id": "SYN-UP-U2",
            "kickoff": "2025-09-07T09:00:00+00:00",
            "home": "Beta",
            "away": "Delta",
            "prediction_id": "9f11bc02aa10",
            "probs": {"H": 0.375, "D": 0.25, "A": 0.375},
            "history_size": 5,
            "schedule_revision": 1,
            "quotes": {
                "H": {"decimal_quote": "2.80", "decimal_quote_exact": "2.80"},
                "D": {"decimal_quote": "3.10", "decimal_quote_exact": "3.10"},
                "A": {"decimal_quote": "1.50", "decimal_quote_exact": "1.50"},
            },
        },
    ],
    "replay_report": None,
}

SLIP_REPLAY_DATA = {
    **SLIP_DRAFT_DATA,
    "replay_report": {
        "slip": {
            "slip_id": "800553ab143f",
            "cutoff": "2025-09-01T05:00:00+00:00",
            "frozen_at": "2025-09-05T10:00:00+00:00",
            "combined_quote_display": "3.00",
            "joint_probability": None,
            "joint_probability_status": "not_estimable",
            "joint_probability_bounds": [0.0, 0.375],
        },
        "current_settlement": {
            "settlement_version": 2,
            "status": "won",
            "settled_quote_display": "2.00",
            "legs": [
                {
                    "fixture_id": "SYN-UP-U1",
                    "status": "won",
                    "actual_outcome": "H",
                    "void_reason": None,
                },
                {
                    "fixture_id": "SYN-UP-U2",
                    "status": "void",
                    "actual_outcome": None,
                    "void_reason": "Match abandoned due to waterlogged pitch",
                },
            ],
        },
        "settlement_history": [
            {"settlement_version": 1, "status": "pending", "settled_quote_display": None},
            {"settlement_version": 2, "status": "won", "settled_quote_display": "2.00"},
        ],
    },
}


class TestSlipReportAssistant(unittest.TestCase):
    def test_multi_fixture_probabilities_and_single_fixture_lookup(self):
        all_probs = answer_question("What are the frozen probabilities?", SLIP_DRAFT_DATA)
        self.assertFalse(all_probs["abstain"])
        self.assertIn("Alpha vs Gamma", all_probs["answer"])
        self.assertIn("Beta vs Delta", all_probs["answer"])
        self.assertIn("fixtures.SYN-UP-U1.probs.H", all_probs["citations"])
        self.assertIn("fixtures.SYN-UP-U2.probs.A", all_probs["citations"])

        delta_win = answer_question("What is the Delta win probability?", SLIP_DRAFT_DATA)
        self.assertFalse(delta_win["abstain"])
        self.assertIn("37.50%", delta_win["answer"])
        self.assertEqual(delta_win["citations"], ["fixtures.SYN-UP-U2.probs.A"])

    def test_synthetic_quotes_and_missing_quote_handling(self):
        quotes = answer_question("What are the synthetic quotes?", SLIP_DRAFT_DATA)
        self.assertFalse(quotes["abstain"])
        self.assertIn("2.00", quotes["answer"])
        self.assertIn("1.50", quotes["answer"])
        self.assertIn("fixtures.SYN-UP-U1.quotes.H", quotes["citations"])
        self.assertIn("quote_meta.source", quotes["citations"])

    def test_settlement_abstains_when_no_frozen_slip_is_present(self):
        draft_settle = answer_question("What is the slip settlement status?", SLIP_DRAFT_DATA)
        self.assertTrue(draft_settle["abstain"])
        self.assertEqual(draft_settle["citations"], [])

        draft_joint = answer_question("What is the combined win probability?", SLIP_DRAFT_DATA)
        self.assertTrue(draft_joint["abstain"])
        self.assertEqual(draft_joint["citations"], [])

    def test_settlement_void_and_joint_bounds_on_replay_report(self):
        settled = answer_question("What is the slip settlement status?", SLIP_REPLAY_DATA)
        self.assertFalse(settled["abstain"])
        self.assertIn("won", settled["answer"])
        self.assertIn("3.00", settled["answer"])
        self.assertIn("2.00", settled["answer"])
        self.assertIn("replay_report.slip.slip_id", settled["citations"])
        self.assertIn("replay_report.current_settlement.status", settled["citations"])
        self.assertIn("replay_report.slip.combined_quote_display", settled["citations"])
        self.assertIn(
            "replay_report.current_settlement.settled_quote_display",
            settled["citations"],
        )

        void_ans = answer_question("Why was a leg void?", SLIP_REPLAY_DATA)
        self.assertFalse(void_ans["abstain"])
        self.assertIn("waterlogged pitch", void_ans["answer"])
        self.assertIn("replay_report.legs.SYN-UP-U2", void_ans["citations"])

        joint = answer_question("What is the combined win probability?", SLIP_REPLAY_DATA)
        self.assertFalse(joint["abstain"])
        self.assertIn("not estimable", joint["answer"].lower())
        self.assertIn("37.50%", joint["answer"])
        self.assertIn("replay_report.slip.joint_probability_status", joint["citations"])

    def test_slip_suggested_questions_are_answerable_in_both_modes(self):
        for payload in (SLIP_DRAFT_DATA, SLIP_REPLAY_DATA):
            for question in suggested_questions(payload):
                res = answer_question(question, payload)
                self.assertFalse(res["abstain"], question)
                self.assertTrue(res["citation_links"], question)

    def test_slip_assistant_abstains_without_evidence(self):
        for q in (
            "Are there any injuries for Alpha?",
            "How much should I stake on this parlay?",
            "who will win Real Madrid vs Barcelona?",
        ):
            res = answer_question(q, SLIP_REPLAY_DATA)
            self.assertTrue(res["abstain"], q)
            self.assertEqual(res["citations"], [])
            self.assertEqual(res["citation_links"], [])


if __name__ == "__main__":
    unittest.main()