"""The web surface must show what the ledger froze, and nothing else.

The parity test is the important one: the same run is rendered twice, once
as CLI text through ``run_forecast.py --json`` and once through the HTTP
layer, and the numbers are compared. A web layer that recomputes instead of
reading would fail that comparison as soon as the code and the ledger drift.
"""

import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from courtpitch.jobs import JobConfig, JobStore
from courtpitch.webapp import App, Ledger, WebAppError, check_bind, make_server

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
        pages = ["/", "/fixtures", "/jobs"]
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


if __name__ == "__main__":
    unittest.main()