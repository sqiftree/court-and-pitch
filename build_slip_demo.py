#!/usr/bin/env python3
"""Build a standalone synthetic two-fixture 1X2 parlay slip demo as ``index.html``.

Calls ``run_forecast.py`` with the synthetic sample request and schedule feed,
reads every frozen prediction back from SQLite, verifies CLI vs SQLite
agreement, attaches validated synthetic sample decimal quotes, and renders one
mobile-friendly static HTML page with no external assets and no database file.

Usage::

    python3 build_slip_demo.py --output-dir build/slip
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
    format_decimal_quote,
    load_synthetic_quotes,
)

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
) -> TupleDict:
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


TupleDict = Dict[str, Any]


def build_slip_data(
    input_path: Path,
    schedule_path: Path,
    quotes_path: Path,
    as_of: str,
) -> Dict[str, Any]:
    quotes_by_fixture = load_synthetic_quotes(quotes_path)

    with tempfile.TemporaryDirectory(prefix="courtpitch-slip-") as temporary:
        db_path = Path(temporary) / "frozen.sqlite"
        cli_payload = run_forecast_cli(input_path, schedule_path, as_of, db_path)
        verified = read_and_verify_fixtures(db_path, cli_payload)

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
    replay = bool(run.get("replay"))
    status_key = "synthetic-replay" if replay else "pre-kickoff"
    status_label = "Synthetic replay" if replay else "Pre-kickoff"
    note = str(run.get("status_note", ""))

    data_json = json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="{MARKER}">
<meta name="description" content="Synthetic two-fixture football 1X2 parlay slip simulator with frozen model probabilities.">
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
  .hero-sub {{ margin: 0; color: #d8ece1; font-size: 0.94rem; max-width: 66ch; }}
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
  .slip-badges {{ display: flex; gap: 0.4rem; align-items: center; }}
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
  .leg-meta {{ font-size: 0.76rem; color: var(--muted); margin-top: 0.15rem; }}
  .leg-metrics {{
    display: grid;
    grid-template-columns: 1fr 1fr;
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
  .slip-actions {{ display: flex; justify-content: flex-end; margin-top: 0.5rem; }}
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
    <div class="layout">
      <section class="fixtures-col" aria-labelledby="fixtures-heading">
        <h2 id="fixtures-heading" style="margin:0.2rem 0 0;font-size:1rem;">Synthetic fixtures (1X2)</h2>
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
            <button type="button" class="btn-clear" id="clear-slip-btn">Clear slip</button>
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
        <div><dt>Quote source</dt><dd class="mono">{html.escape(str(quote_meta.get("source", "synthetic-sample")))} (synthetic only)</dd></div>
        <div><dt>Quote observed (UTC)</dt><dd class="mono">{_stamp(quote_meta.get("observed_at"))}</dd></div>
        <div><dt>Market rule</dt><dd>{html.escape(str(quote_meta.get("market_rule", "Football 1X2 normal time plus injury time")))}</dd></div>
      </dl>
    </section>

    <footer>
      <p>Generated by <span class="mono">build_slip_demo.py</span> from synthetic sample data. Static artifact with no database, no live odds and no third-party asset.</p>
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
    const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(String(text).trim());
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
    }});
  }}

  function renderSlip() {{
    updateButtons();
    const count = legs.length;
    countEl.textContent = String(count);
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
      probCol.innerHTML =
        '<span class="metric-label">Forecast probability</span>' +
        '<span class="metric-val mono">' + formatPct(leg.model_probability) + "</span>";

      const quoteCol = document.createElement("div");
      const quoteStr =
        leg.quote && leg.quote.decimal_quote ? leg.quote.decimal_quote + " (synthetic)" : "Missing quote";
      quoteCol.innerHTML =
        '<span class="metric-label">Synthetic decimal quote</span>' +
        '<span class="metric-val mono">' + quoteStr + "</span>";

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
      statusEl.textContent =
        "Replaced selection for " + fixture.home + " vs " + fixture.away + " with " + nextLeg.pick_label + ".";
      renderSlip();
      return;
    }}

    legs.push(nextLeg);
    statusEl.textContent = "Added " + nextLeg.pick_label + " (" + fixture.fixture_id + ") to the slip.";
    renderSlip();
  }}

  function removeLeg(fixtureId) {{
    const idx = legs.findIndex((item) => item.fixture_id === fixtureId);
    if (idx === -1) return;
    const removed = legs.splice(idx, 1)[0];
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
      statusEl.textContent = "Cleared all selections from the slip.";
      renderSlip();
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
        description="Build a standalone synthetic 1X2 parlay slip demo as index.html."
    )
    parser.add_argument("--output-dir", required=True, help="Directory for index.html.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    parser.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    parser.add_argument("--quotes", default=str(DEFAULT_QUOTES), help="Synthetic quotes JSON.")
    parser.add_argument(
        "--as-of", default=DEFAULT_AS_OF, dest="as_of", help="Cutoff, ISO 8601 with offset."
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    output_dir = Path(args.output_dir)
    try:
        data = build_slip_data(
            Path(args.input).resolve(),
            Path(args.schedule).resolve(),
            Path(args.quotes).resolve(),
            args.as_of,
        )
        page = render_page(data)
        target = write_page(output_dir, page)
    except (
        SlipBuildError,
        ParlayError,
        OSError,
        sqlite3.Error,
        json.JSONDecodeError,
        KeyError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(
        f"wrote {target} ({len(data['fixtures'])} fixtures, snapshot "
        f"{data['run']['snapshot_hash'][:12]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
