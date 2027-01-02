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

from courtpitch.jobs import JobConfig, JobStore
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

    def test_w5_reports_have_resolvable_citations(self):
        from courtpitch.assistant import suggested_questions
        self.assertIn('href="/ask"', self.get("/")[2])
        self.assertEqual(self.get("/ask")[0], 200)
        for question in suggested_questions():
            self.assertIn(f'<button name="question" value="{question}"', self.get("/ask")[2])
        before = self.db.read_bytes()
        for fixture in self.app.ledger.fixtures()["fixtures"]:
            pid = fixture["prediction_id"]
            for question in suggested_questions():
                body = json.dumps(dict(prediction_id=pid, question=question)).encode()
                status, _, raw = self.app.respond("POST", "/api/ask", body,
                                                  {"Content-Type": "application/json"})
                self.assertEqual(status, 200, raw)
                result = json.loads(raw)
                self.assertFalse(result["abstain"], question)
                self.assertTrue(result["citations"])
                for link in result["citation_links"]:
                    self.assertEqual(link["href"], "/report/" + pid)
                    self.assertEqual(self.get(link["href"])[0], 200)
        self.assertEqual(self.db.read_bytes(), before)

    def test_w5_abstains_and_validates_context(self):
        pid = self.app.ledger.fixtures()["fixtures"][0]["prediction_id"]
        body = f"prediction_id={pid}&question=Who+is+injured%3F%3Cscript%3E".encode()
        status, _, raw = self.app.respond("POST", "/api/ask", body)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["abstain"])
        page = self.app.respond("POST", "/ask", body)[2]
        self.assertIn(b"&lt;script&gt;", page)
        self.assertNotIn(b"<script>", page)
        for bad in (b"{}", b"[1]", b"{", b'{"question":2,"prediction_id":"x"}'):
            self.assertEqual(self.app.respond("POST", "/api/ask", bad,
                             {"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.app.respond("POST", "/api/ask",
                         b"prediction_id=unknown&question=Which+fixture")[0], 404)

    def test_performance_available_offline(self):
        status, _, page = self.get("/performance")
        self.assertEqual(status, 200)
        self.assertIn("1.066", page)
        self.assertIn('href="/performance"', self.get("/")[2])

    def test_scout_opt_in(self):
        from unittest.mock import patch
        with patch.dict("os.environ", COURTPITCH_SCOUT="1"):
            status, _, page = self.get("/teams")
            self.assertEqual(status, 200)
            self.assertIn("Team scout", page)
            self.assertIn('href="/teams"', self.get("/")[2])
        with patch.dict("os.environ", COURTPITCH_SCOUT="0"):
            self.assertEqual(self.get("/teams")[0], 404)

    def test_scout_season_comparison(self):
        from unittest.mock import patch
        from courtpitch import scout
        rows = [
            {"date": "2025-10-03", "team1": "East", "team2": "West", "score": [0, 0]},
            {"date": "2025-10-02", "team1": "West", "team2": "East", "score": {"ft": [1, 3]}},
            {"date": "2025-10-04", "team1": "East", "team2": "West"},
        ]
        with patch.dict("os.environ", COURTPITCH_SCOUT="1"), patch.object(
            scout, "load", create=True, return_value=rows
        ) as load:
            status, _, page = self.get("/teams?league=en&season=2025&q=eas&vs=West")
            self.assertEqual(status, 200)
            self.assertIn("1W 1D 0L", page)
            self.assertIn("0W 1D 1L", page)
            self.assertIn("Head to head", page)
            self.assertIn("2025-10-03", page)
            self.assertNotIn("2025-10-04", page)
            self.assertEqual(self.get("/teams?league=unknown")[0], 400)
            load.assert_called_once_with("en", "2025")
            load.side_effect = TimeoutError
            self.assertEqual(self.get("/teams?league=en")[0], 503)

    def test_scout_memory_cache_expires(self):
        from unittest.mock import patch
        from courtpitch import scout
        with patch.object(scout, "urlopen") as fetch, patch("time.monotonic", side_effect=[0, 30, 901]):
            fetch.return_value.__enter__.return_value.read.return_value = b'{"matches":[{"team1":"East"}]}'
            for count in (1, 1, 2):
                scout.load("en", "2025")
                self.assertEqual(fetch.call_count, count)

    def test_health_lists_enabled_screens(self):
        from unittest.mock import patch

        for enabled in (False, True):
            with patch("courtpitch.scout.enabled", return_value=enabled):
                screens = json.loads(self.get("/api/health")[2])["screens"]
                self.assertIn("/performance", screens)
                self.assertIn("/slips", screens)
                self.assertEqual("/teams" in screens, enabled)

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

    def test_dashboard_matches_frozen_reports(self):
        _, _, page = self.get("/")
        _, _, payload = self.get("/api/fixtures")
        fixtures = json.loads(payload)["fixtures"]
        self.assertNotIn("Rev None", page)
        cards = page.split('<article class="match">')[1:]
        self.assertEqual(len(cards), len(fixtures))
        for card, fixture in zip(cards, fixtures):
            path = "/report/" + fixture["prediction_id"]
            self.assertIn(f'href="{path}"', card)
            _, _, report = self.get("/api" + path)
            for outcome in json.loads(report)["prediction"]["outcomes"]:
                self.assertIn(f'<b>{outcome["percent"]}</b>', card)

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
        pages = ["/", "/fixtures", "/jobs"]
        _, _, fixtures = self.get("/api/fixtures")
        for row in json.loads(fixtures)["fixtures"]:
            pages.append(f"/report/{row['prediction_id']}")
        for page in pages:
            status, _, body = self.get(page)
            self.assertEqual(status, 200, page)
            self.assertNotIn("\u2014", body, page)

    def test_write_mode_requires_local_origin(self):
        app = App(ledger=self.app.ledger, allow_ledger_writes=True)
        with make_server(app, port=0) as server:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/missing", data=b"",
                headers={"Origin": "https://example.org"})
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(error.exception.code, 403)
        with self.assertRaises(WebAppError):
            make_server(app, host="0.0.0.0", port=0, allow_non_loopback=True)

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
            for raw in ('{not json', '{"legs":[null]}'):
                with self.subTest(raw=raw):
                    with sqlite3.connect(db) as conn:
                        conn.execute(
                            "INSERT OR REPLACE INTO settlement_revisions ("
                            "slip_id, settlement_version, supersedes_version, evaluated_at, "
                            "status, original_combined_quote_display, settled_quote_display, "
                            "result_versions, payload"
                            ") VALUES (?, 1, NULL, ?, 'pending', '3.00', NULL, '{}', ?)",
                            (frozen.slip_id, "2025-09-03T04:00:00+00:00", raw),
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

    def test_jobs_screen_reads_the_job_ledger(self):
        jobs_path = Path(self.tmp.name) / "jobs.sqlite"
        with JobStore(jobs_path) as store:
            store.register_job(
                JobConfig(
                    job_id="epl-synth-match",
                    report_kind="match",
                    as_of="2025-09-01T12:00:00+07:00",
                    fixture_id="SYN-UP-U1",
                    input_path=str(INPUT),
                ),
                state="muted",
                reason="shadow dry run",
            )
        app = App(
            ledger=Ledger(path=self.db),
            jobs_ledger=Ledger(path=jobs_path),
        )
        status, _, body = app.respond("GET", "/api/jobs")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(len(payload["jobs"]), 1)
        self.assertEqual(payload["jobs"][0]["job_id"], "epl-synth-match")
        self.assertEqual(payload["jobs"][0]["state"], "muted")
        self.assertEqual(payload["jobs"][0]["reason"], "shadow dry run")

        status, _, page = app.respond("GET", "/jobs")
        self.assertEqual(status, 200)
        html = page.decode("utf-8")
        self.assertIn("epl-synth-match", html)
        self.assertIn("muted", html)
        self.assertNotIn("\u2014", html)

        status, _, body = app.respond("GET", "/api/jobs/epl-synth-match")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["job"]["report_kind"], "match")
        self.assertEqual(detail["snapshots"], [])

        status, _, body = app.respond("GET", "/api/jobs/does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "unknown_job")

    def test_jobs_screen_without_ledger_is_an_empty_state(self):
        status, _, body = self.get("/api/jobs")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["jobs"], [])
        status, _, page = self.get("/jobs")
        self.assertEqual(status, 200)
        self.assertIn("No job ledger", page)


class BasketDraftTest(unittest.TestCase):
    """The basket screen edits an in-memory draft and never writes a record."""

    FORM = "application/x-www-form-urlencoded"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "ledger.sqlite"
        run_cli(cls.db)
        cls.quotes = ROOT / "data" / "synthetic_quotes.json"
        cls.app = App(ledger=Ledger(path=cls.db), quotes_path=cls.quotes)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def open_basket(self, cookie=None):
        headers = {"Cookie": cookie} if cookie else {}
        status, out, body = self.app.respond("GET", "/api/basket", b"", headers)
        self.assertEqual(status, 200)
        cookie = out.get("Set-Cookie")
        return json.loads(body), (cookie.split(";")[0] if cookie else cookie)

    def post(self, body, cookie, content_type=FORM, app=None):
        headers = {"Cookie": cookie, "Content-Type": content_type} if cookie else {
            "Content-Type": content_type
        }
        return (app or self.app).respond("POST", "/basket/legs", body.encode("utf-8"), headers)

    def test_api_first_select_returns_same_draft_after_reload(self):
        fid = self.open_basket()[0]["fixtures"][0]["fixture_id"]
        for cookie in (None, "cp_basket=expired"):
            headers = {"Content-Type": self.FORM}
            if cookie:
                headers["Cookie"] = cookie
            status, out, body = self.app.respond(
                "POST", "/api/basket/legs", f"fixture_id={fid}&outcome=H".encode(), headers)
            self.assertEqual(status, 200)
            legs = json.loads(body)["slip"]["legs"]
            self.assertEqual(len(legs), 1)
            saved, _ = self.open_basket(out["Set-Cookie"].split(";")[0])
            self.assertEqual(saved["slip"]["legs"], legs)

    def test_quote_warning_survives_reload_until_acknowledged(self):
        quotes = Path(self.tmp.name) / "moving.json"
        quotes.write_text(self.quotes.read_text())
        app = App(ledger=self.app.ledger, quotes_path=quotes)
        _, out, _ = self.post("fixture_id=SYN-UP-U1&outcome=H", None, app=app)
        cookie = out["Set-Cookie"].split(";")[0]
        quotes.write_text(quotes.read_text().replace('"2.00"', '"2.10"'))

        def state():
            return json.loads(app.respond("GET", "/api/basket", b"", {"Cookie": cookie})[2])

        self.assertTrue(state()["requires_review"])
        self.assertTrue(state()["requires_review"])
        for action in ("action=clear", "action=remove&fixture_id=SYN-UP-U1",
                       "fixture_id=SYN-UP-U2&outcome=A"):
            self.assertEqual(self.post(action, cookie, app=app)[0], 400)
        self.assertIn(b"acknowledge", app.respond("GET", "/basket", b"", {"Cookie": cookie})[2])
        self.assertEqual(self.post("action=acknowledge", cookie, app=app)[0], 303)
        self.assertFalse(state()["requires_review"])

    def test_first_visit_mints_a_cookie_and_shows_fixtures(self):
        payload, cookie = self.open_basket()
        self.assertTrue(cookie.startswith("cp_basket="))
        _, raw, _ = self.app.respond("GET", "/api/basket")
        self.assertIn("HttpOnly", raw["Set-Cookie"])
        self.assertIn("SameSite=Lax", raw["Set-Cookie"])
        self.assertEqual(payload["slip"]["legs"], [])
        self.assertTrue(payload["fixtures"])
        first = payload["fixtures"][0]
        self.assertTrue(first["fixture_id"])
        self.assertIn("H", first["outcomes"])

    def test_existing_cookie_is_reused_not_reissued(self):
        _, cookie = self.open_basket()
        payload, again = self.open_basket(cookie)
        self.assertIsNone(again)
        self.assertEqual(payload["slip"]["legs"], [])

    def test_select_then_review_shows_one_leg(self):
        payload, cookie = self.open_basket()
        fixture = payload["fixtures"][0]
        status, headers, _ = self.post(
            f"action=select&fixture_id={fixture['fixture_id']}&outcome=H", cookie
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/basket")

        payload, _ = self.open_basket(cookie)
        legs = payload["slip"]["legs"]
        self.assertEqual(len(legs), 1)
        self.assertEqual(legs[0]["outcome"], "H")
        self.assertEqual(payload["slip"]["leg_count"], 1)
        self.assertFalse(payload["requires_review"])

    def test_select_same_fixture_replaces_the_leg(self):
        payload, cookie = self.open_basket()
        fixture = payload["fixtures"][0]
        self.post(f"action=select&fixture_id={fixture['fixture_id']}&outcome=H", cookie)
        self.post(f"action=select&fixture_id={fixture['fixture_id']}&outcome=A", cookie)
        payload, _ = self.open_basket(cookie)
        self.assertEqual(len(payload["slip"]["legs"]), 1)
        self.assertEqual(payload["slip"]["legs"][0]["outcome"], "A")

    def test_remove_and_clear_leave_an_empty_draft(self):
        payload, cookie = self.open_basket()
        first = payload["fixtures"][0]["fixture_id"]
        self.post(f"action=select&fixture_id={first}&outcome=H", cookie)
        status, _, _ = self.post(f"action=remove&fixture_id={first}", cookie)
        self.assertEqual(status, 303)
        payload, _ = self.open_basket(cookie)
        self.assertEqual(payload["slip"]["legs"], [])

        self.post(f"action=select&fixture_id={first}&outcome=H", cookie)
        status, _, _ = self.post("action=clear", cookie)
        self.assertEqual(status, 303)
        payload, _ = self.open_basket(cookie)
        self.assertEqual(payload["slip"]["legs"], [])

    def test_unknown_fixture_and_outcome_are_reported_not_swallowed(self):
        _, cookie = self.open_basket()
        status, _, body = self.post("action=select&fixture_id=NOPE&outcome=H", cookie)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "bad_basket_mutation")
        status, _, body = self.post("action=jump", cookie)
        self.assertEqual(status, 400)

    def test_form_must_be_urlencoded(self):
        _, cookie = self.open_basket()
        status, _, body = self.post("action=clear", cookie, content_type="text/plain")
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body)["error"]["code"], "unsupported_media_type")

    def test_draft_never_reaches_the_ledger(self):
        before = self.app.ledger.fixtures()
        payload, cookie = self.open_basket()
        self.post(f"action=select&fixture_id={payload['fixtures'][0]['fixture_id']}&outcome=H", cookie)
        after = self.app.ledger.fixtures()
        self.assertEqual(before, after)

    def test_basket_screen_renders_the_draft_and_its_buttons(self):
        payload, cookie = self.open_basket()
        fixture = payload["fixtures"][0]
        self.post(f"action=select&fixture_id={fixture['fixture_id']}&outcome=H", cookie)
        status, _, body = self.app.respond("GET", "/basket", b"", {"Cookie": cookie})
        page = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("Draft basket", page)
        self.assertIn("Draft review", page)
        self.assertIn("remove", page)
        self.assertIn("clear basket", page)
        self.assertIn("freezing a slip is still a CLI step", page)

    def test_basket_screen_without_cookie_is_an_empty_state(self):
        status, headers, body = self.app.respond("GET", "/basket")
        page = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("No legs yet", page)
        self.assertIn("Set-Cookie", headers)

    def test_basket_is_safe_without_a_quotes_file(self):
        app = App(ledger=Ledger(path=self.db))
        payload, cookie = self.open_basket()
        plain, _ = self.open_basket(cookie)
        status, _, body = app.respond("GET", "/api/basket")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["slip"]["legs"], [])
        self.assertEqual(plain["slip"]["legs"], [])
        self.assertEqual(payload["slip"]["legs"], [])


if __name__ == "__main__":
    unittest.main()
