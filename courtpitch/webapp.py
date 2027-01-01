"""Read only web surface for the frozen forecast ledger.

One process serves the HTML screen and the JSON API it is built from. The
module holds no model math: every number it shows is read back from the
SQLite ledger written by ``run_forecast.py``, so a drift between code and
data is visible instead of hidden.

The handler is split in two layers. ``App.respond`` is a pure function of
(method, path) and returns (status, headers, body), which the tests drive
directly. ``make_server`` only wires that function to a socket. Nothing
here reaches the network.
"""

from __future__ import annotations

import html
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple
from urllib.parse import unquote, urlsplit

VERSION = "1.0.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
OUTCOME_ORDER = ("H", "D", "A")
OUTCOME_LABELS = {"H": "Home win", "D": "Draw", "A": "Away win"}
JSON_TYPE = "application/json; charset=utf-8"
HTML_TYPE = "text/html; charset=utf-8"

STYLE = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 24px 16px 64px; background: #0f1115; color: #e8e6e3;
       font: 16px/1.55 ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }
main { max-width: 720px; margin: 0 auto; }
h1 { font-size: 1.4rem; margin: 0 0 4px; letter-spacing: -0.01em; }
h2 { font-size: 1rem; margin: 28px 0 8px; text-transform: uppercase;
     letter-spacing: 0.08em; color: #8b93a1; font-weight: 600; }
p, li { color: #c9ccd3; }
a { color: #7fd1b9; }
.mode { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem;
        background: #1d2733; color: #9fd6c4; border: 1px solid #2b3a4a; }
.card { border: 1px solid #262b33; border-radius: 12px; padding: 14px 16px; margin: 10px 0;
        background: #14171d; }
.teams { font-weight: 600; }
.meta { font-size: 0.82rem; color: #8b93a1; }
.bar { height: 6px; border-radius: 3px; background: #23272f; margin: 6px 0 2px; overflow: hidden; }
.bar span { display: block; height: 100%; background: #4f9d8b; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 4px; border-bottom: 1px solid #262b33; font-size: 0.9rem; }
td.num, th.num { text-align: right; }
code { font-size: 0.85rem; color: #e0c88a; }
footer { margin-top: 40px; font-size: 0.78rem; color: #6b7381; }
.empty { border: 1px dashed #333a45; border-radius: 12px; padding: 18px; color: #9aa2ae; }
"""


class WebAppError(Exception):
    """A request that cannot be served, with a status and a stable code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


def check_bind(host: str, allow_non_loopback: bool = False) -> None:
    """Refuse to serve the ledger on a public interface by accident."""

    if not isinstance(host, str) or not host.strip():
        raise WebAppError(400, "bad_host", "host must be a non blank string")
    if host in LOOPBACK_HOSTS or host.startswith("127."):
        return
    if allow_non_loopback:
        return
    raise WebAppError(
        400,
        "non_loopback_refused",
        "refusing to bind a non loopback host without --allow-non-loopback",
        {"host": host},
    )


def _json(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _error_body(
    code: str, message: str, detail: Optional[Mapping[str, Any]] = None
) -> bytes:
    return _json({"error": {"code": code, "message": message, "detail": dict(detail or {})}})


def _percent(probability: float) -> str:
    return f"{probability * 100:.1f}%"


def _ordered(probs: Mapping[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for outcome in OUTCOME_ORDER:
        value = probs.get(outcome)
        if value is None:
            raise WebAppError(500, "bad_ledger", "stored probabilities are missing an outcome")
        rows.append(
            {
                "outcome": outcome,
                "label": OUTCOME_LABELS[outcome],
                "probability": float(value),
                "percent": _percent(float(value)),
            }
        )
    return rows


@dataclass(frozen=True)
class Ledger:
    """Read only access to the frozen ledger."""

    path: Path

    def connect(self) -> sqlite3.Connection:
        if not Path(self.path).exists():
            raise WebAppError(
                404,
                "ledger_missing",
                "no ledger file yet; build one with run_forecast.py --db",
                {"db": str(self.path)},
            )
        conn = sqlite3.connect(f"file:{Path(self.path).as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        """Close the handle when the request ends instead of leaking it.

        ``with conn`` only wraps a transaction; it leaves the file open until
        the interpreter collects it, which phones home as a ResourceWarning
        and holds a descriptor per request.
        """
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def _require_tables(self, conn: sqlite3.Connection) -> None:
        names = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing = {"forecast_runs", "predictions"} - names
        if missing:
            raise WebAppError(
                404,
                "ledger_missing",
                "ledger file has no forecast tables; rebuild it with run_forecast.py --db",
                {"db": str(self.path), "missing": sorted(missing)},
            )

    def fixtures(self) -> Dict[str, Any]:
        with self.session() as conn:
            self._require_tables(conn)
            latest = conn.execute(
                "SELECT snapshot_hash, mode, as_of, frozen_at, replay FROM forecast_runs"
                " ORDER BY frozen_at DESC, snapshot_hash DESC LIMIT 1"
            ).fetchone()
            if latest is None:
                return {"mode": None, "as_of": None, "snapshot_hash": None, "fixtures": []}
            rows = conn.execute(
                "SELECT fixture_id, home, away, kickoff, prediction_id, fixture_revision"
                " FROM predictions WHERE snapshot_hash = ?"
                " ORDER BY kickoff, fixture_id",
                (latest["snapshot_hash"],),
            ).fetchall()
        return {
            "mode": latest["mode"],
            "as_of": latest["as_of"],
            "snapshot_hash": latest["snapshot_hash"],
            "frozen_at": latest["frozen_at"],
            "replay": bool(latest["replay"]),
            "fixtures": [
                {
                    "fixture_id": row["fixture_id"],
                    "home": row["home"],
                    "away": row["away"],
                    "kickoff": row["kickoff"],
                    "prediction_id": row["prediction_id"],
                    "fixture_revision": row["fixture_revision"],
                }
                for row in rows
            ],
        }

    def report(self, prediction_id: str) -> Dict[str, Any]:
        if not isinstance(prediction_id, str) or not prediction_id.strip():
            raise WebAppError(400, "bad_prediction_id", "prediction id must be non blank")
        with self.session() as conn:
            self._require_tables(conn)
            row = conn.execute(
                "SELECT p.prediction_id, p.snapshot_hash, p.fixture_id, p.kickoff, p.home,"
                " p.away, p.probs, p.history_size, p.frozen_at, p.fixture_revision,"
                " f.mode, f.as_of, f.alpha, f.window_value, f.replay"
                " FROM predictions p JOIN forecast_runs f"
                " ON f.snapshot_hash = p.snapshot_hash WHERE p.prediction_id = ?",
                (prediction_id,),
            ).fetchone()
        if row is None:
            raise WebAppError(
                404,
                "unknown_prediction",
                "no stored prediction with that id",
                {"prediction_id": prediction_id},
            )
        probs = json.loads(row["probs"])
        return {
            "prediction": {
                "prediction_id": row["prediction_id"],
                "snapshot_hash": row["snapshot_hash"],
                "fixture_id": row["fixture_id"],
                "home": row["home"],
                "away": row["away"],
                "kickoff": row["kickoff"],
                "history_size": row["history_size"],
                "fixture_revision": row["fixture_revision"],
                "outcomes": _ordered(probs),
            },
            "provenance": {
                "mode": row["mode"],
                "as_of": row["as_of"],
                "alpha": row["alpha"],
                "window": row["window_value"],
                "frozen_at": row["frozen_at"],
                "replay": bool(row["replay"]),
            },
        }


@dataclass(frozen=True)
class App:
    """Pure request handler for the app. No socket, no globals."""

    ledger: Ledger
    version: str = VERSION

    def respond(
        self, method: str, target: str, body: bytes = b""
    ) -> Tuple[int, Dict[str, str], bytes]:
        method = (method or "").upper()
        path = urlsplit(target or "/").path or "/"
        try:
            status, headers, payload = self._route(method, path, body)
        except WebAppError as error:
            status = error.status
            headers = {"Content-Type": JSON_TYPE}
            payload = _error_body(error.code, error.message, error.detail)
        return status, headers, payload

    def _route(self, method: str, path: str, body: bytes) -> Tuple[int, Dict[str, str], bytes]:
        if method not in {"GET", "HEAD"}:
            raise WebAppError(
                405,
                "method_not_allowed",
                "this surface is read only; mutations run through the CLI",
                {"method": method, "path": path},
            )
        if path in {"/", "/index.html"}:
            return 200, {"Content-Type": HTML_TYPE}, self._index_html().encode("utf-8")
        if path == "/healthz" or path == "/api/health":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.health())
        if path == "/api/fixtures":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.ledger.fixtures())
        if path == "/fixtures":
            return 200, {"Content-Type": HTML_TYPE}, self._fixtures_html().encode("utf-8")
        if path.startswith("/api/report/"):
            prediction_id = unquote(path[len("/api/report/") :])
            return 200, {"Content-Type": JSON_TYPE}, _json(self.ledger.report(prediction_id))
        if path.startswith("/report/"):
            prediction_id = unquote(path[len("/report/") :])
            return 200, {"Content-Type": HTML_TYPE}, self._report_html(prediction_id).encode("utf-8")
        if path == "/api/slips":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.slips())
        if path == "/slips":
            return 200, {"Content-Type": HTML_TYPE}, self._slips_html().encode("utf-8")
        if path.startswith("/api/slips/") and path.endswith("/settlement"):
            slip_id = unquote(path[len("/api/slips/") : -len("/settlement")])
            return 200, {"Content-Type": JSON_TYPE}, _json(self.settlement(slip_id))
        if path.startswith("/slips/") and path.endswith("/settlement"):
            slip_id = unquote(path[len("/slips/") : -len("/settlement")])
            return 200, {"Content-Type": HTML_TYPE}, self._settlement_html(slip_id).encode("utf-8")
        if path.startswith("/api/slips/"):
            slip_id = unquote(path[len("/api/slips/") :])
            return 200, {"Content-Type": JSON_TYPE}, _json(self.slip(slip_id))
        if path.startswith("/slips/"):
            slip_id = unquote(path[len("/slips/") :])
            return 200, {"Content-Type": HTML_TYPE}, self._slip_html(slip_id).encode("utf-8")
        raise WebAppError(404, "unknown_route", "no screen or endpoint at that path", {"path": path})

    def health(self) -> Dict[str, Any]:
        db = Path(self.ledger.path)
        payload: Dict[str, Any] = {
            "ok": True,
            "version": self.version,
            "mode": None,
            "db": str(db),
            "db_exists": db.exists(),
            "read_only": True,
            "screens": ["/", "/fixtures", "/slips", "/slips/<id>/settlement", "/api/fixtures", "/api/report/<id>", "/api/slips"],
        }
        if db.exists():
            try:
                payload["mode"] = self.ledger.fixtures().get("mode")
            except WebAppError as error:
                payload["ok"] = False
                payload["ledger_error"] = error.code
        return payload

    def _shell(self, title: str, body: str) -> str:
        return (
            "<!doctype html>\n<html lang=\"en\">\n<head>\n"
            "<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{html.escape(title)}</title>\n"
            f"<style>{STYLE}</style>\n</head>\n<body>\n<main>\n"
            f"{body}\n<footer>Court and Pitch {html.escape(self.version)}. "
            "Read only surface over the frozen ledger. Every probability is a stored row, "
            "not a recomputation.</footer>\n</main>\n</body>\n</html>\n"
        )

    def _index_html(self) -> str:
        try:
            data = self.ledger.fixtures()
            mode = data.get("mode") or "no run yet"
            error = ""
        except WebAppError as failure:
            data = {"fixtures": [], "as_of": None, "snapshot_hash": None}
            mode = "ledger unavailable"
            error = (
                f"<div class=\"empty\"><strong>{html.escape(failure.code)}</strong> "
                f"{html.escape(failure.message)}</div>"
            )
        rows = "".join(
            f"<div class=\"card\"><div class=\"teams\">{html.escape(f['home'])} vs "
            f"{html.escape(f['away'])}</div>"
            f"<div class=\"meta\">{html.escape(f['kickoff'])} | "
            f"rev {html.escape(str(f['fixture_revision']))}</div>"
            f"<div class=\"meta\"><a href=\"/report/{html.escape(f['prediction_id'])}\">"
            "open report</a></div></div>"
            for f in data.get("fixtures", [])
        ) or "<div class=\"empty\">No stored fixtures yet. Build the ledger with "
        "<code>python3 run_forecast.py</code>.</div>"
        body = (
            f"<h1>Court and Pitch</h1>\n<p><span class=\"mode\">mode: {html.escape(mode)}</span></p>"
            f"<p class=\"meta\">cutoff {html.escape(str(data.get('as_of')))} | "
            f"snapshot {html.escape(str(data.get('snapshot_hash')))}</p>"
            f"{error}<h2>Fixtures</h2>{rows}"
            "<h2>Endpoints</h2><p class=\"meta\">"
            "<a href=\"/api/health\">/api/health</a> | "
            "<a href=\"/api/fixtures\">/api/fixtures</a> | "
            "<a href=\"/fixtures\">/fixtures</a> | "
            "<a href=\"/slips\">/slips</a></p>"
        )
        return self._shell("Court and Pitch", body)

    def _fixtures_html(self) -> str:
        data = self.ledger.fixtures()
        items = data.get("fixtures", [])
        rows = "".join(
            "<tr>"
            f"<td>{html.escape(f['home'])} vs {html.escape(f['away'])}</td>"
            f"<td>{html.escape(f['kickoff'])}</td>"
            f"<td class=\"num\"><a href=\"/report/{html.escape(f['prediction_id'])}\">report</a></td>"
            "</tr>"
            for f in items
        )
        table = (
            "<table><thead><tr><th>Fixture</th><th>Kickoff (UTC)</th><th class=\"num\">Link</th>"
            f"</tr></thead><tbody>{rows}</tbody></table>"
            if items
            else "<div class=\"empty\">No stored fixtures for the latest snapshot.</div>"
        )
        body = (
            "<h1>Fixtures</h1>"
            f"<p><span class=\"mode\">mode: {html.escape(str(data.get('mode')))}</span> "
            f"<span class=\"meta\">cutoff {html.escape(str(data.get('as_of')))}</span></p>"
            f"{table}"
        )
        return self._shell("Fixtures", body)

    def _report_html(self, prediction_id: str) -> str:
        data = self.ledger.report(prediction_id)
        prediction = data["prediction"]
        provenance = data["provenance"]
        bars = ""
        table_rows = ""
        for row in prediction["outcomes"]:
            width = max(0.0, min(1.0, row["probability"])) * 100
            bars += (
                f"<div class=\"meta\">{html.escape(row['label'])} {html.escape(row['percent'])}</div>"
                f"<div class=\"bar\"><span style=\"width:{width:.1f}%\"></span></div>"
            )
            table_rows += (
                "<tr>"
                f"<td>{html.escape(row['outcome'])}</td>"
                f"<td>{html.escape(row['label'])}</td>"
                f"<td class=\"num\">{row['probability']:.6f}</td>"
                "</tr>"
            )
        body = (
            f"<h1>{html.escape(prediction['home'])} vs {html.escape(prediction['away'])}</h1>"
            f"<p><span class=\"mode\">mode: {html.escape(str(provenance['mode']))}</span></p>"
            f"<p class=\"meta\">kickoff {html.escape(prediction['kickoff'])} | "
            f"history {prediction['history_size']} matches | "
            f"revision {html.escape(str(prediction['fixture_revision']))}</p>"
            f"{bars}<h2>Distribution</h2><table><thead><tr><th>Code</th><th>Outcome</th>"
            f"<th class=\"num\">p</th></tr></thead><tbody>{table_rows}</tbody></table>"
            "<h2>Provenance</h2>"
            f"<p class=\"meta\">prediction <code>{html.escape(prediction['prediction_id'])}</code></p>"
            f"<p class=\"meta\">snapshot <code>{html.escape(prediction['snapshot_hash'])}</code></p>"
            f"<p class=\"meta\">cutoff {html.escape(str(provenance['as_of']))} | "
            f"frozen {html.escape(str(provenance['frozen_at']))} | "
            f"alpha {html.escape(str(provenance['alpha']))} | "
            f"window {html.escape(str(provenance['window']))}</p>"
            "<p class=\"meta\"><a href=\"/fixtures\">back to fixtures</a></p>"
        )
        return self._shell("Report", body)

    def slips(self) -> Dict[str, Any]:
        """List frozen slips stored in the same ledger file, without opening a writer."""
        with self.ledger.session() as conn:
            self.ledger._require_tables(conn)
            if not _table_exists(conn, "frozen_slips"):
                return {"slips": [], "count": 0}
            rows = conn.execute(
                "SELECT slip_id, cutoff, frozen_at, mode, replay, "
                "combined_quote_display, joint_probability_status "
                "FROM frozen_slips ORDER BY frozen_at, slip_id"
            ).fetchall()
        slips = [
            {
                "slip_id": row["slip_id"],
                "cutoff": row["cutoff"],
                "frozen_at": row["frozen_at"],
                "mode": row["mode"],
                "replay": bool(row["replay"]),
                "combined_quote_display": row["combined_quote_display"],
                "joint_probability_status": row["joint_probability_status"],
            }
            for row in rows
        ]
        return {"slips": slips, "count": len(slips)}

    def slip(self, slip_id: str) -> Dict[str, Any]:
        """One frozen slip, including legs, as stored. Settlement is not computed here."""
        if not isinstance(slip_id, str) or not slip_id.strip():
            raise WebAppError(400, "bad_slip_id", "slip id must be non blank")
        with self.ledger.session() as conn:
            self.ledger._require_tables(conn)
            if not _table_exists(conn, "frozen_slips"):
                raise WebAppError(404, "unknown_slip", "no frozen slip with that id", {"slip_id": slip_id})
            row = conn.execute(
                "SELECT * FROM frozen_slips WHERE slip_id = ?", (slip_id,)
            ).fetchone()
            if row is None:
                raise WebAppError(404, "unknown_slip", "no frozen slip with that id", {"slip_id": slip_id})
            legs = conn.execute(
                "SELECT leg_index, fixture_id, outcome, pick_label, quote_display, fixture_revision "
                "FROM frozen_slip_legs WHERE slip_id = ? ORDER BY leg_index",
                (slip_id,),
            ).fetchall()
        return {
            "slip_id": row["slip_id"],
            "cutoff": row["cutoff"],
            "frozen_at": row["frozen_at"],
            "mode": row["mode"],
            "replay": bool(row["replay"]),
            "rule_version": row["rule_version"],
            "combined_quote_display": row["combined_quote_display"],
            "combined_quote_exact": row["combined_quote_exact"],
            "joint_probability": row["joint_probability"],
            "joint_probability_status": row["joint_probability_status"],
            "legs": [
                {
                    "leg_index": leg["leg_index"],
                    "fixture_id": leg["fixture_id"],
                    "outcome": leg["outcome"],
                    "pick_label": leg["pick_label"],
                    "quote_display": leg["quote_display"],
                    "fixture_revision": leg["fixture_revision"],
                }
                for leg in legs
            ],
        }

    def settlement(self, slip_id: str) -> Dict[str, Any]:
        """Read stored settlement revisions. Never evaluates one.

        A slip with no recorded revision returns an empty history, not a
        freshly computed pending verdict, so the page cannot disagree with
        the ledger.
        """
        frozen = self.slip(slip_id)
        with self.ledger.session() as conn:
            if not _table_exists(conn, "settlement_revisions"):
                revisions: List[sqlite3.Row] = []
            else:
                revisions = conn.execute(
                    "SELECT settlement_version, supersedes_version, evaluated_at, "
                    "status, original_combined_quote_display, settled_quote_display, payload "
                    "FROM settlement_revisions WHERE slip_id = ? ORDER BY settlement_version",
                    (slip_id,),
                ).fetchall()
        history = []
        for row in revisions:
            try:
                body = json.loads(row["payload"])
            except json.JSONDecodeError as failure:
                raise WebAppError(
                    500,
                    "settlement_unreadable",
                    f"{slip_id}: settlement revision {row['settlement_version']} payload is not JSON",
                    detail={"reason": str(failure)},
                ) from failure
            if not isinstance(body, dict):
                raise WebAppError(
                    500,
                    "settlement_unreadable",
                    f"{slip_id}: settlement revision {row['settlement_version']} payload is not an object",
                )
            legs = body.get("legs", [])
            if not isinstance(legs, list):
                raise WebAppError(
                    500,
                    "settlement_unreadable",
                    f"{slip_id}: settlement revision {row['settlement_version']} legs are not a list",
                )
            history.append(
                {
                    "settlement_version": row["settlement_version"],
                    "supersedes_version": row["supersedes_version"],
                    "evaluated_at": row["evaluated_at"],
                    "status": row["status"],
                    "original_combined_quote_display": row["original_combined_quote_display"],
                    "settled_quote_display": row["settled_quote_display"],
                    "legs": [
                        {
                            "fixture_id": leg.get("fixture_id"),
                            "status": leg.get("status"),
                            "result_status": leg.get("result_status"),
                            "void_reason": leg.get("void_reason"),
                        }
                        for leg in body.get("legs", [])
                    ],
                }
            )
        return {
            "slip_id": frozen["slip_id"],
            "frozen_quote_display": frozen["combined_quote_display"],
            "count": len(history),
            "current": history[-1] if history else None,
            "history": history,
        }

    def _slips_html(self) -> str:
        payload = self.slips()
        if not payload["slips"]:
            rows = '<tr><td colspan="6" class="meta">no frozen slips in this ledger</td></tr>'
        else:
            rows = "".join(
                f'<tr><td><a href="/slips/{html.escape(item["slip_id"], quote=True)}">'
                f'<code>{html.escape(item["slip_id"][:12])}</code></a></td>'
                f'<td>{html.escape(item["mode"])}</td>'
                f'<td class="num">{html.escape(item["combined_quote_display"] or "")}</td>'
                f'<td>{html.escape(item["joint_probability_status"])}</td>'
                f'<td>{"replay" if item["replay"] else "live"}</td>'
                f'<td class="meta">{html.escape(item["frozen_at"])}</td></tr>'
                for item in payload["slips"]
            )
        body = (
            "<h1>Frozen slips</h1>"
            '<p class="meta">Read only. Settlement is not computed on this screen.</p>'
            '<table><thead><tr><th>Slip</th><th>Mode</th><th class="num">Quote</th>'
            "<th>Joint p</th><th>Label</th><th>Frozen</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
            '<p class="meta"><a href="/">home</a></p>'
        )
        return self._shell("Slips", body)

    def _slip_html(self, slip_id: str) -> str:
        item = self.slip(slip_id)
        legs = "".join(
            f'<tr><td class="num">{leg["leg_index"] + 1}</td>'
            f'<td><code>{html.escape(leg["fixture_id"])}</code></td>'
            f'<td>{html.escape(leg["pick_label"] or "")}</td>'
            f'<td class="num">{html.escape(leg["quote_display"] or "")}</td>'
            f'<td class="num">{"" if leg["fixture_revision"] is None else leg["fixture_revision"]}</td></tr>'
            for leg in item["legs"]
        )
        joint = (
            ""
            if item["joint_probability"] is None
            else " " + html.escape(str(item["joint_probability"]))
        )
        body = (
            f'<h1>Slip <code>{html.escape(item["slip_id"][:12])}</code></h1>'
            f'<p class="meta">mode {html.escape(item["mode"])} | '
            f'{"replay" if item["replay"] else "live"} | '
            f'rule {html.escape(item["rule_version"])}</p>'
            f'<p>combined quote <strong>{html.escape(item["combined_quote_display"] or "")}</strong> '
            f'(exact {html.escape(item["combined_quote_exact"] or "")})</p>'
            f'<p class="meta">joint probability: {html.escape(item["joint_probability_status"])}{joint}</p>'
            '<table><thead><tr><th class="num">#</th><th>Fixture</th><th>Pick</th>'
            '<th class="num">Quote</th><th class="num">Revision</th></tr></thead>'
            f"<tbody>{legs}</tbody></table>"
            f'<p class="meta">frozen {html.escape(item["frozen_at"])} | '
            f'cutoff {html.escape(item["cutoff"])}</p>'
            f'<p class="meta"><a href="/slips/{html.escape(item["slip_id"], quote=True)}/settlement">'
            "settlement</a> | <a href=\"/slips\">back to slips</a></p>"
        )
        return self._shell("Slip", body)

    def _settlement_html(self, slip_id: str) -> str:
        payload = self.settlement(slip_id)
        current = payload["current"]
        if current is None:
            body_rows = '<p class="meta">no settlement recorded for this slip</p>'
        else:
            legs = "".join(
                f'<tr><td><code>{html.escape(str(leg["fixture_id"]))}</code></td>'
                f'<td>{html.escape(str(leg["status"]))}</td>'
                f'<td>{html.escape(str(leg["result_status"] or ""))}</td>'
                f'<td>{html.escape(str(leg["void_reason"] or ""))}</td></tr>'
                for leg in current["legs"]
            )
            revisions = "".join(
                f'<li>v{row["settlement_version"]}: {html.escape(row["status"])} '
                f'at {html.escape(row["evaluated_at"])}</li>'
                for row in payload["history"]
            )
            settled = current["settled_quote_display"] or "none"
            body_rows = (
                f'<p>status <strong>{html.escape(current["status"])}</strong> '
                f'(revision {current["settlement_version"]})</p>'
                f'<p>frozen quote <strong>{html.escape(payload["frozen_quote_display"] or "")}</strong> '
                f'| settled quote {html.escape(settled)}</p>'
                '<table><thead><tr><th>Fixture</th><th>Leg</th><th>Result</th>'
                f'<th>Note</th></tr></thead><tbody>{legs}</tbody></table>'
                f'<ul>{revisions}</ul>'
            )
        body = (
            f'<h1>Settlement <code>{html.escape(payload["slip_id"][:12])}</code></h1>'
            '<p class="meta">Read only. This page repeats the stored revision and '
            "does not settle the slip itself.</p>"
            f"{body_rows}"
            f'<p class="meta"><a href="/slips/{html.escape(payload["slip_id"], quote=True)}">'
            "back to slip</a></p>"
        )
        return self._shell("Settlement", body)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def make_server(
    app: App,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_non_loopback: bool = False,
):
    """Bind the pure handler to a socket. Imported lazily so tests stay light."""

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    check_bind(host, allow_non_loopback)

    class Handler(BaseHTTPRequestHandler):
        server_version = "CourtPitch/" + app.version
        protocol_version = "HTTP/1.1"

        def _finish(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, headers, payload = app.respond(method, self.path, body)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._finish("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._finish("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            self._finish("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._finish("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._finish("DELETE")

        def log_message(self, format: str, *args: Any) -> None:  # keep stdout clean
            return

    return ThreadingHTTPServer((host, port), Handler)
