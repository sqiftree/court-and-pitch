#!/usr/bin/env python3
"""Build a standalone synthetic 1X2 parlay slip and replay report as ``index.html``.

Calls ``run_forecast.py`` with the synthetic sample request and schedule feed,
reads every frozen prediction back from SQLite, verifies CLI vs SQLite
agreement, attaches validated synthetic sample decimal quotes, and optionally
embeds one frozen slip and its immutable settlement and correction history
loaded from SQLite via ``--db`` and ``--slip-id``.

Persistence happens offline in SQLite via ``run_slip.py``; the generated
``index.html`` is a standalone read-only static artifact containing no database
and no external assets.

Usage::

    python3 build_slip_demo.py --output-dir build/slip
    python3 build_slip_demo.py --output-dir build/slip --db /tmp/slip.sqlite --slip-id <ID>
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.parlay import (  # noqa: E402
    OUTCOMES,
    ParlayError,
    load_synthetic_quotes,
)
from courtpitch.slip_store import SlipStore, SlipStoreError  # noqa: E402

DEFAULT_INPUT = ROOT / "data" / "synthetic_upcoming.json"
DEFAULT_SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
DEFAULT_QUOTES = ROOT / "data" / "synthetic_quotes.json"
ASSETS_DIR = ROOT / "courtpitch" / "assets"
SLIP_CSS_PATH = ASSETS_DIR / "slip_demo.css"
SLIP_JS_PATH = ASSETS_DIR / "slip_demo.js"
ASSISTANT_JS_PATH = ROOT / "courtpitch" / "assistant_page.js"
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"
MARKER = "courtpitch-synthetic-parlay-slip"


def _load_inline_asset(path: Path, forbidden: str) -> str:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise SlipBuildError(f"missing static source asset {path}: {error}") from error
    if forbidden in text.lower():
        raise SlipBuildError(f"source asset {path.name} contains forbidden closing tag {forbidden!r}")
    return text


class SlipBuildError(RuntimeError):
    """The slip demo cannot be built without guessing."""


def display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_forecast_cli(
    input_path: Path, schedule_path: Path, as_of: str, db_path: Path
) -> Dict[str, Any]:
    command = [
        sys.executable,
        str(ROOT / "run_forecast.py"),
        "--input",
        str(input_path),
        "--as-of",
        as_of,
        "--db",
        str(db_path),
        "--schedule",
        str(schedule_path),
        "--json",
    ]
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "no error output"
        raise SlipBuildError(f"run_forecast.py failed with exit {result.returncode}: {message}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SlipBuildError(f"run_forecast.py did not print JSON: {error}") from error
    if not isinstance(payload, Mapping):
        raise SlipBuildError("run_forecast.py printed JSON that is not an object")
    return dict(payload)


def read_and_verify_fixtures(
    db_path: Path, cli_payload: Mapping[str, Any]
) -> Dict[str, Any]:
    upcoming = cli_payload.get("upcoming", [])
    if len(upcoming) < 2:
        raise SlipBuildError("at least two distinct upcoming fixtures are required")

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        run_row = connection.execute(
            "SELECT * FROM forecast_runs WHERE snapshot_hash = ?",
            (cli_payload.get("snapshot_hash"),),
        ).fetchone()
        if run_row is None:
            raise SlipBuildError("forecast run row missing from SQLite")
        run = dict(run_row)
        if cli_payload.get("as_of") != run["as_of"]:
            raise SlipBuildError("CLI and SQLite disagree on as_of")
        if cli_payload.get("mode") != run["mode"]:
            raise SlipBuildError("CLI and SQLite disagree on mode")

        verified: List[Dict[str, Any]] = []
        for item in upcoming:
            fixture_id = item["fixture_id"]
            rows = connection.execute(
                "SELECT * FROM predictions WHERE fixture_id = ? ORDER BY frozen_at DESC",
                (fixture_id,),
            ).fetchall()
            if len(rows) != 1:
                raise SlipBuildError(
                    f"{fixture_id}: expected 1 frozen prediction row, found {len(rows)}"
                )
            pred = dict(rows[0])
            pred_probs = json.loads(pred["probs"])
            checks = {
                "prediction_id": (item.get("prediction_id"), pred["prediction_id"]),
                "probs": (item.get("probs"), pred_probs),
                "kickoff": (item.get("kickoff"), pred["kickoff"]),
                "home": (item.get("home"), pred["home"]),
                "away": (item.get("away"), pred["away"]),
                "history_size": (item.get("history_size"), pred["history_size"]),
                "snapshot_hash": (cli_payload.get("snapshot_hash"), pred["snapshot_hash"]),
            }
            for field, (from_cli, from_db) in checks.items():
                if from_cli != from_db:
                    raise SlipBuildError(
                        f"{fixture_id}: CLI and SQLite disagree on {field}"
                    )
            if pred.get("fixture_revision") is None:
                raise SlipBuildError(f"{fixture_id}: missing linked fixture_revision")
            verified.append(
                {
                    "fixture_id": pred["fixture_id"],
                    "kickoff": pred["kickoff"],
                    "home": pred["home"],
                    "away": pred["away"],
                    "prediction_id": pred["prediction_id"],
                    "probs": pred_probs,
                    "history_size": pred["history_size"],
                    "schedule_revision": pred["fixture_revision"],
                }
            )
    finally:
        connection.close()

    return {"run": run, "fixtures": verified}


def build_slip_data(
    input_path: Path,
    schedule_path: Path,
    quotes_path: Path,
    as_of: str,
    *,
    db_path: Optional[Path] = None,
    slip_id: Optional[str] = None,
    settlement_version: Optional[int] = None,
) -> Dict[str, Any]:
    quotes_by_fixture = load_synthetic_quotes(quotes_path)

    with tempfile.TemporaryDirectory(prefix="courtpitch-slip-") as temporary:
        temp_db = Path(temporary) / "frozen.sqlite"
        cli_payload = run_forecast_cli(input_path, schedule_path, as_of, temp_db)
        verified = read_and_verify_fixtures(temp_db, cli_payload)

    replay_report: Optional[Dict[str, Any]] = None
    if db_path is not None and slip_id is not None:
        if not db_path.is_file():
            raise SlipBuildError(f"SQLite ledger not found: {db_path}")
        with SlipStore(db_path) as store:
            replay_report = store.load_replay_report(
                slip_id,
                settlement_version=settlement_version,
            )

    run = verified["run"]
    fixtures_payload: List[Dict[str, Any]] = []
    quote_meta: Dict[str, str] = {}
    for fixture in verified["fixtures"]:
        fid = fixture["fixture_id"]
        fixture_quotes = quotes_by_fixture.get(fid, {})
        serialized_quotes: Dict[str, Any] = {}
        for code in OUTCOMES:
            quote = fixture_quotes.get(code)
            if quote is not None:
                serialized_quotes[code] = quote.to_payload()
                if not quote_meta:
                    quote_meta = {
                        "source": quote.source,
                        "quote_version": quote.quote_version,
                        "observed_at": quote.observed_at,
                        "market_rule": quote.market_rule,
                        "market": quote.market,
                    }
            else:
                serialized_quotes[code] = None
        fixtures_payload.append({**fixture, "quotes": serialized_quotes})

    replay = bool(run["replay"])
    frozen_at = run["frozen_at"]
    scenario_freeze = None
    if replay_report is not None:
        scenario_slip = replay_report.get("slip") or {}
        scenario_freeze = scenario_slip.get("frozen_at")
    if replay:
        status_note = (
            f"Forecast run recorded at {frozen_at}, after kickoff, so this page "
            "is a synthetic replay and not an on-time forecast."
        )
        if scenario_freeze:
            status_note += (
                f" The slip itself was frozen at {scenario_freeze} on the "
                "simulated scenario clock."
            )
        else:
            status_note += " Slip timestamps use the simulated scenario clock."
    else:
        status_note = (
            f"Forecast run recorded at {frozen_at}, before kickoff, so this is a "
            "pre-kickoff forecast for synthetic fixtures."
        )

    return {
        "marker": MARKER,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run": {
            "snapshot_hash": run["snapshot_hash"],
            "mode": run["mode"],
            "as_of": run["as_of"],
            "frozen_at": frozen_at,
            "replay": replay,
            "status_note": status_note,
        },
        "quote_meta": quote_meta,
        "fixtures": fixtures_payload,
        "replay_report": replay_report,
        "inputs": {
            "request": {
                "path": display_path(input_path),
                "sha256": sha256_file(input_path),
            },
            "schedule": {
                "path": display_path(schedule_path),
                "sha256": sha256_file(schedule_path),
            },
            "quotes": {
                "path": display_path(quotes_path),
                "sha256": sha256_file(quotes_path),
            },
        },
    }


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return html.escape(value)
    text = parsed.strftime("%a %d %b %Y, %H:%M")
    offset = parsed.strftime("%z")
    label = f"UTC{offset[:3]}:{offset[3:]}" if offset else "UTC"
    return html.escape(f"{text} ({label})")


def _stamp(value: Optional[str]) -> str:
    return html.escape((value or "unknown").replace("T", " ", 1))


def _status_pill_class(status: str) -> str:
    if status == "won":
        return "pill status-won"
    if status == "lost":
        return "pill status-lost"
    if status == "void":
        return "pill status-void"
    return "pill warn"


def _anchor_id(field: str) -> str:
    from courtpitch.assistant import citation_anchor

    return html.escape(citation_anchor(field))


def _assistant_chips(data: Mapping[str, Any]) -> str:
    from courtpitch.assistant import suggested_questions

    return "\n        ".join(
        f'<button type="button" class="chip" data-question="{html.escape(question)}">{html.escape(question)}</button>'
        for question in suggested_questions(data)
    )


def _replay_section_html(
    replay_report: Optional[Mapping[str, Any]], page_replay: bool = False
) -> str:
    if replay_report is None:
        return ""

    slip = replay_report["slip"]
    current = replay_report["current_settlement"]
    history = replay_report["settlement_history"]
    result_history = replay_report.get("result_history", {})

    slip_id = str(slip["slip_id"])
    is_replay = bool(slip.get("replay"))
    # A slip frozen against a simulated pre-kickoff clock can still belong to a
    # page rebuilt after kickoff. In that case the whole artifact is a
    # reconstruction and must not advertise itself as an on-time forecast.
    reconstructed = page_replay and not is_replay
    mode_badge = (
        "Synthetic replay" if (is_replay or reconstructed) else "Pre-kickoff synthetic freeze"
    )
    reconstruction_note = (
        '<p class="muted recon-note" style="margin:0.35rem 0 0;font-size:0.82rem;">'
        "This page was rebuilt after kickoff. The freeze and settlement times below "
        "are simulated scenario timestamps from an offline reconstruction, not "
        "records observed at those times."
        "</p>"
        if reconstructed
        else ""
    )
    status = str(current["status"])
    orig_quote = slip.get("combined_quote_display") or "Not shown"
    settled_quote = current.get("settled_quote_display") or "Not shown"

    if slip.get("joint_probability_status") == "single_marginal" and slip.get("joint_probability") is not None:
        joint_text = _pct(float(slip["joint_probability"]))
        joint_note = "Single-leg model probability from the frozen forecast."
    else:
        bounds = slip.get("joint_probability_bounds")
        bounds_str = (
            f" Frechet bounds: {_pct(bounds[0])} to {_pct(bounds[1])}."
            if bounds
            else ""
        )
        joint_text = "Not estimable"
        joint_note = (
            "Unknown without a dependence model. Even when matches differ, outcomes "
            "are not assumed independent, so marginal probabilities are never multiplied."
            + bounds_str
        )

    legs_by_fid = {leg["fixture_id"]: leg for leg in slip["legs"]}
    leg_cards: List[str] = []
    for sleg in current["legs"]:
        fid = sleg["fixture_id"]
        fleg = legs_by_fid[fid]
        leg_status = str(sleg["status"])
        orig_q = fleg.get("quote_display") or "Missing quote"
        exact_q = fleg.get("quote_exact")
        q_detail = (
            f"{orig_q} (exact {exact_q}, {fleg.get('quote_version') or 'v1'})"
            if exact_q is not None
            else "Missing quote (preserved as null)"
        )
        factor_text = (
            "Factor 1.00 for settlement only (original quote kept)"
            if leg_status == "void"
            else (
                f"Active quote {exact_q}"
                if exact_q is not None
                else "No quote"
            )
        )
        detail_bits: List[str] = []
        if sleg.get("result_version") is not None:
            rev_info = f"Result v{sleg['result_version']}"
            if sleg.get("supersedes_version") is not None:
                rev_info += f" (supersedes v{sleg['supersedes_version']})"
            detail_bits.append(rev_info)
        if sleg.get("actual_outcome"):
            detail_bits.append(f"Actual: {sleg['actual_outcome']}")
        if sleg.get("void_reason"):
            detail_bits.append(f"Void reason: {sleg['void_reason']}")
        if sleg.get("note"):
            detail_bits.append(f"Note: {sleg['note']}")
        detail_html = (
            f'<p class="leg-detail">{html.escape(" | ".join(detail_bits))}</p>'
            if detail_bits
            else ""
        )

        leg_cards.append(
            f'<li class="leg-item" id="{_anchor_id(f"replay_report.legs.{fid}")}" data-replay-leg="{html.escape(fid)}">'
            '<div class="leg-top">'
            '<div>'
            f'<div class="leg-match">{html.escape(fleg["home"])} vs {html.escape(fleg["away"])} '
            f'({html.escape(fleg["pick_label"])})</div>'
            f'<div class="leg-meta mono">{html.escape(fid)} | 1X2 | '
            f'kickoff {_stamp(fleg["kickoff"])} | sched rev {fleg.get("fixture_revision")} | '
            f'pred {html.escape(str(fleg["prediction_id"])[:12])}</div>'
            '</div>'
            f'<span class="{_status_pill_class(leg_status)}" data-replay-leg-status="{html.escape(fid)}">'
            f'{html.escape(leg_status)}</span>'
            '</div>'
            '<div class="leg-metrics">'
            f'<div><span class="metric-label">Frozen model probability</span>'
            f'<span class="metric-val mono">{_pct(float(fleg["model_probability"]))}</span></div>'
            f'<div><span class="metric-label">Frozen original quote (synthetic)</span>'
            f'<span class="metric-val mono">{html.escape(q_detail)}</span></div>'
            f'<div><span class="metric-label">Settlement rule factor</span>'
            f'<span class="metric-val">{html.escape(factor_text)}</span></div>'
            '</div>'
            f'{detail_html}'
            '</li>'
        )

    rev_buttons: List[str] = []
    cur_ver = current.get("settlement_version")
    for rev in history:
        ver = rev["settlement_version"]
        rev_status = str(rev["status"])
        rev_sq = rev.get("settled_quote_display") or "none"
        sup = (
            f" (supersedes rev {rev['supersedes_version']})"
            if rev.get("supersedes_version") is not None
            else ""
        )
        pressed = "true" if ver == cur_ver else "false"
        rev_buttons.append(
            f'<button type="button" class="rev-btn" data-settlement-version="{ver}" '
            f'aria-pressed="{pressed}">'
            f'Rev {ver}: {html.escape(rev_status)} | settled {html.escape(rev_sq)}{html.escape(sup)}'
            '</button>'
        )

    history_controls = (
        '<div class="rev-switcher" role="group" aria-label="Settlement and correction revisions">'
        + "".join(rev_buttons)
        + "</div>"
        if rev_buttons
        else '<p class="muted" style="margin:0.4rem 0 0;font-size:0.84rem;">No settlement revisions recorded yet (pending).</p>'
    )

    result_log_items: List[str] = []
    for fid, revs in result_history.items():
        for rev in revs:
            pieces = [
                f"{fid} v{rev['result_version']}",
                str(rev["status"]),
            ]
            if rev.get("actual_outcome"):
                score = (
                    f" ({rev['home_goals']}-{rev['away_goals']})"
                    if rev.get("home_goals") is not None
                    else ""
                )
                pieces.append(f"outcome {rev['actual_outcome']}{score}")
            if rev.get("supersedes_version") is not None:
                pieces.append(f"supersedes v{rev['supersedes_version']}")
            if rev.get("void_reason"):
                pieces.append(f"void: {rev['void_reason']}")
            if rev.get("note"):
                pieces.append(str(rev["note"]))
            pieces.append(f"observed {str(rev['observed_at']).replace('T', ' ')}")
            result_log_items.append(f'<li class="mono">{html.escape(" | ".join(pieces))}</li>')

    result_log_html = (
        '<ul class="result-log">' + "".join(result_log_items) + "</ul>"
        if result_log_items
        else '<p class="muted" style="font-size:0.82rem;margin:0.35rem 0 0;">No match results recorded yet.</p>'
    )

    return f"""
    <section class="card replay-card" id="frozen-replay-section" aria-labelledby="replay-heading">
      <div class="replay-head">
        <div>
          <h2 id="replay-heading" style="margin:0;">Frozen slip replay and settlement follow</h2>
          <p class="muted" style="margin:0.25rem 0 0;font-size:0.84rem;">
            Persistence occurs offline in SQLite via <span class="mono">run_slip.py</span>.
            This standalone HTML artifact is read-only and does not write to a database.
          </p>{reconstruction_note}
        </div>
        <div class="slip-badges" id="{_anchor_id('replay_report.current_settlement.status')}">
          <span class="pill {'warn' if (is_replay or reconstructed) else ''}">{html.escape(mode_badge)}</span>
          <span class="{_status_pill_class(status)}" id="replay-status-badge">{html.escape(status)}</span>
        </div>
      </div>

      <dl class="meta replay-meta">
        <div id="{_anchor_id('replay_report.slip.slip_id')}"><dt>Slip ID</dt><dd class="mono" id="replay-slip-id">{html.escape(slip_id)}</dd></div>
        <div><dt>Cutoff (UTC)</dt><dd class="mono">{_stamp(slip["cutoff"])}</dd></div>
        <div><dt>Frozen at (UTC)</dt><dd class="mono">{_stamp(slip["frozen_at"])}</dd></div>
        <div><dt>Rule version</dt><dd class="mono">{html.escape(str(slip["rule_version"]))}</dd></div>
      </dl>

      <div class="quote-compare">
        <div class="compare-tile" id="{_anchor_id('replay_report.slip.combined_quote_display')}">
          <span class="metric-label">Frozen original combined quote (immutable)</span>
          <span class="compare-num mono" id="replay-original-quote">{html.escape(orig_quote)}</span>
        </div>
        <div class="compare-tile" id="{_anchor_id('replay_report.current_settlement.settled_quote_display')}">
          <span class="metric-label">Settled quote (<span id="replay-rev-label">Rev {cur_ver}</span>)</span>
          <span class="compare-num mono" id="replay-settled-quote">{html.escape(settled_quote)}</span>
        </div>
        <div class="compare-tile" id="{_anchor_id('replay_report.slip.joint_probability_status')}">
          <span class="metric-label">Combined win probability</span>
          <span class="compare-num" id="replay-joint-prob">{html.escape(joint_text)}</span>
        </div>
      </div>
      <p class="review-note" style="margin-top:0.55rem;">{html.escape(joint_note)}</p>

      <h3 style="margin:1rem 0 0.45rem;font-size:0.94rem;">Settlement and correction history</h3>
      <p class="muted" style="margin:0 0 0.5rem;font-size:0.82rem;">
        Select any recorded settlement revision below to inspect original vs corrected outcomes.
        Frozen picks and the original combined quote never change.
      </p>
      {history_controls}

      <h3 style="margin:1rem 0 0.45rem;font-size:0.94rem;">Frozen legs</h3>
      <ul class="leg-list" id="replay-legs-list">
        {"".join(leg_cards)}
      </ul>

      <h3 style="margin:1rem 0 0.4rem;font-size:0.94rem;">Recorded match result revisions</h3>
      {result_log_html}

      <h3 style="margin:1rem 0 0.35rem;font-size:0.94rem;">Reproduce replay from SQLite</h3>
      <pre class="cmd">python3 run_slip.py show --db /path/to/slips.sqlite --slip-id {html.escape(slip_id)} --json</pre>
    </section>
    """


def _fixture_cards_html(fixtures: List[Mapping[str, Any]]) -> str:
    cards: List[str] = []
    for fixture in fixtures:
        fid = str(fixture["fixture_id"])
        home = str(fixture["home"])
        away = str(fixture["away"])
        probs = fixture["probs"]
        quotes = fixture["quotes"]
        labels = {"H": f"{home} win", "D": "Draw", "A": f"{away} win"}
        short_labels = {"H": home, "D": "Draw", "A": away}

        buttons: List[str] = []
        for code in OUTCOMES:
            quote = quotes.get(code)
            quote_text = (
                quote["decimal_quote"]
                if quote is not None and quote.get("decimal_quote") is not None
                else "No quote"
            )
            buttons.append(
                f'<button type="button" class="pick-btn" '
                f'data-fixture-id="{html.escape(fid)}" '
                f'data-outcome="{code}" '
                f'aria-pressed="false" '
                f'aria-label="{html.escape(labels[code])}, model probability {_pct(probs[code])}, synthetic quote {html.escape(quote_text)}">'
                f'<span class="pick-top"><span class="code">{code}</span> '
                f'<span class="pick-name">{html.escape(short_labels[code])}</span></span>'
                f'<span class="pick-quote mono" id="{_anchor_id(f"fixtures.{fid}.quotes.{code}")}">{html.escape(quote_text)}</span>'
                f'<span class="pick-prob mono" id="{_anchor_id(f"fixtures.{fid}.probs.{code}")}">Model {_pct(probs[code])}</span>'
                "</button>"
            )

        cards.append(
            f'<article class="card fixture-card" id="{_anchor_id(f"fixtures.{fid}")}" data-fixture-card="{html.escape(fid)}">'
            '<div class="fixture-head">'
            f'<div><span class="mono fixture-id">{html.escape(fid)}</span> '
            f'<span class="tag">1X2</span></div>'
            f'<span class="fixture-kickoff">{_time(str(fixture["kickoff"]))}</span>'
            "</div>"
            f'<h3>{html.escape(home)} vs {html.escape(away)}</h3>'
            f'<div class="pick-grid" role="group" aria-label="1X2 selections for {html.escape(home)} vs {html.escape(away)}">'
            f'{"".join(buttons)}'
            "</div>"
            '<p class="fixture-foot muted">'
            f'Prediction <span class="mono" id="{_anchor_id(f"fixtures.{fid}.prediction_id")}">{html.escape(str(fixture["prediction_id"])[:12])}</span> '
            f'&middot; Schedule rev <span class="mono" id="{_anchor_id(f"fixtures.{fid}.schedule_revision")}">{fixture["schedule_revision"]}</span> '
            f'&middot; History <span class="mono" id="{_anchor_id(f"fixtures.{fid}.history_size")}">{fixture["history_size"]} fixtures</span> '
            "&middot; Synthetic sample quotes shown above model probabilities"
            "</p>"
            "</article>"
        )
    return "\n".join(cards)


def render_page(data: Mapping[str, Any]) -> str:
    run = data["run"]
    fixtures = data["fixtures"]
    quote_meta = data.get("quote_meta", {})
    replay_report = data.get("replay_report")
    replay = bool(run.get("replay"))
    status_key = "synthetic-replay" if replay else "pre-kickoff"
    status_label = "Synthetic replay" if replay else "Pre-kickoff"
    note = str(run.get("status_note", ""))

    data_json = json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")
    replay_html = _replay_section_html(replay_report, page_replay=replay)
    inline_css = _load_inline_asset(SLIP_CSS_PATH, "</style>")
    assistant_js = ASSISTANT_JS_PATH.read_text(encoding="utf-8").strip().replace("</", "<\\/")
    inline_js = _load_inline_asset(SLIP_JS_PATH, "</script>")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="{MARKER}">
<meta name="description" content="Synthetic two-fixture football 1X2 parlay slip simulator with frozen model probabilities and replay settlement history.">
<title>Court and Pitch: synthetic 1X2 parlay slip</title>
<style>
{inline_css}
</style>
</head>
<body>
<a class="skip" href="#main">Skip to the slip simulator</a>
<div class="wrap">
  <header class="hero">
    <div class="eyebrow-row">
      <span class="eyebrow">Synthetic data</span>
      <span class="eyebrow">Synthetic sample quotes</span>
      <span class="eyebrow">Educational simulator</span>
    </div>
    <h1>Synthetic 1X2 parlay slip</h1>
    <p class="hero-sub">Select home, draw or away outcomes across distinct pre-match fixtures. Model probabilities come from the frozen forecast; synthetic decimal quotes are shown separately. No staking, payout or bet placement.</p>
  </header>

  <section class="banner" id="{_anchor_id('run.replay')}" data-run-status="{status_key}" aria-labelledby="status-heading">
    <strong id="status-heading"><span class="pill {'warn' if replay else ''}">{status_label}</span></strong>
    <p>{html.escape(note)}</p>
  </section>

  <main id="main">
    {replay_html}

    <div class="layout">
      <section class="fixtures-col" aria-labelledby="fixtures-heading">
        <h2 id="fixtures-heading" style="margin:0.2rem 0 0;font-size:1rem;">Draft synthetic fixtures (1X2)</h2>
        {_fixture_cards_html(fixtures)}
      </section>

      <aside class="card slip-panel" aria-labelledby="slip-heading">
        <div class="slip-head">
          <h2 id="slip-heading">Draft slip</h2>
          <div class="slip-badges">
            <span class="pill" id="slip-type-label">Empty</span>
            <span class="count-badge" id="slip-count" aria-label="Selected leg count">0</span>
          </div>
        </div>
        <p class="status-line" id="slip-status" aria-live="polite">Tap any 1X2 outcome to start a synthetic slip.</p>

        <div class="drift-banner" id="quote-drift-banner" hidden>
          <strong>Draft quote changed since review</strong>
          <div id="quote-drift-details"></div>
          <button type="button" class="btn-ack" id="ack-drift-btn">Acknowledge quote change</button>
        </div>

        <div id="slip-legs-container">
          <div class="slip-empty">No selections yet. Pick one fixture for a single or two fixtures for an accumulator.</div>
        </div>

        <div class="review-box" id="slip-review" hidden>
          <div class="review-row">
            <span class="review-label">Combined synthetic decimal quote</span>
            <span class="review-value mono" id="combined-quote">Unavailable</span>
          </div>
          <p class="review-note" id="quote-note">Product of synthetic sample decimal quotes, not a model probability.</p>
          <div class="review-row">
            <span class="review-label">Combined win probability</span>
            <span class="review-value" id="joint-prob">Not estimable</span>
          </div>
          <p class="review-note" id="joint-prob-note">Unknown without a dependence model. Fixtures are not assumed independent.</p>

          <div class="slip-actions">
            <button type="button" class="btn-clear" id="simulate-drift-btn">Simulate draft quote change</button>
            <button type="button" class="btn-clear" id="clear-slip-btn">Clear slip</button>
          </div>

          <div id="freeze-cmd-wrap">
            <p class="review-note" id="freeze-cmd-note">Static HTML is read-only and does not write to SQLite. Run offline to freeze this reviewed draft:</p>
            <pre class="cmd" id="freeze-cmd-box"></pre>
          </div>
        </div>
      </aside>
    </div>

    <section class="card assistant" style="margin-top:1rem;" aria-labelledby="ask-heading">
      <h2 id="ask-heading">Ask this report <span class="tag">read-only</span></h2>
      <p class="muted assistant-intro">Answers come only from the frozen fixture forecasts, synthetic sample quotes, snapshot provenance and any embedded slip replay above. When evidence is absent, the assistant abstains instead of guessing.</p>
      <form class="ask-form" id="ask-form" autocomplete="off">
        <label class="visually-hidden" for="ask-input">Your question about this slip report</label>
        <input id="ask-input" name="question" type="text" placeholder="e.g. what are the frozen probabilities?" maxlength="200">
        <button type="submit">Ask</button>
      </form>
      <div class="chips" id="ask-chips">
        {_assistant_chips(data)}
      </div>
      <div class="answer" id="ask-answer" role="status" aria-live="polite" hidden>
        <p class="answer-text" id="ask-text"></p>
        <p class="answer-cites" id="ask-cites" hidden></p>
      </div>
    </section>

    <section class="card" style="margin-top:1rem;" aria-labelledby="provenance-heading">
      <h2 id="provenance-heading">Forecast and quote provenance</h2>
      <dl class="meta">
        <div id="{_anchor_id('run.mode')}"><dt>Mode</dt><dd><span class="pill">{html.escape(str(run["mode"]))}</span></dd></div>
        <div id="{_anchor_id('run.as_of')}"><dt>Cutoff (UTC)</dt><dd class="mono">{_stamp(run["as_of"])}</dd></div>
        <div><dt>Run recorded at (UTC)</dt><dd class="mono">{_stamp(run["frozen_at"])}</dd></div>
        <div id="{_anchor_id('run.snapshot_hash')}"><dt>Snapshot hash</dt><dd class="mono">{html.escape(str(run["snapshot_hash"]))}</dd></div>
        <div id="{_anchor_id('quote_meta.source')}"><dt>Quote source</dt><dd class="mono">{html.escape(str(quote_meta.get("source", "synthetic-sample")))} ({html.escape(str(quote_meta.get("quote_version", "v1")))}, synthetic only)</dd></div>
        <div><dt>Quote observed (UTC)</dt><dd class="mono">{_stamp(quote_meta.get("observed_at"))}</dd></div>
        <div><dt>Market rule</dt><dd>{html.escape(str(quote_meta.get("market_rule", "Football 1X2 normal time plus injury time")))}</dd></div>
      </dl>
    </section>

    <footer>
      <p>Generated by <span class="mono">build_slip_demo.py</span> from synthetic sample data. Static artifact with no database, no live odds and no third-party asset. Persistence happens offline in SQLite via <span class="mono">run_slip.py</span>.</p>
    </footer>
  </main>
</div>

<script type="application/json" id="slip-data">
{data_json}
</script>
<script>
{assistant_js}
</script>
<script>
{inline_js}
</script>
</body>
</html>
"""


def _output_dir_is_safe(output_dir: Path) -> None:
    if output_dir.exists() and not output_dir.is_dir():
        raise SlipBuildError(f"refusing to write: {output_dir} exists and is not a directory")
    if output_dir.is_dir():
        unexpected = [entry.name for entry in output_dir.iterdir() if entry.name != "index.html"]
        if unexpected:
            raise SlipBuildError(
                f"refusing to write into {output_dir}: it contains other entries "
                f"({', '.join(sorted(unexpected))})"
            )


def write_page(output_dir: Path, page: str) -> Path:
    _output_dir_is_safe(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / "index.html"
    descriptor, temporary = tempfile.mkstemp(
        dir=str(output_dir), prefix=".index-", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(page)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build a standalone synthetic 1X2 parlay slip demo and optional frozen replay report."
    )
    parser.add_argument("--output-dir", required=True, help="Directory for index.html.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    parser.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    parser.add_argument("--quotes", default=str(DEFAULT_QUOTES), help="Synthetic quotes JSON.")
    parser.add_argument(
        "--as-of", default=DEFAULT_AS_OF, dest="as_of", help="Cutoff, ISO 8601 with offset."
    )
    parser.add_argument("--db", default=None, help="Optional SQLite ledger path for frozen slip replay.")
    parser.add_argument("--slip-id", default=None, dest="slip_id", help="Frozen slip ID to replay (requires --db).")
    parser.add_argument(
        "--settlement-version",
        type=int,
        default=None,
        dest="settlement_version",
        help="Optional settlement revision number to highlight initially (requires --slip-id).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if bool(args.db) != bool(args.slip_id):
        print("error: --db and --slip-id must be provided together", file=sys.stderr)
        return 2
    if args.settlement_version is not None and not args.slip_id:
        print("error: --settlement-version requires --db and --slip-id", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    try:
        data = build_slip_data(
            Path(args.input).resolve(),
            Path(args.schedule).resolve(),
            Path(args.quotes).resolve(),
            args.as_of,
            db_path=Path(args.db).resolve() if args.db else None,
            slip_id=args.slip_id,
            settlement_version=args.settlement_version,
        )
        page = render_page(data)
        target = write_page(output_dir, page)
    except (
        SlipBuildError,
        SlipStoreError,
        ParlayError,
        OSError,
        sqlite3.Error,
        json.JSONDecodeError,
        KeyError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    extra = f", replay slip {args.slip_id[:12]}" if args.slip_id else ""
    print(
        f"wrote {target} ({len(data['fixtures'])} fixtures, snapshot "
        f"{data['run']['snapshot_hash'][:12]}{extra})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
