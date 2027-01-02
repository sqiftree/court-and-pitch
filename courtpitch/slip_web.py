"""Lifecycle routes for web slips: freeze, result revisions, and settlement.

The handlers here are only reachable when the app was created with explicit
ledger writes enabled. The default app stays read only, and every write is
delegated to ``SlipStore`` so immutability triggers and append-only revisions
apply exactly as they do on the CLI.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, NoReturn, Optional, Tuple
from urllib.parse import parse_qs, unquote

from courtpitch.basket import BasketError
from courtpitch.parlay import DEFAULT_RULE_VERSION, DraftQuoteDriftError, ParlayError
from courtpitch.settlement import MatchResultRevision, SettlementError
from courtpitch.slip_store import SlipStore, SlipStoreError

JSON_TYPE = "application/json; charset=utf-8"
HTML_TYPE = "text/html; charset=utf-8"

FREEZE_PATHS = frozenset(
    {"/api/slip/freeze", "/api/basket/freeze", "/basket/freeze", "/slip/freeze"}
)
_RESULT_RE = re.compile(r"^/(api/)?(?:slips|slip)/([^/]+)/results?$")
_SETTLE_RE = re.compile(r"^/(api/)?(?:slips|slip)/([^/]+)/settle$")


def _fail(
    status: int,
    code: str,
    message: str,
    detail: Optional[Mapping[str, Any]] = None,
) -> NoReturn:
    from courtpitch.webapp import WebAppError

    raise WebAppError(status, code, message, detail)


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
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


def is_lifecycle_path(path: str) -> bool:
    return bool(
        path in FREEZE_PATHS or _RESULT_RE.match(path) or _SETTLE_RE.match(path)
    )


def read_alias(path: str) -> str:
    """PRD screen names (``/slip``) share the existing ``/slips`` views."""

    if path == "/slip":
        return "/basket"
    if path.startswith("/api/slip/"):
        rest = path[len("/api/slip/") :]
        if rest.endswith("/settle"):
            rest = rest[: -len("/settle")] + "/settlement"
        return "/api/slips/" + rest
    if path.startswith("/slip/"):
        rest = path[len("/slip/") :]
        if rest.endswith("/settle"):
            rest = rest[: -len("/settle")] + "/settlement"
        return "/slips/" + rest
    if path.startswith("/slips/") and path.endswith("/settle"):
        return path[: -len("/settle")] + "/settlement"
    if path.startswith("/api/slips/") and path.endswith("/settle"):
        return path[: -len("/settle")] + "/settlement"
    return path


def writable_routes(app: Any) -> List[str]:
    routes = ["POST /basket/legs"]
    if getattr(app, "allow_ledger_writes", False):
        routes.extend(
            [
                "POST /api/slip/freeze",
                "POST /api/slips/<id>/results",
                "POST /api/slips/<id>/settle",
            ]
        )
    return routes


def _freeze_form(app: Any) -> str:
    try:
        cutoff = app.ledger.fixtures().get("as_of") or ""
    except Exception:
        cutoff = ""
    return (
        "<h2>Freeze this draft</h2>"
        '<p class="meta">Ledger writes are enabled for this process. Freezing records '
        "the reviewed draft and its exact quotes in the ledger. A frozen slip is immutable.</p>"
        '<form class="scout" method="post" action="/basket/freeze">'
        "<label>cutoff (UTC ISO 8601)"
        f'<input name="cutoff" value="{html.escape(cutoff, quote=True)}" '
        'placeholder="2025-09-01T05:00:00+00:00"></label>'
        "<label>frozen at (UTC ISO 8601)"
        '<input name="frozen_at" placeholder="2025-09-05T10:00:00+00:00"></label>'
        "<label>rule version"
        f'<input name="rule_version" value="{html.escape(DEFAULT_RULE_VERSION, quote=True)}">'
        "</label>"
        '<button type="submit">Freeze slip</button>'
        "</form>"
    )


def basket_forms(app: Any, state: Mapping[str, Any]) -> str:
    if not getattr(app, "allow_ledger_writes", False):
        return ""
    if not state.get("slip", {}).get("legs"):
        return ""
    return _freeze_form(app)


def _settle_form(slip_id: str) -> str:
    escaped = html.escape(slip_id, quote=True)
    return (
        "<h2>Settle slip</h2>"
        '<p class="meta">Settlement appends a revision. Earlier revisions stay in the ledger.</p>'
        f'<form class="scout" method="post" action="/slips/{escaped}/settle">'
        "<label>evaluated at (UTC ISO 8601)"
        '<input name="evaluated_at" placeholder="2025-09-07T18:05:00+00:00"></label>'
        '<button type="submit">Settle slip</button>'
        "</form>"
    )


def slip_forms(app: Any, item: Mapping[str, Any]) -> str:
    if not getattr(app, "allow_ledger_writes", False):
        return ""
    slip_id = str(item["slip_id"])
    escaped = html.escape(slip_id, quote=True)
    options = "".join(
        f'<option value="{html.escape(str(leg["fixture_id"]), quote=True)}">'
        f'{html.escape(str(leg["fixture_id"]))} {html.escape(str(leg.get("outcome") or ""))} '
        f'{html.escape(str(leg.get("pick_label") or ""))}</option>'
        for leg in item["legs"]
    )
    return (
        "<h2>Record result</h2>"
        '<p class="meta">Results are append only. A correction needs a new version and '
        "the version it supersedes.</p>"
        f'<form class="scout" method="post" action="/slips/{escaped}/results">'
        f'<label>fixture<select name="fixture_id">{options}</select></label>'
        '<label>result version<input name="result_version" type="number" min="1" value="1">'
        "</label>"
        "<label>observed at (UTC ISO 8601)"
        '<input name="observed_at" placeholder="2025-09-07T11:00:00+00:00"></label>'
        '<label>status<select name="status">'
        '<option value="final">final</option>'
        '<option value="pending">pending</option>'
        '<option value="postponed">postponed</option>'
        '<option value="void">void</option></select></label>'
        '<label>outcome<select name="actual_outcome">'
        '<option value="">(not final)</option>'
        '<option value="H">Home win</option>'
        '<option value="D">Draw</option>'
        '<option value="A">Away win</option></select></label>'
        '<label>home goals<input name="home_goals" type="number" min="0"></label>'
        '<label>away goals<input name="away_goals" type="number" min="0"></label>'
        '<label>void reason<input name="void_reason"></label>'
        '<label>supersedes version<input name="supersedes_version" type="number" min="1">'
        "</label>"
        '<label>note<input name="note"></label>'
        '<button type="submit">Record result</button>'
        "</form>"
        f"{_settle_form(slip_id)}"
    )


def settlement_forms(app: Any, slip_id: str) -> str:
    if not getattr(app, "allow_ledger_writes", False):
        return ""
    escaped = html.escape(slip_id, quote=True)
    return (
        _settle_form(slip_id)
        + '<p class="meta"><a href="/slips/'
        + escaped
        + '">record a result on the slip page</a></p>'
    )


def _require_writes(app: Any, path: str) -> None:
    if not getattr(app, "allow_ledger_writes", False):
        _fail(
            403,
            "writes_disabled",
            "ledger writes are disabled; start the app with --allow-ledger-writes",
            {"path": path, "flag": "--allow-ledger-writes"},
        )


def _parse_fields(body: bytes, headers: Mapping[str, str]) -> Dict[str, str]:
    content_type = _header(headers, "content-type")
    media = content_type.split(";")[0].strip().lower()
    if media == "application/json":
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            _fail(
                400,
                "bad_json",
                "the request body is not valid JSON",
                {"reason": str(error)},
            )
        if not isinstance(data, dict):
            _fail(400, "bad_json", "the JSON body must be an object", {})
        fields: Dict[str, str] = {}
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                _fail(
                    400,
                    "bad_field",
                    f"field {key} must be a scalar value",
                    {"field": str(key)},
                )
            fields[str(key)] = "" if value is None else str(value)
        return fields
    if media == "application/x-www-form-urlencoded":
        try:
            form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError as error:
            _fail(400, "bad_form", "the form body is not utf-8", {"reason": str(error)})
        return {key: (values[0] if values else "") for key, values in form.items()}
    _fail(
        415,
        "unsupported_media_type",
        "send lifecycle fields as application/json or application/x-www-form-urlencoded",
        {"content_type": content_type or None},
    )
    return {}


def _field(fields: Mapping[str, str], name: str) -> str:
    return (fields.get(name) or "").strip()


def _freeze(
    app: Any, path: str, body: bytes, headers: Mapping[str, str]
) -> Tuple[int, Dict[str, str], bytes]:
    from courtpitch.webapp import BASKET_COOKIE, _session_cookie

    fields = _parse_fields(body, headers)
    token = _cookie(headers, BASKET_COOKIE)
    basket, issued = app.baskets.resolve(token)
    options = app.ledger.options(app.quotes_path)
    try:
        snapshot = basket.freeze_snapshot(options)
    except DraftQuoteDriftError as error:
        changes = [change.to_payload() for change in error.changes]
        detail: Dict[str, Any] = {"changes": changes}
        if changes:
            detail["fixture_id"] = changes[0]["fixture_id"]
        _fail(409, "draft_quote_drift", str(error), detail)
    except BasketError as error:
        _fail(400, "bad_freeze", str(error), {"field": "basket"})
    except ParlayError as error:
        _fail(400, "bad_freeze", str(error), {})

    cutoff = _field(fields, "cutoff")
    if not cutoff:
        cutoff = app.ledger.fixtures().get("as_of") or ""
    if not cutoff:
        _fail(400, "bad_freeze", "cutoff is required when the ledger has no run", {"field": "cutoff"})
    frozen_at = _field(fields, "frozen_at") or datetime.now(timezone.utc).isoformat()
    rule_version = _field(fields, "rule_version") or DEFAULT_RULE_VERSION

    with SlipStore(app.ledger.path) as store:
        try:
            outcome = store.freeze_slip(
                snapshot,
                cutoff=cutoff,
                frozen_at=frozen_at,
                rule_version=rule_version,
                current_options=options,
            )
        except DraftQuoteDriftError as error:
            changes = [change.to_payload() for change in error.changes]
            detail = {"changes": changes}
            if changes:
                detail["fixture_id"] = changes[0]["fixture_id"]
            _fail(409, "draft_quote_drift", str(error), detail)
        except SlipStoreError as error:
            message = str(error)
            if (
                "explicit UTC offset" in message
                or "not valid ISO 8601" in message
                or "non-empty" in message
            ):
                _fail(400, "bad_freeze", message, {"field": "cutoff/frozen_at"})
            detail = {"reason": message}
            match = re.match(r"^([A-Za-z0-9_.-]+):", message)
            if match:
                detail["fixture_id"] = match.group(1)
            _fail(409, "freeze_conflict", message, detail)

    slip = outcome.slip
    payload = {
        "slip_id": slip.slip_id,
        "cutoff": slip.cutoff,
        "frozen_at": slip.frozen_at,
        "inserted": outcome.inserted,
        "skipped": outcome.skipped,
        "combined_quote_display": slip.combined_quote_display,
        "joint_probability_status": slip.joint_probability_status,
        "legs": [
            {
                "fixture_id": leg.fixture_id,
                "outcome": leg.outcome,
                "pick_label": leg.pick_label,
                "quote_display": leg.quote_display,
                "quote_exact": leg.quote_exact,
            }
            for leg in slip.legs
        ],
        "slip": slip.to_payload(),
    }
    cookie = _session_cookie(issued)
    if path.startswith("/api/"):
        response = {"Content-Type": JSON_TYPE}
        if cookie:
            response["Set-Cookie"] = cookie
        return 200, response, _json_bytes(payload)
    out_headers = {"Location": f"/slips/{slip.slip_id}"}
    if cookie:
        out_headers["Set-Cookie"] = cookie
    return 303, out_headers, b""


def _parse_int(fields: Mapping[str, str], name: str, *, required: bool) -> Optional[int]:
    raw = _field(fields, name)
    if not raw:
        if required:
            _fail(
                400,
                "bad_result",
                f"{name} is required and must be an integer",
                {"field": name},
            )
        return None
    try:
        return int(raw)
    except ValueError:
        _fail(
            400,
            "bad_result",
            f"{name} must be an integer",
            {"field": name, "value": raw},
        )
    return None


def _record_result(
    app: Any,
    api: bool,
    slip_id: str,
    body: bytes,
    headers: Mapping[str, str],
) -> Tuple[int, Dict[str, str], bytes]:
    fields = _parse_fields(body, headers)
    item = app.slip(slip_id)
    fixture_id = _field(fields, "fixture_id")
    if not fixture_id:
        _fail(400, "bad_result", "fixture_id is required", {"field": "fixture_id"})
    if fixture_id not in {leg["fixture_id"] for leg in item["legs"]}:
        _fail(
            400,
            "bad_result",
            f"fixture {fixture_id} is not a leg of slip {slip_id}",
            {"field": "fixture_id", "slip_id": slip_id},
        )
    try:
        revision = MatchResultRevision(
            fixture_id=fixture_id,
            result_version=_parse_int(fields, "result_version", required=True),
            observed_at=_field(fields, "observed_at"),
            status=_field(fields, "status"),
            actual_outcome=_field(fields, "actual_outcome") or None,
            home_goals=_parse_int(fields, "home_goals", required=False),
            away_goals=_parse_int(fields, "away_goals", required=False),
            void_reason=_field(fields, "void_reason") or None,
            supersedes_version=_parse_int(fields, "supersedes_version", required=False),
            note=_field(fields, "note") or None,
        )
    except SettlementError as error:
        _fail(
            400,
            "bad_result",
            str(error),
            {"slip_id": slip_id, "fixture_id": fixture_id},
        )
    with SlipStore(app.ledger.path) as store:
        try:
            outcome = store.record_result(revision)
        except SlipStoreError as error:
            _fail(
                409,
                "settlement_conflict",
                str(error),
                {"slip_id": slip_id, "fixture_id": fixture_id},
            )
    payload = {
        "slip_id": slip_id,
        "inserted": outcome.inserted,
        "skipped": outcome.skipped,
        "revision": outcome.revision.to_payload(),
    }
    if api:
        return 200, {"Content-Type": JSON_TYPE}, _json_bytes(payload)
    return 303, {"Location": f"/slips/{slip_id}/settlement"}, b""


def _settle(
    app: Any,
    api: bool,
    slip_id: str,
    body: bytes,
    headers: Mapping[str, str],
) -> Tuple[int, Dict[str, str], bytes]:
    fields = _parse_fields(body, headers)
    app.slip(slip_id)
    evaluated_at = _field(fields, "evaluated_at") or datetime.now(timezone.utc).isoformat()
    with SlipStore(app.ledger.path) as store:
        try:
            outcome = store.settle_slip(slip_id, evaluated_at=evaluated_at)
        except SlipStoreError as error:
            message = str(error)
            if "explicit UTC offset" in message or "not valid ISO 8601" in message:
                _fail(400, "bad_evaluation", message, {"field": "evaluated_at"})
            if "frozen slip not found" in message:
                _fail(404, "unknown_slip", "no frozen slip with that id", {"slip_id": slip_id})
            _fail(409, "settlement_conflict", message, {"slip_id": slip_id})
    settlement = outcome.settlement
    payload = {
        "slip_id": slip_id,
        "settlement_version": outcome.settlement_version,
        "supersedes_version": outcome.supersedes_version,
        "evaluated_at": outcome.evaluated_at,
        "inserted": outcome.inserted,
        "skipped": outcome.skipped,
        "status": settlement.status,
        "original_combined_quote_display": settlement.original_combined_quote_display,
        "settled_quote_display": settlement.settled_quote_display,
        "settlement": settlement.to_payload(),
    }
    if api:
        return 200, {"Content-Type": JSON_TYPE}, _json_bytes(payload)
    return 303, {"Location": f"/slips/{slip_id}/settlement"}, b""


def handle_post(
    app: Any, path: str, body: bytes, headers: Mapping[str, str]
) -> Optional[Tuple[int, Dict[str, str], bytes]]:
    if not is_lifecycle_path(path):
        return None
    _require_writes(app, path)
    if path in FREEZE_PATHS:
        return _freeze(app, path, body, headers)
    result = _RESULT_RE.match(path)
    if result:
        return _record_result(
            app, bool(result.group(1)), unquote(result.group(2)), body, headers
        )
    settle = _SETTLE_RE.match(path)
    if settle:
        return _settle(app, bool(settle.group(1)), unquote(settle.group(2)), body, headers)
    _fail(404, "unknown_route", "no lifecycle route at that path", {"path": path})
