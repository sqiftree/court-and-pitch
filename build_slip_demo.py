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
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"
MARKER = "courtpitch-synthetic-parlay-slip"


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
    if replay:
        status_note = (
            f"Frozen at {frozen_at}, which is after kickoff, so this is a synthetic "
            "replay and not an on-time forecast."
        )
    else:
        status_note = (
            f"Frozen at {frozen_at}, before kickoff, so this is a pre-kickoff "
            "forecast for synthetic fixtures."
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


def _replay_section_html(replay_report: Optional[Mapping[str, Any]]) -> str:
    if replay_report is None:
        return ""

    slip = replay_report["slip"]
    current = replay_report["current_settlement"]
    history = replay_report["settlement_history"]
    result_history = replay_report.get("result_history", {})

    slip_id = str(slip["slip_id"])
    is_replay = bool(slip.get("replay"))
    mode_badge = "Synthetic replay" if is_replay else "Pre-kickoff synthetic freeze"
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
            f'<li class="leg-item" data-replay-leg="{html.escape(fid)}">'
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
          </p>
        </div>
        <div class="slip-badges">
          <span class="pill {'warn' if is_replay else ''}">{html.escape(mode_badge)}</span>
          <span class="{_status_pill_class(status)}" id="replay-status-badge">{html.escape(status)}</span>
        </div>
      </div>

      <dl class="meta replay-meta">
        <div><dt>Slip ID</dt><dd class="mono" id="replay-slip-id">{html.escape(slip_id)}</dd></div>
        <div><dt>Cutoff (UTC)</dt><dd class="mono">{_stamp(slip["cutoff"])}</dd></div>
        <div><dt>Frozen at (UTC)</dt><dd class="mono">{_stamp(slip["frozen_at"])}</dd></div>
        <div><dt>Rule version</dt><dd class="mono">{html.escape(str(slip["rule_version"]))}</dd></div>
      </dl>

      <div class="quote-compare">
        <div class="compare-tile">
          <span class="metric-label">Frozen original combined quote (immutable)</span>
          <span class="compare-num mono" id="replay-original-quote">{html.escape(orig_quote)}</span>
        </div>
        <div class="compare-tile">
          <span class="metric-label">Settled quote (<span id="replay-rev-label">Rev {cur_ver}</span>)</span>
          <span class="compare-num mono" id="replay-settled-quote">{html.escape(settled_quote)}</span>
        </div>
        <div class="compare-tile">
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
                f'<span class="pick-quote mono">{html.escape(quote_text)}</span>'
                f'<span class="pick-prob mono">Model {_pct(probs[code])}</span>'
                "</button>"
            )

        cards.append(
            f'<article class="card fixture-card" data-fixture-card="{html.escape(fid)}">'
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
            f'Prediction <span class="mono">{html.escape(str(fixture["prediction_id"])[:12])}</span> '
            f'&middot; Schedule rev <span class="mono">{fixture["schedule_revision"]}</span> '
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
    replay_html = _replay_section_html(replay_report)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="{MARKER}">
<meta name="description" content="Synthetic two-fixture football 1X2 parlay slip simulator with frozen model probabilities and replay settlement history.">
<title>Court and Pitch: synthetic 1X2 parlay slip</title>
<style>
  :root {{
    color-scheme: light;
    --ink: #14201b;
    --muted: #55665d;
    --paper: #f5f7f4;
    --card: #ffffff;
    --line: #d9e2db;
    --pitch: #1d6b45;
    --pitch-dark: #14492f;
    --pitch-soft: #e4f0e8;
    --warn-bg: #fff4df;
    --warn-line: #d9a441;
    --danger: #8f2d2d;
    --danger-soft: #fdeeee;
    --void-bg: #edf1f5;
    --void-ink: #3c4f63;
  }}
  * {{ box-sizing: border-box; }}
  html {{ -webkit-text-size-adjust: 100%; }}
  body {{
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  .skip {{
    position: absolute;
    left: -999px;
    top: 0;
    background: var(--ink);
    color: #fff;
    padding: 0.6rem 1rem;
    z-index: 10;
  }}
  .skip:focus {{ left: 0.75rem; top: 0.75rem; }}
  .wrap {{ max-width: 1040px; margin: 0 auto; padding: 1.25rem 1.1rem 3rem; }}
  header.hero {{
    background: linear-gradient(160deg, #143d2c 0%, #1d6b45 62%, #2c7f55 100%);
    color: #fff;
    border-radius: 18px;
    padding: 1.35rem 1.4rem;
  }}
  .eyebrow-row {{ display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }}
  .eyebrow {{
    display: inline-block;
    font-size: 0.73rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    background: rgba(255, 255, 255, 0.16);
    border: 1px solid rgba(255, 255, 255, 0.28);
    border-radius: 999px;
    padding: 0.2rem 0.65rem;
  }}
  h1 {{ font-size: clamp(1.45rem, 4vw, 2.05rem); line-height: 1.18; margin: 0.75rem 0 0.35rem; }}
  .hero-sub {{ margin: 0; color: #d8ece1; font-size: 0.94rem; max-width: 68ch; }}
  .banner {{
    margin-top: 1rem;
    background: var(--warn-bg);
    border: 1px solid var(--warn-line);
    border-left: 6px solid var(--warn-line);
    border-radius: 12px;
    padding: 0.85rem 1rem;
  }}
  .banner strong {{ display: block; margin-bottom: 0.2rem; }}
  .banner p {{ margin: 0; color: #4a3a16; font-size: 0.9rem; }}
  .pill {{
    display: inline-block;
    font-size: 0.72rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    border-radius: 999px;
    padding: 0.12rem 0.55rem;
    background: var(--pitch-soft);
    color: var(--pitch);
    border: 1px solid #bcd8c6;
  }}
  .pill.warn {{ background: var(--warn-bg); color: #7a5410; border-color: #e6c98b; }}
  .pill.status-won {{ background: var(--pitch-soft); color: var(--pitch-dark); border-color: #9ec8ae; }}
  .pill.status-lost {{ background: var(--danger-soft); color: var(--danger); border-color: #e2b8b8; }}
  .pill.status-void {{ background: var(--void-bg); color: var(--void-ink); border-color: #c5d1de; }}
  .replay-card {{ margin-top: 1rem; border-left: 5px solid var(--pitch); }}
  .replay-head {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 0.6rem;
    margin-bottom: 0.75rem;
  }}
  .replay-meta {{ margin-bottom: 0.85rem; }}
  .quote-compare {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 0.65rem;
  }}
  .compare-tile {{
    border: 1px solid var(--line);
    border-radius: 12px;
    padding: 0.7rem 0.85rem;
    background: #fafcfa;
  }}
  .compare-num {{ display: block; font-size: 1.18rem; font-weight: 700; margin-top: 0.15rem; }}
  .rev-switcher {{
    display: flex;
    flex-wrap: wrap;
    gap: 0.45rem;
  }}
  .rev-btn {{
    appearance: none;
    border: 1.5px solid var(--line);
    background: #fff;
    color: var(--ink);
    border-radius: 10px;
    padding: 0.45rem 0.7rem;
    font: inherit;
    font-size: 0.8rem;
    cursor: pointer;
  }}
  .rev-btn:hover {{ border-color: var(--pitch); }}
  .rev-btn[aria-pressed="true"] {{
    background: var(--pitch);
    border-color: var(--pitch-dark);
    color: #fff;
    font-weight: 600;
  }}
  .leg-detail {{
    margin: 0.5rem 0 0;
    font-size: 0.78rem;
    color: var(--muted);
    background: #f5f8f5;
    border-radius: 8px;
    padding: 0.35rem 0.55rem;
  }}
  .result-log {{
    margin: 0.25rem 0 0;
    padding-left: 1.1rem;
    font-size: 0.78rem;
    color: var(--muted);
    display: grid;
    gap: 0.28rem;
  }}
  .layout {{
    display: grid;
    gap: 1rem;
    margin-top: 1rem;
    align-items: start;
  }}
  @media (min-width: 820px) {{
    .layout {{ grid-template-columns: 1.15fr 0.85fr; }}
    .slip-panel {{ position: sticky; top: 1rem; }}
  }}
  .fixtures-col {{ display: grid; gap: 0.9rem; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 1.05rem 1.1rem 1.15rem;
    box-shadow: 0 1px 2px rgba(20, 32, 27, 0.04);
  }}
  .card h2 {{ font-size: 1.02rem; margin: 0 0 0.75rem; }}
  .card h3 {{ font-size: 1.05rem; margin: 0.4rem 0 0.75rem; }}
  .fixture-head {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 0.35rem 0.75rem;
    font-size: 0.8rem;
    color: var(--muted);
  }}
  .fixture-id {{ font-weight: 600; color: var(--ink); }}
  .tag {{
    font-size: 0.68rem;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--muted);
    border: 1px solid var(--line);
    border-radius: 999px;
    padding: 0.08rem 0.48rem;
    margin-left: 0.3rem;
  }}
  .pick-grid {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0.55rem;
  }}
  .pick-btn {{
    appearance: none;
    border: 1.5px solid var(--line);
    background: #fbfcfb;
    color: var(--ink);
    border-radius: 12px;
    padding: 0.65rem 0.5rem;
    min-height: 4.5rem;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 0.18rem;
    cursor: pointer;
    text-align: center;
    font: inherit;
    transition: border-color 120ms ease, background-color 120ms ease, color 120ms ease;
  }}
  .pick-btn:hover {{ border-color: var(--pitch); background: #f2f8f4; }}
  .pick-btn[aria-pressed="true"] {{
    background: var(--pitch);
    border-color: var(--pitch-dark);
    color: #fff;
  }}
  .pick-btn[aria-pressed="true"] .code {{
    background: rgba(255, 255, 255, 0.2);
    color: #fff;
  }}
  .pick-btn[aria-pressed="true"] .pick-prob {{ color: #d9efe3; }}
  .pick-top {{
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-size: 0.84rem;
    font-weight: 600;
  }}
  .pick-quote {{ font-size: 1.08rem; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .pick-prob {{ font-size: 0.74rem; color: var(--muted); font-variant-numeric: tabular-nums; }}
  .code {{
    display: inline-block;
    min-width: 1.25rem;
    text-align: center;
    font-size: 0.7rem;
    background: var(--pitch-soft);
    color: var(--pitch);
    border-radius: 5px;
    padding: 0 0.22rem;
  }}
  .fixture-foot {{ margin: 0.7rem 0 0; font-size: 0.77rem; }}
  .slip-head {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 0.5rem;
    margin-bottom: 0.65rem;
  }}
  .slip-head h2 {{ margin: 0; }}
  .slip-badges {{ display: flex; gap: 0.4rem; align-items: center; flex-wrap: wrap; }}
  .count-badge {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 1.65rem;
    height: 1.65rem;
    padding: 0 0.45rem;
    border-radius: 999px;
    background: var(--pitch);
    color: #fff;
    font-size: 0.8rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
  }}
  .status-line {{
    margin: 0 0 0.7rem;
    min-height: 1.35rem;
    font-size: 0.82rem;
    color: var(--pitch-dark);
  }}
  .drift-banner {{
    background: var(--warn-bg);
    border: 1px solid var(--warn-line);
    border-radius: 10px;
    padding: 0.65rem 0.75rem;
    margin-bottom: 0.7rem;
    font-size: 0.82rem;
    color: #4a3a16;
  }}
  .drift-banner strong {{ display: block; margin-bottom: 0.25rem; }}
  .btn-ack {{
    margin-top: 0.45rem;
    appearance: none;
    border: 1px solid #9b7223;
    background: #fff;
    color: #5d4008;
    border-radius: 8px;
    padding: 0.32rem 0.65rem;
    font: inherit;
    font-size: 0.78rem;
    font-weight: 600;
    cursor: pointer;
  }}
  .btn-ack:hover {{ background: #fef7e6; }}
  .slip-empty {{
    border: 1px dashed var(--line);
    border-radius: 12px;
    padding: 1rem;
    text-align: center;
    color: var(--muted);
    font-size: 0.88rem;
  }}
  .leg-list {{
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 0.6rem;
  }}
  .leg-item {{
    border: 1px solid var(--line);
    border-radius: 12px;
    padding: 0.75rem 0.8rem;
    background: #fcfdfc;
  }}
  .leg-top {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 0.5rem;
  }}
  .leg-match {{ font-weight: 650; font-size: 0.92rem; }}
  .leg-meta {{ font-size: 0.76rem; color: var(--muted); margin-top: 0.15rem; overflow-wrap: anywhere; }}
  .leg-metrics {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
    gap: 0.5rem;
    margin-top: 0.55rem;
    padding-top: 0.5rem;
    border-top: 1px solid #e9efe9;
    font-size: 0.82rem;
  }}
  .metric-label {{ display: block; font-size: 0.72rem; color: var(--muted); }}
  .metric-val {{ font-weight: 650; font-variant-numeric: tabular-nums; }}
  .btn-remove {{
    appearance: none;
    border: 1px solid #e2c0c0;
    background: var(--danger-soft);
    color: var(--danger);
    border-radius: 8px;
    padding: 0.28rem 0.55rem;
    font: inherit;
    font-size: 0.78rem;
    font-weight: 600;
    cursor: pointer;
    flex-shrink: 0;
  }}
  .btn-remove:hover {{ background: #f9d9d9; }}
  .btn-clear {{
    appearance: none;
    border: 1px solid var(--line);
    background: #fff;
    color: var(--muted);
    border-radius: 8px;
    padding: 0.35rem 0.65rem;
    font: inherit;
    font-size: 0.8rem;
    cursor: pointer;
  }}
  .btn-clear:hover {{ border-color: var(--ink); color: var(--ink); }}
  .btn-clear:disabled {{ opacity: 0.5; cursor: not-allowed; }}
  .review-box {{
    margin-top: 0.85rem;
    border-top: 1px solid var(--line);
    padding-top: 0.8rem;
    display: grid;
    gap: 0.65rem;
  }}
  .review-row {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 0.6rem;
  }}
  .review-label {{ font-size: 0.84rem; color: var(--muted); }}
  .review-value {{ font-size: 1.05rem; font-weight: 700; font-variant-numeric: tabular-nums; text-align: right; }}
  .review-note {{ margin: 0; font-size: 0.78rem; color: var(--muted); }}
  .slip-actions {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0.45rem; margin-top: 0.4rem; }}
  .cmd {{
    margin: 0.3rem 0 0;
    background: #101a15;
    color: #e7f1ea;
    border-radius: 10px;
    padding: 0.65rem 0.75rem;
    font-size: 0.76rem;
    overflow-x: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }}
  dl.meta {{ margin: 0; }}
  dl.meta div {{
    display: grid;
    grid-template-columns: 9.5rem 1fr;
    gap: 0.5rem;
    padding: 0.4rem 0;
    border-bottom: 1px solid #eef3ef;
  }}
  dl.meta div:last-child {{ border-bottom: 0; }}
  dt {{ color: var(--muted); font-size: 0.82rem; }}
  dd {{ margin: 0; min-width: 0; font-size: 0.82rem; overflow-wrap: anywhere; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace; }}
  .muted {{ color: var(--muted); }}
  footer {{ margin-top: 1.3rem; color: var(--muted); font-size: 0.8rem; }}
  :focus-visible {{ outline: 3px solid #2f8f61; outline-offset: 2px; }}
  @media (max-width: 720px) {{
    .wrap {{ padding: 0.75rem 0.75rem 2rem; }}
    header.hero {{ border-radius: 14px; padding: 1.05rem 0.95rem; }}
    .card {{ padding: 0.95rem 0.85rem 1rem; border-radius: 13px; }}
    .pick-grid {{ gap: 0.4rem; }}
    .pick-btn {{ padding: 0.55rem 0.3rem; min-height: 4.35rem; }}
    .pick-top {{ font-size: 0.78rem; }}
    .pick-quote {{ font-size: 1rem; }}
    .pick-prob {{ font-size: 0.7rem; }}
    dl.meta div {{ grid-template-columns: 1fr; gap: 0.1rem; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    * {{ animation: none !important; transition: none !important; scroll-behavior: auto !important; }}
  }}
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

  <section class="banner" data-run-status="{status_key}" aria-labelledby="status-heading">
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

    <section class="card" style="margin-top:1rem;" aria-labelledby="provenance-heading">
      <h2 id="provenance-heading">Forecast and quote provenance</h2>
      <dl class="meta">
        <div><dt>Mode</dt><dd><span class="pill">{html.escape(str(run["mode"]))}</span></dd></div>
        <div><dt>Cutoff (UTC)</dt><dd class="mono">{_stamp(run["as_of"])}</dd></div>
        <div><dt>Frozen at (UTC)</dt><dd class="mono">{_stamp(run["frozen_at"])}</dd></div>
        <div><dt>Snapshot hash</dt><dd class="mono">{html.escape(str(run["snapshot_hash"]))}</dd></div>
        <div><dt>Quote source</dt><dd class="mono">{html.escape(str(quote_meta.get("source", "synthetic-sample")))} ({html.escape(str(quote_meta.get("quote_version", "v1")))}, synthetic only)</dd></div>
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
(function () {{
  "use strict";

  function parseExactDecimal(text) {{
    if (text === null || text === undefined) return null;
    const match = /^([+-]?)(\\d*)(?:\\.(\\d*))?$/.exec(String(text).trim());
    if (!match) return null;
    const whole = match[2] || "";
    const frac = match[3] || "";
    if (whole === "" && frac === "") return null;
    const sign = match[1] === "-" ? -1n : 1n;
    return {{ units: sign * BigInt((whole || "0") + frac), scale: BigInt(frac.length) }};
  }}

  function computeCombinedQuote(selectedLegs) {{
    if (selectedLegs.length === 0) return {{ value: null, missing: [] }};
    const missing = [];
    let units = 1n;
    let scale = 0n;
    for (const leg of selectedLegs) {{
      const quote = leg.quote || null;
      const exact =
        quote && quote.decimal_quote_exact !== undefined && quote.decimal_quote_exact !== null
          ? quote.decimal_quote_exact
          : (quote ? quote.decimal_quote : null);
      const parsed = parseExactDecimal(exact);
      if (parsed === null) {{
        missing.push(leg.fixture_id);
      }} else {{
        units *= parsed.units;
        scale += parsed.scale;
      }}
    }}
    if (missing.length > 0) return {{ value: null, missing }};
    // Multiply the exact stored quotes, then round half up once to 2 decimals.
    const divisor = 10n ** scale;
    const cents = (units * 200n + divisor) / (2n * divisor);
    const whole = cents / 100n;
    const rem = cents % 100n;
    return {{ value: whole.toString() + "." + rem.toString().padStart(2, "0"), missing: [] }};
  }}

  // Node harnesses require this script directly to test the shipped arithmetic.
  if (typeof module === "object" && module && module.exports) {{
    module.exports = {{ computeCombinedQuote: computeCombinedQuote }};
    return;
  }}

  const dataEl = document.getElementById("slip-data");
  if (!dataEl) return;
  const payload = JSON.parse(dataEl.textContent);
  const fixturesById = new Map(payload.fixtures.map((item) => [item.fixture_id, item]));
  const legs = [];
  let pendingDrift = [];
  let driftedActive = false;

  const statusEl = document.getElementById("slip-status");
  const countEl = document.getElementById("slip-count");
  const typeEl = document.getElementById("slip-type-label");
  const containerEl = document.getElementById("slip-legs-container");
  const reviewEl = document.getElementById("slip-review");
  const combinedQuoteEl = document.getElementById("combined-quote");
  const quoteNoteEl = document.getElementById("quote-note");
  const jointProbEl = document.getElementById("joint-prob");
  const jointProbNoteEl = document.getElementById("joint-prob-note");
  const clearBtn = document.getElementById("clear-slip-btn");
  const driftBtn = document.getElementById("simulate-drift-btn");
  const driftBanner = document.getElementById("quote-drift-banner");
  const driftDetails = document.getElementById("quote-drift-details");
  const ackDriftBtn = document.getElementById("ack-drift-btn");
  const freezeCmdNote = document.getElementById("freeze-cmd-note");
  const freezeCmdBox = document.getElementById("freeze-cmd-box");

  function pickLabel(fixture, outcome) {{
    if (outcome === "H") return fixture.home + " win";
    if (outcome === "D") return "Draw";
    return fixture.away + " win";
  }}

  function formatPct(value) {{
    return (value * 100).toFixed(2) + "%";
  }}

  function updateButtons() {{
    const selectedMap = new Map(legs.map((leg) => [leg.fixture_id, leg.outcome]));
    document.querySelectorAll(".pick-btn").forEach((btn) => {{
      const fid = btn.getAttribute("data-fixture-id");
      const out = btn.getAttribute("data-outcome");
      const pressed = selectedMap.get(fid) === out;
      btn.setAttribute("aria-pressed", pressed ? "true" : "false");
      const fixture = fixturesById.get(fid);
      if (fixture && fixture.quotes && fixture.quotes[out]) {{
        const qEl = btn.querySelector(".pick-quote");
        if (qEl) {{
          qEl.textContent = fixture.quotes[out].decimal_quote || "No quote";
        }}
      }}
    }});
  }}

  function renderSlip() {{
    updateButtons();
    const count = legs.length;
    countEl.textContent = String(count);

    if (pendingDrift.length > 0 && count > 0) {{
      driftBanner.hidden = false;
      driftDetails.textContent = pendingDrift
        .map((c) => c.fixture_id + " (" + c.outcome + "): " + c.oldQuote + " -> " + c.newQuote)
        .join("; ");
    }} else {{
      driftBanner.hidden = true;
      driftDetails.textContent = "";
    }}

    if (count === 0) {{
      typeEl.textContent = "Empty";
      containerEl.innerHTML =
        '<div class="slip-empty">No selections yet. Pick one fixture for a single or two fixtures for an accumulator.</div>';
      reviewEl.hidden = true;
      return;
    }}

    typeEl.textContent = count === 1 ? "Single" : "Accumulator";
    const list = document.createElement("ul");
    list.className = "leg-list";

    for (const leg of legs) {{
      const li = document.createElement("li");
      li.className = "leg-item";
      li.setAttribute("data-slip-fixture", leg.fixture_id);

      const top = document.createElement("div");
      top.className = "leg-top";

      const info = document.createElement("div");
      const matchEl = document.createElement("div");
      matchEl.className = "leg-match";
      matchEl.textContent = leg.home + " vs " + leg.away + " (" + leg.pick_label + ")";
      const metaEl = document.createElement("div");
      metaEl.className = "leg-meta mono";
      metaEl.textContent = leg.fixture_id + " | 1X2 | " + leg.kickoff.replace("T", " ");
      info.appendChild(matchEl);
      info.appendChild(metaEl);

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn-remove";
      removeBtn.textContent = "Remove";
      removeBtn.setAttribute("data-remove-fixture", leg.fixture_id);
      removeBtn.setAttribute("aria-label", "Remove " + leg.home + " vs " + leg.away);
      removeBtn.addEventListener("click", function () {{
        removeLeg(leg.fixture_id);
      }});

      top.appendChild(info);
      top.appendChild(removeBtn);

      const metrics = document.createElement("div");
      metrics.className = "leg-metrics";

      const probCol = document.createElement("div");
      const probLabel = document.createElement("span");
      probLabel.className = "metric-label";
      probLabel.textContent = "Forecast probability";
      const probVal = document.createElement("span");
      probVal.className = "metric-val mono";
      probVal.textContent = formatPct(leg.model_probability);
      probCol.appendChild(probLabel);
      probCol.appendChild(probVal);

      const quoteCol = document.createElement("div");
      const quoteLabel = document.createElement("span");
      quoteLabel.className = "metric-label";
      quoteLabel.textContent = "Synthetic decimal quote";
      const quoteVal = document.createElement("span");
      quoteVal.className = "metric-val mono";
      quoteVal.textContent =
        leg.quote && leg.quote.decimal_quote ? leg.quote.decimal_quote + " (synthetic)" : "Missing quote";
      quoteCol.appendChild(quoteLabel);
      quoteCol.appendChild(quoteVal);

      metrics.appendChild(probCol);
      metrics.appendChild(quoteCol);

      li.appendChild(top);
      li.appendChild(metrics);
      list.appendChild(li);
    }}

    containerEl.innerHTML = "";
    containerEl.appendChild(list);

    const quoteSummary = computeCombinedQuote(legs);
    if (quoteSummary.value !== null) {{
      combinedQuoteEl.textContent = quoteSummary.value;
      quoteNoteEl.textContent =
        "Product of synthetic sample decimal quotes, not a model probability.";
    }} else {{
      combinedQuoteEl.textContent = "Not shown";
      quoteNoteEl.textContent =
        "Combined quote omitted because a quote is missing for: " +
        quoteSummary.missing.join(", ") +
        ".";
    }}

    if (count === 1) {{
      jointProbEl.textContent = formatPct(legs[0].model_probability);
      jointProbNoteEl.textContent =
        "Single-leg model probability from the frozen forecast.";
    }} else {{
      const probs = legs.map((leg) => leg.model_probability);
      const sumP = probs.reduce((acc, p) => acc + p, 0);
      const lower = Math.max(0, sumP - (count - 1));
      const upper = Math.min(...probs);
      jointProbEl.textContent = "Not estimable";
      jointProbNoteEl.textContent =
        "Unknown without a dependence model (Frechet bounds: " +
        formatPct(lower) +
        " to " +
        formatPct(upper) +
        "). Fixtures are not assumed independent.";
    }}

    if (pendingDrift.length > 0) {{
      freezeCmdNote.textContent =
        "Review invalidated by draft quote change. Acknowledge the change above before freezing offline.";
      freezeCmdBox.textContent = "Freeze blocked until quote change is acknowledged.";
    }} else {{
      const pickFlags = legs.map((l) => "--pick " + l.fixture_id + "=" + l.outcome).join(" ");
      freezeCmdNote.textContent =
        "Static HTML is read-only and does not write to SQLite. Run offline to freeze this reviewed draft:";
      freezeCmdBox.textContent =
        "python3 run_slip.py freeze --db /tmp/slips.sqlite " + pickFlags + " --json";
    }}

    reviewEl.hidden = false;
  }}

  function selectOutcome(fixtureId, outcome) {{
    const fixture = fixturesById.get(fixtureId);
    if (!fixture) return;
    const nextLeg = {{
      fixture_id: fixture.fixture_id,
      home: fixture.home,
      away: fixture.away,
      kickoff: fixture.kickoff,
      market: "1X2",
      outcome: outcome,
      pick_label: pickLabel(fixture, outcome),
      prediction_id: fixture.prediction_id,
      model_probability: fixture.probs[outcome],
      quote: fixture.quotes ? fixture.quotes[outcome] : null,
    }};

    const existingIndex = legs.findIndex((item) => item.fixture_id === fixtureId);
    if (existingIndex !== -1) {{
      if (legs[existingIndex].outcome === outcome) {{
        statusEl.textContent =
          nextLeg.pick_label + " is already on the slip (no duplicate added).";
        renderSlip();
        return;
      }}
      legs[existingIndex] = nextLeg;
      pendingDrift = [];
      statusEl.textContent =
        "Replaced selection for " + fixture.home + " vs " + fixture.away + " with " + nextLeg.pick_label + ".";
      renderSlip();
      return;
    }}

    legs.push(nextLeg);
    pendingDrift = [];
    statusEl.textContent = "Added " + nextLeg.pick_label + " (" + fixture.fixture_id + ") to the slip.";
    renderSlip();
  }}

  function removeLeg(fixtureId) {{
    const idx = legs.findIndex((item) => item.fixture_id === fixtureId);
    if (idx === -1) return;
    const removed = legs.splice(idx, 1)[0];
    pendingDrift = pendingDrift.filter((c) => c.fixture_id !== fixtureId);
    statusEl.textContent = "Removed " + removed.home + " vs " + removed.away + " from the slip.";
    renderSlip();
  }}

  document.querySelectorAll(".pick-btn").forEach((btn) => {{
    btn.addEventListener("click", function () {{
      selectOutcome(
        btn.getAttribute("data-fixture-id"),
        btn.getAttribute("data-outcome")
      );
    }});
  }});

  if (clearBtn) {{
    clearBtn.addEventListener("click", function () {{
      legs.length = 0;
      pendingDrift = [];
      statusEl.textContent = "Cleared all selections from the slip.";
      renderSlip();
    }});
  }}

  if (driftBtn) {{
    driftBtn.addEventListener("click", function () {{
      if (legs.length === 0) return;
      const targetLeg = legs[0];
      const fixture = fixturesById.get(targetLeg.fixture_id);
      if (!fixture || !fixture.quotes || !fixture.quotes[targetLeg.outcome]) return;
      const q = fixture.quotes[targetLeg.outcome];
      const oldVal = q.decimal_quote_exact || q.decimal_quote || "missing";
      const nextVal = driftedActive ? (q._orig || "2.00") : "2.40";
      if (!q._orig) q._orig = oldVal;
      driftedActive = !driftedActive;
      q.decimal_quote_exact = nextVal;
      q.decimal_quote = nextVal;
      q.quote_version = driftedActive ? "v2-draft" : "v1";
      targetLeg.quote = q;
      pendingDrift = [
        {{
          fixture_id: targetLeg.fixture_id,
          outcome: targetLeg.outcome,
          oldQuote: oldVal,
          newQuote: nextVal,
        }},
      ];
      statusEl.textContent =
        "Draft quote changed (" + oldVal + " -> " + nextVal + "). Acknowledge before freezing; any frozen slip remains unchanged.";
      renderSlip();
    }});
  }}

  if (ackDriftBtn) {{
    ackDriftBtn.addEventListener("click", function () {{
      pendingDrift = [];
      statusEl.textContent = "Draft quote change acknowledged. Slip is reviewed and ready to freeze offline.";
      renderSlip();
    }});
  }}

  // Interactive revision switcher for the read-only frozen replay section.
  if (payload.replay_report && Array.isArray(payload.replay_report.settlement_history)) {{
    const historyByVer = new Map(
      payload.replay_report.settlement_history.map((rev) => [String(rev.settlement_version), rev])
    );
    const frozenLegsById = new Map(
      payload.replay_report.slip.legs.map((leg) => [leg.fixture_id, leg])
    );
    const statusBadge = document.getElementById("replay-status-badge");
    const settledQuoteEl = document.getElementById("replay-settled-quote");
    const revLabelEl = document.getElementById("replay-rev-label");
    const legsListEl = document.getElementById("replay-legs-list");

    function badgeClass(status) {{
      if (status === "won") return "pill status-won";
      if (status === "lost") return "pill status-lost";
      if (status === "void") return "pill status-void";
      return "pill warn";
    }}

    function showRevision(verStr) {{
      const rev = historyByVer.get(verStr);
      if (!rev) return;
      document.querySelectorAll(".rev-btn").forEach((b) => {{
        b.setAttribute("aria-pressed", b.getAttribute("data-settlement-version") === verStr ? "true" : "false");
      }});
      if (statusBadge) {{
        statusBadge.textContent = rev.status;
        statusBadge.className = badgeClass(rev.status);
      }}
      if (settledQuoteEl) {{
        settledQuoteEl.textContent = rev.settled_quote_display || "Not shown";
      }}
      if (revLabelEl) {{
        revLabelEl.textContent = "Rev " + verStr;
      }}
      if (legsListEl) {{
        legsListEl.innerHTML = "";
        for (const sleg of rev.legs) {{
          const fleg = frozenLegsById.get(sleg.fixture_id);
          const li = document.createElement("li");
          li.className = "leg-item";
          li.setAttribute("data-replay-leg", sleg.fixture_id);

          const top = document.createElement("div");
          top.className = "leg-top";

          const info = document.createElement("div");
          const matchEl = document.createElement("div");
          matchEl.className = "leg-match";
          matchEl.textContent = fleg.home + " vs " + fleg.away + " (" + fleg.pick_label + ")";
          const metaEl = document.createElement("div");
          metaEl.className = "leg-meta mono";
          metaEl.textContent =
            fleg.fixture_id +
            " | 1X2 | kickoff " +
            fleg.kickoff.replace("T", " ") +
            " | sched rev " +
            fleg.fixture_revision +
            " | pred " +
            String(fleg.prediction_id).slice(0, 12);
          info.appendChild(matchEl);
          info.appendChild(metaEl);

          const pill = document.createElement("span");
          pill.className = badgeClass(sleg.status);
          pill.setAttribute("data-replay-leg-status", sleg.fixture_id);
          pill.textContent = sleg.status;

          top.appendChild(info);
          top.appendChild(pill);

          const metrics = document.createElement("div");
          metrics.className = "leg-metrics";

          const m1 = document.createElement("div");
          m1.innerHTML = '<span class="metric-label">Frozen model probability</span>';
          const v1 = document.createElement("span");
          v1.className = "metric-val mono";
          v1.textContent = formatPct(fleg.model_probability);
          m1.appendChild(v1);

          const m2 = document.createElement("div");
          m2.innerHTML = '<span class="metric-label">Frozen original quote (synthetic)</span>';
          const v2 = document.createElement("span");
          v2.className = "metric-val mono";
          v2.textContent =
            fleg.quote_exact !== null
              ? fleg.quote_display + " (exact " + fleg.quote_exact + ", " + (fleg.quote_version || "v1") + ")"
              : "Missing quote (preserved as null)";
          m2.appendChild(v2);

          const m3 = document.createElement("div");
          m3.innerHTML = '<span class="metric-label">Settlement rule factor</span>';
          const v3 = document.createElement("span");
          v3.className = "metric-val";
          v3.textContent =
            sleg.status === "void"
              ? "Factor 1.00 for settlement only (original quote kept)"
              : (fleg.quote_exact !== null ? "Active quote " + fleg.quote_exact : "No quote");
          m3.appendChild(v3);

          metrics.appendChild(m1);
          metrics.appendChild(m2);
          metrics.appendChild(m3);

          li.appendChild(top);
          li.appendChild(metrics);

          const details = [];
          if (sleg.result_version !== null && sleg.result_version !== undefined) {{
            let rText = "Result v" + sleg.result_version;
            if (sleg.supersedes_version !== null && sleg.supersedes_version !== undefined) {{
              rText += " (supersedes v" + sleg.supersedes_version + ")";
            }}
            details.push(rText);
          }}
          if (sleg.actual_outcome) details.push("Actual: " + sleg.actual_outcome);
          if (sleg.void_reason) details.push("Void reason: " + sleg.void_reason);
          if (sleg.note) details.push("Note: " + sleg.note);
          if (details.length > 0) {{
            const p = document.createElement("p");
            p.className = "leg-detail";
            p.textContent = details.join(" | ");
            li.appendChild(p);
          }}

          legsListEl.appendChild(li);
        }}
      }}
    }}

    document.querySelectorAll(".rev-btn").forEach((btn) => {{
      btn.addEventListener("click", function () {{
        showRevision(btn.getAttribute("data-settlement-version"));
      }});
    }});
  }}

  renderSlip();
}})();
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
