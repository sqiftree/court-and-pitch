"""Web lifecycle routes: draft freeze, result revisions, and settlement.

The default app stays read only. Ledger writes require the explicit
``allow_ledger_writes`` opt-in, and every write goes through ``SlipStore`` so
frozen slips stay immutable and settlement corrections append revisions.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from courtpitch.slip_store import SlipStore
from courtpitch.webapp import App, Ledger
from run_app import build_parser
from tests.test_slip_freeze import _prepare_sample

ROOT = Path(__file__).resolve().parent.parent
QUOTES = ROOT / "data" / "synthetic_quotes.json"
AS_OF = "2025-09-01T12:00:00+07:00"
CUTOFF = "2025-09-01T05:00:00+00:00"
FROZEN_AT = "2025-09-05T10:00:00+00:00"
FORM = "application/x-www-form-urlencoded"
JSON = "application/json"


class WebSlipLifecycleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "ledger.sqlite"
        _prepare_sample(self.db)

    def app(self, *, writes: bool = False):
        return App(
            ledger=Ledger(path=self.db),
            quotes_path=QUOTES,
            allow_ledger_writes=writes,
        )

    def post_json(self, app, path, payload, cookie=None):
        headers = {"Content-Type": JSON}
        if cookie:
            headers["Cookie"] = cookie
        return app.respond("POST", path, json.dumps(payload).encode("utf-8"), headers)

    def freeze(self, app, cookie):
        status, _headers, raw = self.post_json(
            app,
            "/api/slip/freeze",
            {"cutoff": CUTOFF, "frozen_at": FROZEN_AT},
            cookie,
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        return json.loads(raw)["slip_id"]

    def select_draft(self, app):
        status, headers, _ = app.respond("GET", "/api/basket")
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        for fixture_id, outcome in (("SYN-UP-U1", "H"), ("SYN-UP-U2", "A")):
            status, _headers, raw = app.respond(
                "POST",
                "/api/basket/legs",
                f"action=select&fixture_id={fixture_id}&outcome={outcome}".encode("utf-8"),
                {"Cookie": cookie, "Content-Type": FORM},
            )
            self.assertEqual(status, 200, raw.decode("utf-8"))
        return cookie

    def test_default_app_refuses_ledger_writes_and_reports_read_only(self):
        app = self.app()
        health = json.loads(app.respond("GET", "/api/health")[2])
        self.assertTrue(health["read_only"])
        self.assertNotIn("POST /api/slip/freeze", health["writable"])

        for path, body in (
            ("/api/slip/freeze", b"{}"),
            ("/api/slips/anything/results", b"{}"),
            ("/api/slips/anything/settle", b"{}"),
        ):
            status, headers, raw = app.respond("POST", path, body, {"Content-Type": JSON})
            self.assertEqual(status, 403, path)
            self.assertIn("application/json", headers["Content-Type"])
            error = json.loads(raw)["error"]
            self.assertEqual(error["code"], "writes_disabled", path)
            self.assertEqual(error["detail"]["path"], path)

        with SlipStore(self.db) as store:
            self.assertEqual(store.list_slips(), [])

    def test_opt_in_freeze_writes_reviewed_slip_and_is_idempotent(self):
        app = self.app(writes=True)
        health = json.loads(app.respond("GET", "/api/health")[2])
        self.assertFalse(health["read_only"])
        self.assertIn("POST /api/slip/freeze", health["writable"])

        cookie = self.select_draft(app)
        body = json.dumps({"cutoff": CUTOFF, "frozen_at": FROZEN_AT}).encode("utf-8")
        status, headers, raw = app.respond(
            "POST",
            "/api/slip/freeze",
            body,
            {"Cookie": cookie, "Content-Type": JSON},
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        self.assertIn("application/json", headers["Content-Type"])
        payload = json.loads(raw)
        self.assertTrue(payload["inserted"])
        self.assertFalse(payload["skipped"])
        self.assertEqual(payload["frozen_at"], FROZEN_AT)
        self.assertEqual(payload["cutoff"], CUTOFF)
        self.assertEqual(payload["combined_quote_display"], "3.00")
        self.assertEqual(payload["joint_probability_status"], "not_estimable")
        self.assertEqual(
            [(leg["fixture_id"], leg["outcome"]) for leg in payload["legs"]],
            [("SYN-UP-U1", "H"), ("SYN-UP-U2", "A")],
        )
        slip_id = payload["slip_id"]
        self.assertTrue(slip_id)

        stored = json.loads(app.respond("GET", f"/api/slips/{slip_id}")[2])
        self.assertEqual(stored["combined_quote_display"], "3.00")
        self.assertEqual(
            [(leg["fixture_id"], leg["outcome"], leg["quote_display"]) for leg in stored["legs"]],
            [("SYN-UP-U1", "H", "2.00"), ("SYN-UP-U2", "A", "1.50")],
        )

        status, _headers, raw = app.respond(
            "POST",
            "/api/slip/freeze",
            body,
            {"Cookie": cookie, "Content-Type": JSON},
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        again = json.loads(raw)
        self.assertFalse(again["inserted"])
        self.assertTrue(again["skipped"])
        self.assertEqual(again["slip_id"], slip_id)
        with SlipStore(self.db) as store:
            self.assertEqual(len(store.list_slips()), 1)

    def test_settlement_lifecycle_appends_revisions_through_web_routes(self):
        app = self.app(writes=True)
        cookie = self.select_draft(app)
        slip_id = self.freeze(app, cookie)

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/results",
            {
                "fixture_id": "SYN-UP-U2",
                "result_version": 1,
                "observed_at": "2025-09-07T11:00:00+00:00",
                "status": "void",
                "void_reason": "Match abandoned due to waterlogged pitch",
            },
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        recorded = json.loads(raw)
        self.assertTrue(recorded["inserted"])
        self.assertEqual(recorded["revision"]["fixture_id"], "SYN-UP-U2")

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/settle",
            {"evaluated_at": "2025-09-07T11:05:00+00:00"},
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        first = json.loads(raw)
        self.assertEqual(first["settlement_version"], 1)
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["original_combined_quote_display"], "3.00")
        self.assertIsNone(first["settled_quote_display"])

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/results",
            {
                "fixture_id": "SYN-UP-U1",
                "result_version": 1,
                "observed_at": "2025-09-06T14:00:00+00:00",
                "status": "final",
                "actual_outcome": "H",
                "home_goals": 2,
                "away_goals": 1,
            },
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/settle",
            {"evaluated_at": "2025-09-07T14:05:00+00:00"},
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        second = json.loads(raw)
        self.assertEqual(second["settlement_version"], 2)
        self.assertEqual(second["supersedes_version"], 1)
        self.assertEqual(second["status"], "won")
        self.assertEqual(second["settled_quote_display"], "2.00")
        self.assertEqual(second["original_combined_quote_display"], "3.00")

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/results",
            {
                "fixture_id": "SYN-UP-U1",
                "result_version": 2,
                "supersedes_version": 1,
                "observed_at": "2025-09-07T18:00:00+00:00",
                "status": "final",
                "actual_outcome": "A",
                "home_goals": 1,
                "away_goals": 2,
                "note": "Official match sheet corrected disallowed home goal",
            },
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/settle",
            {"evaluated_at": "2025-09-07T18:05:00+00:00"},
        )
        self.assertEqual(status, 200, raw.decode("utf-8"))
        third = json.loads(raw)
        self.assertEqual(third["settlement_version"], 3)
        self.assertEqual(third["supersedes_version"], 2)
        self.assertEqual(third["status"], "lost")

        detail = json.loads(app.respond("GET", f"/api/slip/{slip_id}")[2])
        self.assertEqual(detail["combined_quote_display"], "3.00")
        self.assertEqual(
            [(leg["fixture_id"], leg["outcome"]) for leg in detail["legs"]],
            [("SYN-UP-U1", "H"), ("SYN-UP-U2", "A")],
        )
        history = json.loads(app.respond("GET", f"/api/slips/{slip_id}/settlement")[2])
        self.assertEqual(history["count"], 3)
        self.assertEqual([row["settlement_version"] for row in history["history"]], [1, 2, 3])
        self.assertEqual([row["status"] for row in history["history"]], ["pending", "won", "lost"])
        self.assertEqual(history["current"]["status"], "lost")
        self.assertEqual(history["frozen_quote_display"], "3.00")

        read_only = self.app()
        status, _headers, page = read_only.respond("GET", f"/slip/{slip_id}/settle")
        self.assertEqual(status, 200)
        text = page.decode("utf-8")
        self.assertIn(">lost<", text)
        self.assertIn(">3.00<", text)
        self.assertIn("v1: pending", text)
        self.assertIn("v2: won", text)
        self.assertIn("v3: lost", text)

        with SlipStore(self.db) as store:
            report = store.load_replay_report(slip_id, settlement_version=2)
            self.assertEqual(report["current_settlement"]["status"], "won")
            self.assertEqual(report["settlement_history"][-1]["status"], "lost")

    def test_freeze_refuses_empty_post_cutoff_and_drifted_drafts(self):
        app = self.app(writes=True)
        status, _headers, raw = self.post_json(
            app, "/api/slip/freeze", {"cutoff": CUTOFF, "frozen_at": FROZEN_AT}
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_freeze")

        cookie = self.select_draft(app)
        status, _headers, raw = self.post_json(
            app,
            "/api/slip/freeze",
            {"cutoff": "2025-09-01T04:00:00+00:00", "frozen_at": FROZEN_AT},
            cookie,
        )
        self.assertEqual(status, 409, raw.decode("utf-8"))
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "freeze_conflict")
        self.assertIn("SYN-UP-U1", error["message"])
        self.assertEqual(error["detail"]["fixture_id"], "SYN-UP-U1")

        status, _headers, raw = self.post_json(
            app,
            "/api/slip/freeze",
            {"cutoff": "not-a-timestamp", "frozen_at": FROZEN_AT},
            cookie,
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_freeze")

        quotes = Path(self._tmp.name) / "quotes.json"
        quotes.write_text(QUOTES.read_text(encoding="utf-8"), encoding="utf-8")
        moving = App(
            ledger=Ledger(path=self.db),
            quotes_path=quotes,
            allow_ledger_writes=True,
        )
        cookie = self.select_draft(moving)
        quotes.write_text(
            quotes.read_text(encoding="utf-8").replace('"2.00"', '"2.10"'),
            encoding="utf-8",
        )
        status, _headers, raw = self.post_json(
            moving,
            "/api/slip/freeze",
            {"cutoff": CUTOFF, "frozen_at": FROZEN_AT},
            cookie,
        )
        self.assertEqual(status, 409, raw.decode("utf-8"))
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "draft_quote_drift")
        self.assertEqual(error["detail"]["fixture_id"], "SYN-UP-U1")
        self.assertEqual(error["detail"]["changes"][0]["old_quote"], "2.00")
        self.assertEqual(error["detail"]["changes"][0]["new_quote"], "2.10")
        with SlipStore(self.db) as store:
            self.assertEqual(store.list_slips(), [])

    def test_html_forms_offer_lifecycle_only_when_writes_enabled(self):
        read_only = self.app()
        cookie = self.select_draft(read_only)
        _, _headers, page = read_only.respond("GET", "/basket", b"", {"Cookie": cookie})
        text = page.decode("utf-8")
        self.assertNotIn('action="/basket/freeze"', text)
        self.assertNotIn("Freeze slip", text)

        app = self.app(writes=True)
        cookie = self.select_draft(app)
        _, _headers, page = app.respond("GET", "/basket", b"", {"Cookie": cookie})
        text = page.decode("utf-8")
        self.assertIn('action="/basket/freeze"', text)
        self.assertIn("Freeze slip", text)

        body = urlencode({"cutoff": CUTOFF, "frozen_at": FROZEN_AT}).encode("utf-8")
        status, headers, _ = app.respond(
            "POST", "/basket/freeze", body, {"Cookie": cookie, "Content-Type": FORM}
        )
        self.assertEqual(status, 303)
        self.assertTrue(headers["Location"].startswith("/slips/"))
        slip_id = headers["Location"][len("/slips/") :]

        _, _headers, page = app.respond("GET", f"/slips/{slip_id}")
        text = page.decode("utf-8")
        self.assertIn(f'action="/slips/{slip_id}/results"', text)
        self.assertIn(f'action="/slips/{slip_id}/settle"', text)
        self.assertIn("Record result", text)
        self.assertIn("Settle slip", text)

        result_body = urlencode(
            {
                "fixture_id": "SYN-UP-U2",
                "result_version": "1",
                "observed_at": "2025-09-07T11:00:00+00:00",
                "status": "void",
                "void_reason": "Match abandoned due to waterlogged pitch",
            }
        ).encode("utf-8")
        status, headers, _ = app.respond(
            "POST",
            f"/slips/{slip_id}/results",
            result_body,
            {"Content-Type": FORM},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], f"/slips/{slip_id}/settlement")

        settle_body = urlencode({"evaluated_at": "2025-09-07T11:05:00+00:00"}).encode(
            "utf-8"
        )
        status, headers, _ = app.respond(
            "POST", f"/slips/{slip_id}/settle", settle_body, {"Content-Type": FORM}
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], f"/slips/{slip_id}/settlement")
        _, _headers, page = app.respond("GET", f"/slips/{slip_id}/settlement")
        text = page.decode("utf-8")
        self.assertIn(">pending<", text)
        self.assertIn(f'action="/slips/{slip_id}/settle"', text)

        _, _headers, page = read_only.respond("GET", f"/slips/{slip_id}/settlement")
        text = page.decode("utf-8")
        self.assertNotIn(f'action="/slips/{slip_id}/settle"', text)
        _, _headers, page = read_only.respond("GET", f"/slips/{slip_id}")
        self.assertNotIn("Record result", page.decode("utf-8"))

    def test_run_app_requires_opt_in_flag_for_ledger_writes(self):
        parser = build_parser()
        default = parser.parse_args([])
        self.assertFalse(default.allow_ledger_writes)
        chosen = parser.parse_args(["--allow-ledger-writes"])
        self.assertTrue(chosen.allow_ledger_writes)
        self.assertIn("opt in", parser.format_help().lower())

    def test_result_and_settle_validation_and_conflicts(self):
        app = self.app(writes=True)
        cookie = self.select_draft(app)
        slip_id = self.freeze(app, cookie)

        status, _headers, raw = self.post_json(
            app, "/api/slips/missing/results", {"fixture_id": "SYN-UP-U1"}
        )
        self.assertEqual(status, 404, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "unknown_slip")
        status, _headers, raw = self.post_json(
            app, "/api/slips/missing/settle", {"evaluated_at": FROZEN_AT}
        )
        self.assertEqual(status, 404, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "unknown_slip")

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/results",
            {
                "fixture_id": "SYN-UP-U9",
                "result_version": 1,
                "observed_at": FROZEN_AT,
                "status": "pending",
            },
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "bad_result")
        self.assertEqual(error["detail"]["field"], "fixture_id")

        status, _headers, raw = self.post_json(
            app,
            f"/api/slips/{slip_id}/results",
            {
                "fixture_id": "SYN-UP-U1",
                "result_version": 1,
                "observed_at": FROZEN_AT,
                "status": "bogus",
            },
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_result")

        base = {
            "fixture_id": "SYN-UP-U1",
            "result_version": 1,
            "observed_at": FROZEN_AT,
            "status": "pending",
        }
        status, _headers, raw = self.post_json(app, f"/api/slips/{slip_id}/results", base)
        self.assertEqual(status, 200, raw.decode("utf-8"))
        self.assertTrue(json.loads(raw)["inserted"])
        status, _headers, raw = self.post_json(app, f"/api/slips/{slip_id}/results", base)
        self.assertEqual(status, 200, raw.decode("utf-8"))
        repeat = json.loads(raw)
        self.assertFalse(repeat["inserted"])
        self.assertTrue(repeat["skipped"])

        conflict = dict(base, status="final", actual_outcome="H")
        status, _headers, raw = self.post_json(app, f"/api/slips/{slip_id}/results", conflict)
        self.assertEqual(status, 409, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "settlement_conflict")

        no_supersedes = dict(
            base,
            result_version=2,
            status="final",
            actual_outcome="H",
        )
        status, _headers, raw = self.post_json(
            app, f"/api/slips/{slip_id}/results", no_supersedes
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_result")

        status, _headers, raw = self.post_json(
            app, f"/api/slips/{slip_id}/settle", {"evaluated_at": "yesterday"}
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "bad_evaluation")
        self.assertEqual(error["detail"]["field"], "evaluated_at")

        status, _headers, raw = app.respond(
            "POST",
            f"/api/slips/{slip_id}/settle",
            b"evaluated_at=x",
            {"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "unsupported_media_type")

        status, _headers, raw = app.respond(
            "POST",
            f"/api/slips/{slip_id}/settle",
            b"{not json",
            {"Content-Type": JSON},
        )
        self.assertEqual(status, 400, raw.decode("utf-8"))
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_json")


if __name__ == "__main__":
    unittest.main()
