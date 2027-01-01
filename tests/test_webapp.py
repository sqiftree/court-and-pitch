"""The web surface must show what the ledger froze, and nothing else.

The parity test is the important one: the same run is rendered twice, once
as CLI text through ``run_forecast.py --json`` and once through the HTTP
layer, and the numbers are compared. A web layer that recomputes instead of
reading would fail that comparison as soon as the code and the ledger drift.
"""

import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from courtpitch.parlay import ParlaySlip
from courtpitch.webapp import App, Ledger, WebAppError, check_bind, make_server
from decimal import Decimal

ROOT = Path(__file__).resolve().parent.parent
INPUT = ROOT / "data" / "synthetic_upcoming.json"
AS_OF = "2025-09-01T12:00:00+07:00"


def run_cli(db, extra=()):
    cmd = [
        sys.executable,
        str(ROOT / "run_forecast.py"),
        "--input",
        str(INPUT),
        "--as-of",
        AS_OF,
        "--db",
        str(db),
        *extra,
    ]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError(f"CLI failed: {result.stderr}")
    return result.stdout


class WebAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "ledger.sqlite"
        json_db = Path(cls.tmp.name) / "parity.sqlite"
        cls.cli = json.loads(run_cli(json_db, ["--json"]))
        run_cli(cls.db)
        cls.app = App(ledger=Ledger(path=cls.db))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def get(self, path, app=None):
        status, headers, body = (app or self.app).respond("GET", path)
        return status, headers, body.decode("utf-8")

    def test_health_reports_identity_and_mode(self):
        status, headers, body = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "synthetic")
        self.assertTrue(payload["read_only"])
        self.assertTrue(payload["db_exists"])

    def test_index_renders_mode_and_fixtures(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn("mode: synthetic", body)
        self.assertIn("Alpha", body)
        self.assertIn("Gamma", body)

    def test_index_has_no_external_dependency(self):
        _, _, body = self.get("/")
        self.assertNotIn("http://", body)
        self.assertNotIn("https://", body)
        self.assertNotIn("//cdn", body)
        self.assertNotIn("<script", body.lower())

    def test_every_get_returns_valid_json(self):
        _, _, fixtures = self.get("/api/fixtures")
        listed = json.loads(fixtures)["fixtures"]
        self.assertEqual(len(listed), 2)
        for fixture in listed:
            status, _, body = self.get(f"/api/report/{fixture['prediction_id']}")
            self.assertEqual(status, 200)
            report = json.loads(body)
            self.assertEqual(
                [row["outcome"] for row in report["prediction"]["outcomes"]], ["H", "D", "A"]
            )

    def test_fixtures_are_ordered_by_kickoff(self):
        _, _, body = self.get("/api/fixtures")
        payload = json.loads(body)
        kickoffs = [row["kickoff"] for row in payload["fixtures"]]
        self.assertEqual(kickoffs, sorted(kickoffs))
        self.assertEqual(payload["mode"], "synthetic")
        self.assertEqual(payload["as_of"], self.cli["as_of"])
        self.assertEqual(payload["snapshot_hash"], self.cli["snapshot_hash"])

    def test_report_numbers_match_the_cli_output(self):
        for item in self.cli["upcoming"]:
            _, _, body = self.get(f"/api/report/{item['prediction_id']}")
            report = json.loads(body)
            shown = {row["outcome"]: row["probability"] for row in report["prediction"]["outcomes"]}
            for outcome in ("H", "D", "A"):
                self.assertAlmostEqual(shown[outcome], item["probs"][outcome], places=9)
            self.assertEqual(report["prediction"]["history_size"], item["history_size"])
            self.assertEqual(report["prediction"]["snapshot_hash"], self.cli["snapshot_hash"])
            self.assertEqual(report["provenance"]["as_of"], self.cli["as_of"])

    def test_report_html_carries_the_same_numbers(self):
        item = self.cli["upcoming"][0]
        status, _, body = self.get(f"/report/{item['prediction_id']}")
        self.assertEqual(status, 200)
        for outcome in ("H", "D", "A"):
            self.assertIn(f"{item['probs'][outcome]:.6f}", body)
        self.assertIn(self.cli["snapshot_hash"], body)

    def test_unknown_prediction_is_404_with_reason(self):
        status, headers, body = self.get("/api/report/does-not-exist")
        self.assertEqual(status, 404)
        error = json.loads(body)["error"]
        self.assertEqual(error["code"], "unknown_prediction")
        self.assertEqual(error["detail"]["prediction_id"], "does-not-exist")

    def test_unknown_route_is_404(self):
        status, _, body = self.get("/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "unknown_route")

    def test_write_methods_are_refused(self):
        status, _, body = self.app.respond("POST", "/api/fixtures", b"{}")
        self.assertEqual(status, 405)
        self.assertEqual(json.loads(body)["error"]["code"], "method_not_allowed")

    def test_ledger_without_file_renders_empty_state(self):
        app = App(ledger=Ledger(path=Path(self.tmp.name) / "absent.sqlite"))
        status, _, body = app.respond("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("ledger unavailable", body.decode("utf-8"))
        status, _, body = app.respond("GET", "/api/fixtures")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "ledger_missing")

    def test_non_loopback_bind_is_refused(self):
        with self.assertRaises(WebAppError) as caught:
            check_bind("0.0.0.0")
        self.assertEqual(caught.exception.code, "non_loopback_refused")
        check_bind("0.0.0.0", allow_non_loopback=True)
        check_bind("127.0.0.1")

    def test_rendered_html_has_no_em_dash(self):
        pages = ["/", "/fixtures"]
        _, _, fixtures = self.get("/api/fixtures")
        for row in json.loads(fixtures)["fixtures"]:
            pages.append(f"/report/{row['prediction_id']}")
        for page in pages:
            status, _, body = self.get(page)
            self.assertEqual(status, 200, page)
            self.assertNotIn("\u2014", body, page)

    def test_server_answers_over_a_real_socket(self):
        server = make_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[0], server.server_address[1]
            with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=10) as reply:
                self.assertEqual(reply.status, 200)
                self.assertIn("application/json", reply.headers["Content-Type"])
                payload = json.loads(reply.read().decode("utf-8"))
                self.assertTrue(payload["ok"])
            with urllib.request.urlopen(f"http://{host}:{port}/", timeout=10) as reply:
                self.assertIn("Court and Pitch", reply.read().decode("utf-8"))
            try:
                urllib.request.urlopen(f"http://{host}:{port}/missing", timeout=10)
            except urllib.error.HTTPError as failure:
                self.assertEqual(failure.code, 404)
                failure.close()
            else:
                self.fail("missing route did not return 404")
        finally:
            server.shutdown()
            server.server_close()

    def test_prd_v1_is_linked_and_clean(self):
        text = (ROOT / "docs" / "PRD-v1.md").read_text(encoding="utf-8")
        self.assertNotIn("\u2014", text)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/PRD-v1.md", readme)
        self.assertRegex(text, re.compile(r"^## 4\. The single app surface", re.MULTILINE))

    def test_slip_routes_read_the_frozen_row(self):
        """The slip screen must echo the stored quote, not recompute it."""
        from tests.test_slip_freeze import _prepare_sample

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            _forecast, options, _quotes = _prepare_sample(db)
            slip = ParlaySlip()
            slip.select(options[0], "H")
            slip.select(options[1], "A")
            slip.mark_reviewed()
            from courtpitch.slip_store import SlipStore

            with SlipStore(db) as store:
                frozen = store.freeze_slip(
                    slip,
                    cutoff="2025-09-01T05:00:00Z",
                    frozen_at="2025-09-01T05:00:00Z",
                ).slip

            app = App(ledger=Ledger(path=db))
            listed = app.slips()
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["slips"][0]["combined_quote_display"], frozen.combined_quote_display)

            detail = app.slip(frozen.slip_id)
            self.assertEqual(detail["combined_quote_exact"], frozen.combined_quote_exact)
            self.assertEqual(detail["joint_probability_status"], frozen.joint_probability_status)
            self.assertEqual(
                [(leg["fixture_id"], leg["outcome"], leg["quote_display"]) for leg in detail["legs"]],
                [(leg.fixture_id, leg.outcome, leg.quote_display) for leg in frozen.legs],
            )

            status, headers, body = app.respond("GET", f"/api/slips/{frozen.slip_id}")
            self.assertEqual(status, 200)
            self.assertIn("application/json", headers["Content-Type"])
            self.assertEqual(json.loads(body.decode("utf-8"))["combined_quote_display"], "3.00")

            status, _headers, html_body = app.respond("GET", f"/slips/{frozen.slip_id}")
            self.assertEqual(status, 200)
            page = html_body.decode("utf-8")
            self.assertIn(">3.00<", page)
            self.assertIn("not_estimable", page)
            self.assertNotIn("settled", page.lower())

            status, _headers, index = app.respond("GET", "/slips")
            self.assertEqual(status, 200)
            self.assertIn(frozen.slip_id[:12], index.decode("utf-8"))

    def test_settlement_screen_reads_the_stored_revision(self):
        """The follow screen echoes the settlement row the CLI wrote.

        A postponed result must stay pending, and the frozen quote must
        survive the page unchanged. Nothing here calls the settlement math.
        """
        from courtpitch.settlement import MatchResultRevision
        from courtpitch.slip_store import SlipStore
        from tests.test_slip_settlement import _freeze_alpha_delta

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            frozen = _freeze_alpha_delta(db)
            postponed = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-03T03:00:00+00:00",
                status="postponed",
                actual_outcome=None,
            )
            with SlipStore(db) as store:
                store.record_result(postponed)
                store.settle_slip(frozen.slip_id, evaluated_at="2025-09-03T04:00:00+00:00")

            app = App(ledger=Ledger(path=db))
            payload = app.settlement(frozen.slip_id)
            self.assertEqual(payload["count"], 1)
            current = payload["current"]
            self.assertEqual(current["settlement_version"], 1)
            self.assertEqual(current["status"], "pending")
            self.assertEqual(current["original_combined_quote_display"], frozen.combined_quote_display)
            self.assertIsNone(current["settled_quote_display"])
            by_fixture = {leg["fixture_id"]: leg["status"] for leg in current["legs"]}
            self.assertEqual(by_fixture["SYN-UP-U1"], "pending")
            self.assertEqual(by_fixture["SYN-UP-U2"], "pending")

            status, headers, body = app.respond("GET", f"/api/slips/{frozen.slip_id}/settlement")
            self.assertEqual(status, 200)
            self.assertIn("application/json", headers["Content-Type"])
            echoed = json.loads(body.decode("utf-8"))
            self.assertEqual(echoed["current"]["original_combined_quote_display"], "3.00")

            status, _headers, page = app.respond("GET", f"/slips/{frozen.slip_id}/settlement")
            text = page.decode("utf-8")
            self.assertEqual(status, 200)
            self.assertIn(">pending<", text)
            self.assertIn("postponed", text)
            self.assertIn(">3.00<", text)
            self.assertNotIn(">lost<", text)

    def test_settlement_screen_without_a_revision_says_so(self):
        from tests.test_slip_settlement import _freeze_alpha_delta

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            frozen = _freeze_alpha_delta(db)
            app = App(ledger=Ledger(path=db))
            payload = app.settlement(frozen.slip_id)
            self.assertEqual(payload["count"], 0)
            self.assertIsNone(payload["current"])
            status, _headers, page = app.respond("GET", f"/slips/{frozen.slip_id}/settlement")
            self.assertEqual(status, 200)
            self.assertIn("no settlement recorded", page.decode("utf-8"))

    def test_settlement_screen_echoes_the_frozen_quote_verbatim(self):
        """The displayed frozen quote is the stored one, not a recomputed one.

        The fixture freezes 1.50 x 2.50, which is 3.75, not the 3.00 the
        other test happens to use. A page that rebuilt the quote from the
        legs would still pass the other test and fail this one.
        """
        from courtpitch.settlement import MatchResultRevision
        from courtpitch.slip_store import SlipStore
        from tests.test_slip_settlement import _freeze_alpha_delta

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            frozen = _freeze_alpha_delta(db, quote_u1=Decimal("1.50"), quote_u2=Decimal("2.50"))
            played = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-03T03:00:00+00:00",
                status="final",
                actual_outcome="H",
                home_goals=2,
                away_goals=0,
            )
            with SlipStore(db) as store:
                store.record_result(played)
                store.settle_slip(frozen.slip_id, evaluated_at="2025-09-03T04:00:00+00:00")

            app = App(ledger=Ledger(path=db))
            payload = app.settlement(frozen.slip_id)
            self.assertEqual(payload["frozen_quote_display"], frozen.combined_quote_display)
            self.assertEqual(payload["current"]["original_combined_quote_display"], "3.75")
            status, _headers, page = app.respond("GET", f"/slips/{frozen.slip_id}/settlement")
            text = page.decode("utf-8")
            self.assertEqual(status, 200)
            self.assertIn(">3.75<", text)
            self.assertNotIn(">3.00<", text)

    def test_settlement_screen_refuses_a_corrupt_payload(self):
        """A settlement row whose payload is not JSON is an error, not silence."""
        from tests.test_slip_settlement import _freeze_alpha_delta

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            frozen = _freeze_alpha_delta(db)
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "INSERT INTO settlement_revisions ("
                    "slip_id, settlement_version, supersedes_version, evaluated_at, "
                    "status, original_combined_quote_display, settled_quote_display, "
                    "result_versions, payload"
                    ") VALUES (?, 1, NULL, ?, 'pending', '3.00', NULL, '{}', ?)",
                    (frozen.slip_id, "2025-09-03T04:00:00+00:00", "{not json"),
                )
            app = App(ledger=Ledger(path=db))
            status, headers, body = app.respond("GET", f"/api/slips/{frozen.slip_id}/settlement")
            self.assertEqual(status, 500)
            self.assertIn("application/json", headers["Content-Type"])
            echoed = json.loads(body.decode("utf-8"))
            self.assertEqual(echoed["error"]["code"], "settlement_unreadable")
            self.assertIn(frozen.slip_id, echoed["error"]["message"])

    def test_settlement_screen_echoes_stored_leg_labels(self):
        """Won and void labels come from the stored revision, not a recompute.

        The fixture records Delta as void and Alpha as won, so the page must
        show both labels and the settled quote the ledger wrote. A page that
        re-ran the rules would still pass the pending test above.
        """
        from courtpitch.settlement import MatchResultRevision
        from courtpitch.slip_store import SlipStore
        from tests.test_slip_settlement import _freeze_alpha_delta

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            frozen = _freeze_alpha_delta(db)
            voided = MatchResultRevision(
                fixture_id="SYN-UP-U2",
                result_version=1,
                observed_at="2025-09-07T11:00:00+00:00",
                status="void",
                actual_outcome=None,
                void_reason="Match abandoned due to waterlogged pitch",
            )
            won = MatchResultRevision(
                fixture_id="SYN-UP-U1",
                result_version=1,
                observed_at="2025-09-06T14:00:00+00:00",
                status="final",
                actual_outcome="H",
                home_goals=2,
                away_goals=1,
            )
            with SlipStore(db) as store:
                store.record_result(voided)
                store.record_result(won)
                outcome = store.settle_slip(frozen.slip_id, evaluated_at="2025-09-07T12:00:00+00:00")

            app = App(ledger=Ledger(path=db))
            payload = app.settlement(frozen.slip_id)
            self.assertEqual(payload["current"]["status"], "won")
            self.assertEqual(payload["current"]["settled_quote_display"], outcome.settlement.settled_quote_display)
            by_fixture = {leg["fixture_id"]: leg for leg in payload["current"]["legs"]}
            self.assertEqual(by_fixture["SYN-UP-U1"]["status"], "won")
            self.assertEqual(by_fixture["SYN-UP-U2"]["status"], "void")
            self.assertEqual(
                by_fixture["SYN-UP-U2"]["void_reason"],
                "Match abandoned due to waterlogged pitch",
            )

            status, _headers, page = app.respond("GET", f"/slips/{frozen.slip_id}/settlement")
            text = page.decode("utf-8")
            self.assertEqual(status, 200)
            self.assertIn(">won<", text)
            self.assertIn(">void<", text)
            self.assertIn("waterlogged pitch", text)
            self.assertIn(f"settled quote {outcome.settlement.settled_quote_display}", text)

    def test_slip_routes_on_a_ledger_without_slip_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite"
            run_cli(db)
            app = App(ledger=Ledger(path=db))
            self.assertEqual(app.slips(), {"slips": [], "count": 0})
            with self.assertRaises(WebAppError) as raised:
                app.slip("does-not-exist")
            self.assertEqual(raised.exception.status, 404)
            self.assertEqual(raised.exception.code, "unknown_slip")


if __name__ == "__main__":
    unittest.main()