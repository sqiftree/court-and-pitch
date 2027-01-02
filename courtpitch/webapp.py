"""Web surface for the frozen forecast ledger.

The ledger views read frozen forecasts from SQLite. Team Scout can request
FPL or OpenFootball data when COURTPITCH_SCOUT=1. Match Lab computes
simulations separately from the ledger.

App.respond handles both HTML and JSON. Tests call it directly without
starting the HTTP server.

By default the surface is read only. ``POST /basket/legs`` edits an in memory
draft slip keyed by a session cookie and never touches the ledger, the quotes
file, or the disk. Explicit opt in ledger writes (``allow_ledger_writes``,
``run_app.py --allow-ledger-writes``) add draft freeze, result revision, and
settlement routes in ``courtpitch.slip_web``; all writes go through
``SlipStore`` so frozen inputs stay immutable and corrections append.
"""

from __future__ import annotations

import html
import json
import sqlite3

from courtpitch import backtest, scout
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from courtpitch import ask, parlay
from courtpitch import slip_web
from courtpitch.basket import Basket, BasketError, Baskets
from courtpitch.parlay import FixtureOption, ParlayError, SyntheticQuote

VERSION = "1.2.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
OUTCOME_ORDER = ("H", "D", "A")
OUTCOME_LABELS = {"H": "Home win", "D": "Draw", "A": "Away win"}
JSON_TYPE = "application/json; charset=utf-8"
HTML_TYPE = "text/html; charset=utf-8"
BASKET_COOKIE = "cp_basket"
MAX_BODY = 4096

STYLE = (Path(__file__).parent / "assets" / "board.css").read_text(encoding="utf-8")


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


def _header(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value or ""
    return ""


def _cookie(headers: Mapping[str, str], name: str) -> Optional[str]:
    for part in _header(headers, "cookie").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name and value:
            return value
    return None


def _session_cookie(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    return f"{BASKET_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax"


def _form_value(form: Mapping[str, List[str]], name: str) -> str:
    values = form.get(name) or [""]
    return (values[0] or "").strip()


def _decimal_text(quote: Optional[SyntheticQuote]) -> Optional[str]:
    if quote is None or quote.decimal_quote is None:
        return None
    return parlay.format_decimal_quote(quote.decimal_quote)


def _quote_label(quote: Any) -> str:
    if isinstance(quote, Mapping):
        quote = quote.get("decimal_quote")
    return html.escape(str(quote)) if quote else "no quote"


def _fixture_choices(options: Mapping[str, FixtureOption]) -> List[Dict[str, Any]]:
    """Fixtures the basket screen offers, with the quote it would lock in."""

    items: List[Dict[str, Any]] = []
    for option in sorted(options.values(), key=lambda item: (item.kickoff, item.fixture_id)):
        items.append(
            {
                "fixture_id": option.fixture_id,
                "home": option.home,
                "away": option.away,
                "kickoff": option.kickoff,
                "outcomes": {
                    outcome: {
                        "label": OUTCOME_LABELS[outcome],
                        "quote": _decimal_text(option.quotes.get(outcome)),
                    }
                    for outcome in parlay.OUTCOMES
                },
            }
        )
    return items


def _basket_summary(slip: Mapping[str, Any]) -> str:
    """Combined price and joint probability, said the way the slip rules say it."""

    combined = slip.get("combined_decimal_quote")
    if combined:
        price = html.escape(str(combined))
    else:
        missing = slip.get("missing_quote_fixtures") or []
        price = "not available"
        if missing:
            price += " (no stored quote for " + html.escape(", ".join(map(str, missing))) + ")"
    lines = [
        f'<p class="meta">{html.escape(str(slip.get("slip_type", "slip")))} / '
        f'{int(slip.get("leg_count", 0))} leg(s) at a combined price of <strong>{price}</strong>.</p>'
    ]
    joint = slip.get("joint_probability")
    if joint is not None:
        lines.append(
            f'<p class="meta">Joint probability from the stored model: <strong>{float(joint):.4f}</strong>.</p>'
        )
    elif slip.get("joint_probability_bounds"):
        low, high = slip["joint_probability_bounds"]
        lines.append(
            '<p class="meta">Joint probability: <strong>not estimated</strong> '
            f'({html.escape(str(slip.get("joint_probability_status")))}). The legs only pin it to '
            f"{float(low):.4f} to {float(high):.4f}, so the screen shows the range instead of one number.</p>"
        )
    return "".join(lines)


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

    def fixtures(self, *, with_outcomes: bool = False) -> Dict[str, Any]:
        with self.session() as conn:
            self._require_tables(conn)
            latest = conn.execute(
                "SELECT snapshot_hash, mode, as_of, frozen_at, replay FROM forecast_runs"
                " ORDER BY frozen_at DESC, snapshot_hash DESC LIMIT 1"
            ).fetchone()
            if latest is None:
                return {"mode": None, "as_of": None, "snapshot_hash": None, "fixtures": []}
            rows = conn.execute(
                "SELECT fixture_id, home, away, kickoff, prediction_id, fixture_revision, probs"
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
                    **({"outcomes": _ordered(json.loads(row["probs"]))} if with_outcomes else {}),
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

    def options(self, quotes_path: Optional[Path] = None) -> Dict[str, FixtureOption]:
        """Latest frozen run as parlay fixture options, with synthetic quotes.

        Missing quotes are not an error: an outcome without a quote is exactly
        what ``ParlaySlip`` refuses to multiply, and the basket says so instead
        of pretending a combined price exists.
        """

        quotes = self._quotes(quotes_path)
        with self.session() as conn:
            self._require_tables(conn)
            latest = conn.execute(
                "SELECT snapshot_hash, mode, as_of FROM forecast_runs"
                " ORDER BY frozen_at DESC, snapshot_hash DESC LIMIT 1"
            ).fetchone()
            if latest is None:
                return {}
            rows = conn.execute(
                "SELECT prediction_id, fixture_id, kickoff, home, away, probs,"
                " fixture_revision FROM predictions WHERE snapshot_hash = ?"
                " ORDER BY kickoff, fixture_id",
                (latest["snapshot_hash"],),
            ).fetchall()
        options: Dict[str, FixtureOption] = {}
        for row in rows:
            try:
                probs = json.loads(row["probs"])
            except (TypeError, json.JSONDecodeError) as error:
                raise WebAppError(
                    500,
                    "bad_ledger",
                    "a stored prediction has unreadable probabilities",
                    {"prediction_id": row["prediction_id"]},
                ) from error
            options[row["fixture_id"]] = FixtureOption(
                fixture_id=row["fixture_id"],
                kickoff=row["kickoff"],
                home=row["home"],
                away=row["away"],
                prediction_id=row["prediction_id"],
                probs=probs,
                quotes=dict(quotes.get(row["fixture_id"], {})),
                mode=latest["mode"],
                as_of=latest["as_of"],
                snapshot_hash=latest["snapshot_hash"],
                schedule_revision=row["fixture_revision"],
            )
        return options

    def _quotes(
        self, quotes_path: Optional[Path] = None
    ) -> Mapping[str, Mapping[str, SyntheticQuote]]:
        """Synthetic quotes are optional, but a malformed file is not ignored."""

        if quotes_path is None:
            return {}
        path = Path(quotes_path)
        if not path.exists():
            return {}
        try:
            return parlay.load_synthetic_quotes(path)
        except ParlayError as error:
            raise WebAppError(
                500,
                "bad_quotes",
                f"synthetic quotes file cannot be read: {error}",
                {"path": str(path)},
            ) from error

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

    def jobs(self) -> List[Dict[str, Any]]:
        with self.session() as conn:
            try:
                rows = conn.execute(
                    "SELECT j.job_id, report_kind, state, reason, j.created_at, updated_at, "
                    "s.status AS latest_snapshot, s.failed_sources FROM jobs j "
                    "LEFT JOIN job_snapshots s ON s.rowid = (SELECT rowid FROM job_snapshots "
                    "WHERE job_id = j.job_id ORDER BY created_at DESC, rowid DESC LIMIT 1) "
                    "ORDER BY j.job_id"
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [dict(row, failed_sources=json.loads(row["failed_sources"] or "[]")) for row in rows]

    def job(self, job_id: str) -> Dict[str, Any]:
        with self.session() as conn:
            try:
                row = conn.execute(
                    "SELECT job_id, report_kind, state, reason, created_at, updated_at "
                    "FROM jobs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
            except sqlite3.OperationalError as error:
                raise WebAppError(
                    404, "unknown_job", "this ledger has no jobs table", {"job_id": job_id}
                ) from error
            if row is None:
                raise WebAppError(404, "unknown_job", "no job with that id", {"job_id": job_id})
            snapshots = conn.execute(
                "SELECT run_id, status, is_complete, failed_sources, created_at FROM job_snapshots "
                "WHERE job_id = ? ORDER BY created_at, run_id",
                (job_id,),
            ).fetchall()
        return {"job": dict(row), "snapshots": [dict(item, failed_sources=json.loads(item["failed_sources"]))
                                                  for item in snapshots]}


@dataclass(frozen=True)
class App:
    """Pure request handler for the app. No socket, no globals."""

    ledger: Ledger
    version: str = VERSION
    jobs_ledger: Optional[Ledger] = None
    quotes_path: Optional[Path] = None
    baskets: Baskets = field(default_factory=Baskets, compare=False, repr=False)
    allow_ledger_writes: bool = False

    def respond(
        self, method: str, target: str, body: bytes = b"", headers: Optional[Mapping[str, str]] = None
    ) -> Tuple[int, Dict[str, str], bytes]:
        method = (method or "").upper()
        path = urlsplit(target or "/").path or "/"
        try:
            status, response_headers, payload = self._route(
                method, path, body, headers or {}, urlsplit(target or "/").query
            )
        except WebAppError as error:
            status = error.status
            response_headers = {"Content-Type": JSON_TYPE}
            payload = _error_body(error.code, error.message, error.detail)
        return status, response_headers, payload

    def _route(
        self,
        method: str,
        path: str,
        body: bytes,
        headers: Mapping[str, str],
        query: str = "",
    ) -> Tuple[int, Dict[str, str], bytes]:
        if path in {"/ask", "/api/ask"} and method == "POST":
            try:
                pid, question = ask.request(body, _header(headers, "Content-Type"))
            except (ValueError, RecursionError) as error:
                raise WebAppError(400, "bad_question", "Select a prediction and ask a question (1 to 300 characters).") from error
            report = self.ledger.report(pid)
            result = ask.answer(report, question)
            if path == "/api/ask":
                return 200, {"Content-Type": JSON_TYPE}, _json(result)
            return self._ask_page(pid, result, report["prediction"])
        if method == "POST":
            if path in {"/basket/legs", "/api/basket/legs"}:
                return self._post_basket_leg(path, body, headers)
            lifecycle = slip_web.handle_post(self, path, body, headers)
            if lifecycle is not None:
                return lifecycle
            raise WebAppError(
                405,
                "method_not_allowed",
                "the draft basket is the only writable path; everything else reads",
                {"method": method, "path": path},
            )
        if method not in {"GET", "HEAD"}:
            raise WebAppError(
                405,
                "method_not_allowed",
                "this surface is read only; mutations run through the CLI",
                {"method": method, "path": path},
            )
        if path == "/ask":
            return self._ask_page(_form_value(parse_qs(query), "prediction_id"))
        path = slip_web.read_alias(path)
        if path == "/performance":
            report = (Path(__file__).parent / "assets" / "performance.html").read_text(encoding="utf-8")
            return 200, {"Content-Type": HTML_TYPE}, self._shell("Model performance", report).encode()
        if path in {"/backtest", "/api/backtest"}:
            try:
                payload = backtest.run_backtest(seed=backtest.parse_seed(query))
            except backtest.BacktestError as error:
                raise WebAppError(400, error.code, error.message, error.detail) from error
            if path == "/api/backtest":
                return 200, {"Content-Type": JSON_TYPE}, _json(payload)
            return 200, {"Content-Type": HTML_TYPE}, self._shell(
                "Backtest", backtest.render_html(payload)
            ).encode("utf-8")
        if path == "/teams" and scout.enabled():
            status, content = scout.page(query)
            return status, {"Content-Type": HTML_TYPE}, self._shell("Team scout", content).encode()
        if path in {"/", "/index.html"}:
            return 200, {"Content-Type": HTML_TYPE}, self._index_html().encode("utf-8")
        if path == "/healthz" or path == "/api/health":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.health())
        if path == "/api/fixtures":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.ledger.fixtures())
        if path == "/fixtures":
            return 200, {"Content-Type": HTML_TYPE}, self._fixtures_html().encode("utf-8")
        if path == "/api/jobs":
            return 200, {"Content-Type": JSON_TYPE}, _json(self.jobs())
        if path == "/jobs":
            return 200, {"Content-Type": HTML_TYPE}, self._jobs_html().encode("utf-8")
        if path.startswith("/api/jobs/"):
            job_id = unquote(path[len("/api/jobs/") :])
            return 200, {"Content-Type": JSON_TYPE}, _json(self.job(job_id))
        if path.startswith("/jobs/"):
            job_id = unquote(path[len("/jobs/") :])
            return 200, {"Content-Type": HTML_TYPE}, self._job_html(job_id).encode("utf-8")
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
        if path == "/api/basket":
            headers_out: Dict[str, str] = {"Content-Type": JSON_TYPE}
            payload, set_cookie = self._basket_payload(headers)
            if set_cookie:
                headers_out["Set-Cookie"] = set_cookie
            return 200, headers_out, _json(payload)
        if path == "/basket":
            headers_out = {"Content-Type": HTML_TYPE}
            state, set_cookie = self._basket_payload(headers)
            if set_cookie:
                headers_out["Set-Cookie"] = set_cookie
            return 200, headers_out, self._basket_html(state).encode("utf-8")
        raise WebAppError(404, "unknown_route", "no screen or endpoint at that path", {"path": path})

    def health(self) -> Dict[str, Any]:
        db = Path(self.ledger.path)
        payload: Dict[str, Any] = {
            "ok": True,
            "version": self.version,
            "mode": None,
            "db": str(db),
            "db_exists": db.exists(),
            "read_only": not self.allow_ledger_writes,
            "screens": [
                "/",
                "/fixtures",
                "/basket",
                "/slip",
                "/slips",
                "/slips/<id>",
                "/slips/<id>/settlement",
                "/api/slips",
                "/api/slips/<id>",
                "/api/slips/<id>/settlement",
                "/ask", "/api/ask", "/jobs", "/api/jobs", "/report/<id>",
                "/performance",
                "/backtest",
                "/api/backtest",
                *(["/teams"] if scout.enabled() else []),
                "/api/fixtures",
                "/api/basket",
                "/api/report/<id>",
            ],
            "writable": slip_web.writable_routes(self),
            "draft_state": "in memory, never the ledger",
        }
        if db.exists():
            try:
                payload["mode"] = self.ledger.fixtures().get("mode")
            except WebAppError as error:
                payload["ok"] = False
                payload["ledger_error"] = error.code
        return payload

    def _basket_payload(
        self, headers: Mapping[str, str]
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        """Draft review plus the fixture choices, and a cookie when one is minted."""

        token = _cookie(headers, BASKET_COOKIE)
        basket, issued = self.baskets.resolve(token)
        options = self.ledger.options(self.quotes_path)
        return self._draft_state(basket, options), _session_cookie(issued)

    @staticmethod
    def _draft_state(basket: Basket, options: Mapping[str, FixtureOption]) -> Dict[str, Any]:
        review, drift = basket.review(options)
        return {
            "slip": review.to_payload(),
            "pending_quote_changes": drift,
            "requires_review": bool(drift),
            "fixtures": _fixture_choices(options),
            "draft_state": "in memory, never the ledger",
            "freeze_hint": "freezing is a CLI step: run_slip.py freeze with the saved slip",
        }

    def _post_basket_leg(
        self, path: str, body: bytes, headers: Mapping[str, str]
    ) -> Tuple[int, Dict[str, str], bytes]:
        """Edit the session's draft slip. Never touches the ledger."""

        content_type = _header(headers, "content-type")
        if content_type.split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            raise WebAppError(
                415,
                "unsupported_media_type",
                "send the basket form as application/x-www-form-urlencoded",
                {"content_type": content_type or None},
            )
        try:
            form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError as error:
            raise WebAppError(400, "bad_form", "the form body is not utf-8") from error

        action = _form_value(form, "action").lower() or "select"
        fixture_id = _form_value(form, "fixture_id")
        outcome = _form_value(form, "outcome")

        options = self.ledger.options(self.quotes_path)
        basket, issued = self.baskets.resolve(_cookie(headers, BASKET_COOKIE))
        try:
            if action == "acknowledge":
                basket.acknowledge()
                detail = {"action": action}
            elif action == "select":
                outcome_status = basket.select(options, fixture_id, outcome)
                detail = {"action": action, "fixture_id": fixture_id, "outcome": outcome, "selection": outcome_status}
            elif action == "remove":
                removed = basket.remove(fixture_id)
                detail = {"action": action, "fixture_id": fixture_id, "removed": removed}
            elif action == "clear":
                basket.clear()
                detail = {"action": action}
            else:
                raise BasketError("action must be select, remove, clear, or acknowledge")
        except (BasketError, ParlayError) as error:
            raise WebAppError(
                400,
                "bad_basket_mutation",
                str(error),
                {"action": action, "fixture_id": fixture_id, "outcome": outcome},
            ) from error

        if path.startswith("/api/"):
            payload = self._draft_state(basket, options)
            payload["last_action"] = detail
            response = {"Content-Type": JSON_TYPE}
            cookie = _session_cookie(issued)
            if cookie:
                response["Set-Cookie"] = cookie
            return 200, response, _json(payload)

        out_headers = {"Location": "/basket"}
        cookie = _session_cookie(issued)
        if cookie:
            out_headers["Set-Cookie"] = cookie
        return 303, out_headers, b""

    def _basket_html(self, state: Mapping[str, Any]) -> str:
        slip = state["slip"]
        legs = slip["legs"]
        if legs:
            rows = "".join(
                "<tr>"
                f"<td>{html.escape(leg['home'])} vs {html.escape(leg['away'])}</td>"
                f"<td>{html.escape(leg['pick_label'])}</td>"
                f"<td>{_quote_label(leg['quote'])}</td>"
                f"<td>{leg['model_probability']:.3f}</td>"
                '<td><form class="inline" method="post" action="/basket/legs">'
                '<input type="hidden" name="action" value="remove">'
                f'<input type="hidden" name="fixture_id" value="{html.escape(leg["fixture_id"])}">'
                '<button class="quiet" type="submit">remove</button></form></td>'
                "</tr>"
                for leg in legs
            )
            draft = (
                "<h2>Draft review</h2>"
                "<table><thead><tr><th>fixture</th><th>pick</th><th>quote</th>"
                "<th>model p</th><th></th></tr></thead><tbody>"
                f"{rows}</tbody></table>"
                f"{_basket_summary(slip)}"
                '<form class="inline" method="post" action="/basket/legs">'
                '<input type="hidden" name="action" value="clear">'
                '<button class="quiet" type="submit">clear basket</button></form>'
            )
        else:
            draft = (
                '<div class="empty">No legs yet. Pick an outcome below. '
                "The draft stays in this browser session and disappears when the server stops.</div>"
            )

        notice = ""
        if state["pending_quote_changes"]:
            moves = "; ".join(
                f"{change['fixture_id']} {change['outcome']} {change['old_quote']} to {change['new_quote']}"
                for change in state["pending_quote_changes"]
            )
            notice = (
                '<div class="notice">Quotes moved since the pick: '
                f"{html.escape(moves)}. The draft needs a fresh review before anything is frozen."
                '<form method="post" action="/basket/legs">'
                '<button name="action" value="acknowledge">Acknowledge quote changes</button>'
                '</form></div>'
            )

        choices = "".join(
            '<div class="card">'
            f'<div class="teams">{html.escape(item["home"])} vs {html.escape(item["away"])}</div>'
            f'<div class="meta">{html.escape(item["kickoff"])} / {html.escape(item["fixture_id"])}</div>'
            '<form class="inline" method="post" action="/basket/legs">'
            '<input type="hidden" name="action" value="select">'
            f'<input type="hidden" name="fixture_id" value="{html.escape(item["fixture_id"])}">'
            + "".join(
                f'<button name="outcome" value="{outcome}">{html.escape(choice["label"])}'
                f'{" " + html.escape(choice["quote"]) if choice["quote"] else " (no quote)"}</button>'
                for outcome, choice in item["outcomes"].items()
            )
            + "</form></div>"
            for item in state["fixtures"]
        ) or '<div class="empty">No fixtures in the latest frozen run yet.</div>'

        if self.allow_ledger_writes:
            freeze_note = (
                "ledger writes are enabled, so freezing records a slip in the ledger."
            )
        else:
            freeze_note = (
                "freezing a slip is still a CLI step, so nothing here becomes a record."
            )
        body = (
            "<h1>Draft basket</h1>"
            '<p class="meta">Synthetic 1X2 only. The draft lives in this browser session; '
            f"{freeze_note}</p>"
            f"{notice}{draft}{slip_web.basket_forms(self, state)}<h2>Pick outcomes</h2>{choices}"
        )
        return self._shell("Draft basket", body)

    def _shell(self, title: str, body: str) -> str:
        teams = '<a href="/teams">Team scout</a>' if scout.enabled() else ''
        return (
            "<!doctype html>\n<html lang=\"en\">\n<head>\n"
            "<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{html.escape(title)}</title>\n"
            f"<style>{STYLE}</style>\n</head>\n<body>\n<main>\n"
            '<nav><a class="brand" href="/"><i>C/P</i> Court and Pitch</a>'
            f'<a href="/">Overview</a>{teams}<a href="/performance">Performance</a><a href="/backtest">Backtest</a><a href="/fixtures">Fixtures</a>'
            '<a href="/basket">Basket</a><a href="/slips">Slips</a><a href="/ask">Ask</a><a href="/jobs">Jobs</a></nav>\n'
            f"{body}\n<footer>Court and Pitch {html.escape(self.version)}. "
            + (
                "Frozen ledger, web ledger writes enabled. "
                if self.allow_ledger_writes
                else "Frozen ledger, read only, plus a draft basket that lives in memory. "
            )
            + "Ledger probabilities are frozen. Match Lab simulations are computed separately.</footer>\n"
            "</main>\n</body>\n</html>\n"
        )

    @staticmethod
    def _match_card(fixture: Mapping[str, Any]) -> str:
        outcomes = fixture["outcomes"]
        segments = "".join(
            f'<span style="width:{item["probability"]:.3%}"></span>' for item in outcomes
        )
        values = "".join(
            f'<div>{item["label"]}<b>{item["percent"]}</b></div>' for item in outcomes
        )
        revision = fixture["fixture_revision"]
        badge = "" if revision is None else f"Rev {html.escape(str(revision))}"
        kickoff = html.escape(fixture["kickoff"]).replace("T", " ").replace("+00:00", " UTC")
        return (
            '<article class="match"><div class="line tag">'
            f'<time>{kickoff}</time><span>{badge}</span></div>'
            f'<h3>{html.escape(fixture["home"])} <small>vs</small> {html.escape(fixture["away"])}</h3>'
            f'<div class="split" aria-hidden="true">{segments}</div><div class="odds">{values}</div>'
            f'<a class="report" href="/report/{html.escape(fixture["prediction_id"])}">View report ↗</a>'
            '</article>'
        )

    def _index_html(self) -> str:
        try:
            data = self.ledger.fixtures(with_outcomes=True)
        except WebAppError as failure:
            return self._shell("Court and Pitch", (
                '<h1>Forecast board</h1><div class="empty"><strong>ledger unavailable</strong> '
                f'{html.escape(failure.code)}: {html.escape(failure.message)}</div>'
            ))
        items = data["fixtures"]
        mode = html.escape(data["mode"] or "no run yet")
        cutoff = html.escape(data["as_of"] or "Not set").replace("T", " ").replace("+00:00", " UTC")
        snapshot = html.escape(data["snapshot_hash"] or "Not created")
        rows = "".join(self._match_card(item) for item in items) or (
            '<div class="empty">No stored fixtures yet. Run <code>python3 run_forecast.py</code> '
            'to build the ledger.</div>'
        )
        body = (
            '<header class="hero">'
            '<svg viewBox="0 0 400 300" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2">'
            '<path opacity=".35" d="M10 10H390V290H10Z M200 10V290 M10 75H78V225H10 M390 75H322V225H390"/>'
            '<circle cx="200" cy="150" r="45" opacity=".5"/>'
            '<path stroke-dasharray="5 6" d="M45 195Q170 15 310 143L376 112"/>'
            '<circle cx="45" cy="195" r="7" fill="currentColor"/>'
            '<circle cx="310" cy="143" r="7" fill="currentColor"/></svg>'
            f'<span class="mode">mode: {mode}</span><h1>Forecast board</h1>'
            f'<p>Data cutoff: {cutoff}</p></header>'
            f'<h2>Fixtures ({len(items)})</h2><div class="grid">{rows}</div>'
            '<details><summary>Snapshot &amp; API</summary>'
            f'<p><code>{snapshot}</code></p><a href="/api/health">/api/health</a> · '
            '<a href="/api/fixtures">/api/fixtures</a></details>'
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

    def _ask_page(self, pid, result=None, prediction=None):
        fixtures = self.ledger.fixtures()["fixtures"]
        if pid and not any(row["prediction_id"] == pid for row in fixtures):
            fixtures.append(prediction or self.ledger.report(pid)["prediction"])
        page = ask.page(fixtures, pid, result)
        return 200, {"Content-Type": HTML_TYPE}, self._shell("Ask", page).encode()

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
            f'<p><a href="/ask?prediction_id={html.escape(prediction_id)}">Ask about this forecast</a></p>'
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

    def jobs(self) -> Dict[str, Any]:
        return {"jobs": self.jobs_ledger.jobs() if self.jobs_ledger is not None else []}

    def job(self, job_id: str) -> Dict[str, Any]:
        if self.jobs_ledger is None:
            raise WebAppError(404, "unknown_job", "no job ledger is attached", {"job_id": job_id})
        return self.jobs_ledger.job(job_id)

    def _jobs_html(self) -> str:
        rows = self.jobs()["jobs"]
        if self.jobs_ledger is None:
            listing = "<div class=\"empty\">No job ledger is attached. Jobs are registered with jobs.py.</div>"
        elif not rows:
            listing = "<div class=\"empty\">The job ledger has no registered jobs.</div>"
        else:
            body = "".join(
                "<tr>"
                f"<td><a href=\"/jobs/{html.escape(row['job_id'], quote=True)}\">"
                f"<code>{html.escape(row['job_id'])}</code></a></td>"
                f"<td>{html.escape(row['report_kind'])}</td>"
                f"<td>{html.escape(row['state'])}</td>"
                f"<td>{html.escape(row['reason'] or '')}</td>"
                f"<td>{html.escape(row['latest_snapshot'] or 'Not run')}</td>"
                f"<td>{html.escape(', '.join(row['failed_sources']) or 'None')}</td>"
                f"<td class=\"meta\">{html.escape(row['updated_at'])}</td>"
                "</tr>"
                for row in rows
            )
            listing = (
                "<table><thead><tr><th>Job</th><th>Kind</th><th>State</th>"
                "<th>Reason</th><th>Snapshot</th><th>Failed sources</th><th>Updated</th></tr></thead>"
                f"<tbody>{body}</tbody></table>"
            )
        return self._shell(
            "Jobs",
            "<h1>Jobs</h1>"
            "<p class=\"meta\">Read only. State changes go through jobs.py, not this screen.</p>"
            f"{listing}",
        )

    def _job_html(self, job_id: str) -> str:
        detail = self.job(job_id)
        job = detail["job"]
        snapshots = detail["snapshots"]
        if snapshots:
            body = "".join(
                "<tr>"
                f"<td><code>{html.escape(row['run_id'])}</code></td>"
                f"<td>{html.escape(row['status'])}</td>"
                f"<td>{html.escape(', '.join(row['failed_sources']) or 'None')}</td>"
                f"<td class=\"num\">{int(row['is_complete'])}</td>"
                f"<td class=\"meta\">{html.escape(row['created_at'])}</td>"
                "</tr>"
                for row in snapshots
            )
            listing = (
                "<table><thead><tr><th>Run</th><th>Status</th><th>Failed sources</th>"
                "<th class=\"num\">Complete</th><th>Created</th></tr></thead>"
                f"<tbody>{body}</tbody></table>"
            )
        else:
            listing = "<div class=\"empty\">No snapshots yet. This job has not produced a run.</div>"
        return self._shell(
            job["job_id"],
            "<h1><code>" + html.escape(job["job_id"]) + "</code></h1>"
            f"<p><span class=\"mode\">{html.escape(job['state'])}</span> "
            f"{html.escape(job['report_kind'])}</p>"
            f"<p class=\"meta\">reason: {html.escape(job['reason'] or 'none')} | "
            f"updated {html.escape(job['updated_at'])}</p>"
            f"<h2>Snapshots</h2>{listing}"
            "<p class=\"meta\"><a href=\"/jobs\">back to jobs</a></p>",
        )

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
            if not isinstance(legs, list) or not all(isinstance(leg, dict) for leg in legs):
                raise WebAppError(
                    500,
                    "settlement_unreadable",
                    f"{slip_id}: settlement revision {row['settlement_version']} legs must be a list of objects",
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
                        for leg in legs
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
            'settlement</a> | <a href="/slips">back to slips</a></p>'
            f"{slip_web.slip_forms(self, item)}"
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
        settlement_note = (
            "Ledger writes are enabled. Use the form below to append a settlement revision."
            if self.allow_ledger_writes
            else "Read only. This page repeats the stored revision and "
            "does not settle the slip itself."
        )
        body = (
            f'<h1>Settlement <code>{html.escape(payload["slip_id"][:12])}</code></h1>'
            f'<p class="meta">{settlement_note}</p>'
            f"{body_rows}"
            f"{slip_web.settlement_forms(self, payload['slip_id'])}"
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
    if app.allow_ledger_writes and host not in LOOPBACK_HOSTS:
        raise WebAppError(400, "local_only", "Ledger writes require a loopback host")

    class Handler(BaseHTTPRequestHandler):
        server_version = "CourtPitch/" + app.version
        protocol_version = "HTTP/1.1"

        def _finish(self, method: str) -> None:
            if app.allow_ledger_writes and method == "POST":
                authority = self.headers.get("Host", "").lower()
                local = {f"{h}:{getattr(self.server, 'server_port', None)}" for h in ("127.0.0.1", "localhost", "[::1]")}
                if authority not in local or self.headers.get("Origin") not in (None, "http://" + authority):
                    self.send_error(403, "Local requests only")
                    return
            length = int(self.headers.get("Content-Length") or 0)
            headers_in = {name: value for name, value in self.headers.items()}
            if length > MAX_BODY:
                status, headers, payload = 413, {"Content-Type": JSON_TYPE}, _error_body(
                    "body_too_large",
                    f"request bodies are limited to {MAX_BODY} bytes",
                    {"content_length": length},
                )
                self.close_connection = True
            else:
                body = self.rfile.read(length) if length else b""
                status, headers, payload = app.respond(method, self.path, body, headers_in)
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