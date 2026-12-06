#!/usr/bin/env python3
"""Build one self-contained synthetic match report as ``index.html``.

The report is not a second model. It calls ``run_forecast.py`` with the
sample request and the schedule feed, reads the frozen prediction back from
SQLite, and fails closed if the CLI output and the stored row disagree.

Usage::

    python3 build_demo.py --output-dir build/report

The output directory may contain only ``index.html``. Any other entry makes
the build refuse rather than delete someone else's files.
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
DEFAULT_INPUT = ROOT / "data" / "synthetic_upcoming.json"
DEFAULT_SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"
DEFAULT_FIXTURE = "SYN-UP-U1"
MARKER = "courtpitch-synthetic-match-report"
OUTCOME_LABELS = {"H": "Home win", "D": "Draw", "A": "Away win"}


class BuildError(RuntimeError):
    """The report cannot be built without guessing."""


def instant(value: str) -> datetime:
    """Parse an ISO 8601 timestamp with an offset, for real comparisons."""

    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BuildError(f"timestamp has no UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def display_path(path: Path) -> str:
    """Repository-relative path when possible, so the artifact stays portable."""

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


def run_forecast_cli(input_path: Path, schedule_path: Path, as_of: str, db_path: Path) -> Dict[str, Any]:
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
        raise BuildError(f"run_forecast.py failed with exit {result.returncode}: {message}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise BuildError(f"run_forecast.py did not print JSON: {error}") from error
    if not isinstance(payload, Mapping):
        raise BuildError("run_forecast.py printed JSON that is not an object")
    return dict(payload)


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def read_frozen_row(db_path: Path, fixture_id: str) -> Dict[str, Any]:
    """Read the frozen prediction and its run row, refusing ambiguity."""

    with _connect(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM predictions WHERE fixture_id = ? ORDER BY frozen_at DESC",
            (fixture_id,),
        ).fetchall()
        if not rows:
            raise BuildError(f"{fixture_id}: no frozen prediction found in the database")
        if len(rows) > 1:
            raise BuildError(
                f"{fixture_id}: {len(rows)} frozen predictions found; the report needs exactly one"
            )
        prediction = dict(rows[0])
        run = connection.execute(
            "SELECT * FROM forecast_runs WHERE snapshot_hash = ?",
            (prediction["snapshot_hash"],),
        ).fetchone()
        if run is None:
            raise BuildError(f"{fixture_id}: prediction has no forecast run row")
        schedule_rows = [
            dict(row)
            for row in connection.execute(
                "SELECT fixture_id, revision, first_seen_at, status, kickoff "
                "FROM synthetic_schedule WHERE fixture_id = ? ORDER BY revision",
                (fixture_id,),
            ).fetchall()
        ]

    prediction["probs"] = json.loads(prediction["probs"])
    return {"prediction": prediction, "run": dict(run), "schedule_rows": schedule_rows}


def verify_provenance(
    cli_payload: Mapping[str, Any], stored: Mapping[str, Any], fixture_id: str
) -> Mapping[str, Any]:
    """Compare the CLI output with the frozen rows. Any drift is fatal."""

    item = next(
        (row for row in cli_payload.get("upcoming", []) if row.get("fixture_id") == fixture_id),
        None,
    )
    if item is None:
        raise BuildError(f"{fixture_id}: not present in the forecast CLI output")

    prediction = stored["prediction"]
    run = stored["run"]
    checks = {
        "prediction_id": (item.get("prediction_id"), prediction["prediction_id"]),
        "probs": (item.get("probs"), prediction["probs"]),
        "kickoff": (item.get("kickoff"), prediction["kickoff"]),
        "home": (item.get("home"), prediction["home"]),
        "away": (item.get("away"), prediction["away"]),
        "history_size": (item.get("history_size"), prediction["history_size"]),
        "snapshot_hash": (cli_payload.get("snapshot_hash"), prediction["snapshot_hash"]),
    }
    for field, (from_cli, from_db) in checks.items():
        if from_cli != from_db:
            raise BuildError(
                f"{fixture_id}: CLI and SQLite disagree on {field} "
                f"({from_cli!r} != {from_db!r})"
            )
    if cli_payload.get("as_of") != run["as_of"]:
        raise BuildError(
            f"{fixture_id}: run cutoff {run['as_of']!r} does not match the CLI cutoff "
            f"{cli_payload.get('as_of')!r}"
        )
    if cli_payload.get("mode") != run["mode"]:
        raise BuildError(f"{fixture_id}: run mode does not match the CLI mode")
    return item


def history_summary(
    request_payload: Mapping[str, Any], used_rows: List[Mapping[str, Any]]
) -> Dict[str, Any]:
    used = []
    for row in used_rows:
        used.append(
            {
                "fixture_id": row["fixture_id"],
                "kickoff": row["kickoff"],
                "home": row["home"],
                "away": row["away"],
                "score": f"{row['home_goals']}-{row['away_goals']}",
                "observed_at": row["observed_at"],
            }
        )

    used_ids = {row["fixture_id"] for row in used_rows}
    excluded = []
    for row in request_payload.get("history", []):
        if row.get("fixture_id") in used_ids:
            continue
        observed_at = row.get("observed_at")
        if observed_at is None:
            reason = "no observation time, so the result cannot be trusted at the cutoff"
        elif instant(observed_at) > instant(str(request_payload.get("as_of", ""))):
            reason = f"observed after the cutoff ({observed_at})"
        else:
            reason = "not used by the frozen forecast"
        excluded.append(
            {
                "fixture_id": row.get("fixture_id"),
                "kickoff": row.get("kickoff"),
                "observed_at": observed_at,
                "reason": reason,
            }
        )
    return {"used": used, "excluded": excluded}


def schedule_summary(
    stored: Mapping[str, Any], as_of: str
) -> Dict[str, Any]:
    prediction = stored["prediction"]
    rows = stored["schedule_rows"]
    if not rows:
        raise BuildError(f"{prediction['fixture_id']}: no schedule revisions were imported")

    linked_revision = prediction.get("fixture_revision")
    if linked_revision is None:
        raise BuildError(
            f"{prediction['fixture_id']}: prediction is not linked to a schedule revision"
        )
    linked = next((row for row in rows if row["revision"] == linked_revision), None)
    if linked is None:
        raise BuildError(
            f"{prediction['fixture_id']}: linked revision {linked_revision} is missing"
        )
    if linked["status"] != "scheduled" or not linked["kickoff"]:
        raise BuildError(
            f"{prediction['fixture_id']}: linked revision is not a scheduled kickoff"
        )
    if instant(linked["kickoff"]) != instant(prediction["kickoff"]):
        raise BuildError(
            f"{prediction['fixture_id']}: linked revision kickoff differs from the prediction"
        )

    later = []
    for row in rows:
        if row["revision"] <= linked_revision:
            continue
        if instant(row["first_seen_at"]) <= instant(as_of):
            raise BuildError(
                f"{prediction['fixture_id']}: revision {row['revision']} was seen before "
                "the cutoff but is not linked"
            )
        later.append(
            {
                "revision": row["revision"],
                "status": row["status"],
                "kickoff": row["kickoff"],
                "first_seen_at": row["first_seen_at"],
                "reason": "not linked: first seen after the cutoff",
            }
        )

    return {
        "revision": linked["revision"],
        "status": linked["status"],
        "kickoff": linked["kickoff"],
        "first_seen_at": linked["first_seen_at"],
        "later_revisions": later,
    }


def build_report(
    input_path: Path,
    schedule_path: Path,
    as_of: str,
    fixture_id: str,
    audit_db: Optional[Path] = None,
) -> Dict[str, Any]:
    request_payload = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(request_payload, Mapping):
        raise BuildError("the request file must contain a JSON object")

    if audit_db is not None:
        audit_db.parent.mkdir(parents=True, exist_ok=True)
        cli_payload = run_forecast_cli(input_path, schedule_path, as_of, audit_db)
        stored = read_frozen_row(audit_db, fixture_id)
    else:
        with tempfile.TemporaryDirectory(prefix="courtpitch-report-") as temporary:
            db_path = Path(temporary) / "frozen.sqlite"
            cli_payload = run_forecast_cli(input_path, schedule_path, as_of, db_path)
            stored = read_frozen_row(db_path, fixture_id)
    item = verify_provenance(cli_payload, stored, fixture_id)

    run = stored["run"]
    prediction = stored["prediction"]
    schedule = schedule_summary(stored, run["as_of"])

    upcoming = []
    for row in cli_payload.get("upcoming", []):
        if row.get("fixture_id") != fixture_id:
            continue
        upcoming.append(
            {
                "fixture_id": row["fixture_id"],
                "kickoff": row["kickoff"],
                "home": row["home"],
                "away": row["away"],
            }
        )

    frozen_at = run["frozen_at"]
    replay = bool(run["replay"])
    if replay:
        status_note = (
            f"Forecast run recorded at {frozen_at}, after kickoff, so this page "
            "is a synthetic replay and not an on-time forecast."
        )
    else:
        status_note = (
            f"Forecast run recorded at {frozen_at}, before kickoff, so this is a "
            "pre-kickoff forecast for a synthetic fixture."
        )

    return {
        "marker": MARKER,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fixture": {
            "fixture_id": prediction["fixture_id"],
            "kickoff": prediction["kickoff"],
            "home": prediction["home"],
            "away": prediction["away"],
        },
        "prediction": {
            "prediction_id": prediction["prediction_id"],
            "probs": prediction["probs"],
            "history_size": prediction["history_size"],
        },
        "run": {
            "snapshot_hash": run["snapshot_hash"],
            "mode": run["mode"],
            "as_of": run["as_of"],
            "frozen_at": frozen_at,
            "replay": replay,
            "status_note": status_note,
        },
        "schedule": schedule,
        "history": history_summary(request_payload, cli_payload.get("history", [])),
        "upcoming": upcoming,
        "inputs": {
            "request": {
                "path": display_path(input_path),
                "sha256": sha256_file(input_path),
            },
            "schedule": {
                "path": display_path(schedule_path),
                "sha256": sha256_file(schedule_path),
            },
        },
    }


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _num(value: float) -> str:
    return f"{value:g}"


def _time(value: Optional[str]) -> str:
    if not value:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return html.escape(value)
    text = parsed.strftime("%a %d %b %Y, %H:%M")
    offset = parsed.strftime("%z")
    label = f"UTC{offset[:3]}:{offset[3:]}" if offset else "UTC"
    return html.escape(f"{text} ({label})")


def _iso(value: Optional[str]) -> str:
    return html.escape(value or "unknown")


def _stamp(value: Optional[str]) -> str:
    """ISO timestamp with a space before the clock, so lines break at the day."""

    return html.escape((value or "unknown").replace("T", " ", 1))


def _assistant_chips(data: Optional[Mapping[str, Any]] = None) -> str:
    """Prompt chips for the read-only assistant, drawn from the Python module."""

    from courtpitch.assistant import suggested_questions

    return "\n        ".join(
        f'<button type="button" class="chip" data-question="{html.escape(question)}">{html.escape(question)}</button>'
        for question in suggested_questions(data)
    )


def _anchor_id(field: str) -> str:
    from courtpitch.assistant import citation_anchor

    return html.escape(citation_anchor(field))


def _assistant_script() -> str:
    """Inline the page-side assistant so the artifact stays offline-only."""

    js_path = Path(__file__).with_name("courtpitch") / "assistant_page.js"
    return js_path.read_text(encoding="utf-8").replace("</", "<\\/")


def _outcome_rows(probs: Mapping[str, float], home: str, away: str) -> str:
    names = {"H": f"{home} win", "D": "Draw", "A": f"{away} win"}
    rows = []
    for code in ("H", "D", "A"):
        anchor = _anchor_id(f"prediction.probs.{code}")
        rows.append(
            f'<tr id="{anchor}">'
            f'<th scope="row"><span class="code">{code}</span> {html.escape(names[code])}</th>'
            f'<td class="num">{_pct(probs[code])}</td>'
            f'<td class="num mono">{probs[code]:.3f}</td>'
            "</tr>"
        )
    return "\n".join(rows)


def _bars(probs: Mapping[str, float], home: str, away: str) -> str:
    labels = {"H": f"{home} win", "D": "Draw", "A": f"{away} win"}
    parts = []
    for code in ("H", "D", "A"):
        width = max(probs[code] * 100.0, 0.5)
        parts.append(
            '<div class="bar-row">'
            f'<span class="bar-label">{html.escape(labels[code])}</span>'
            '<span class="bar-track">'
            f'<span class="bar bar-{code.lower()}" style="width:{width:.2f}%"></span>'
            "</span>"
            f'<span class="bar-value mono">{_pct(probs[code])}</span>'
            "</div>"
        )
    return "\n".join(parts)


def _history_rows(rows: List[Mapping[str, Any]]) -> str:
    if not rows:
        return '<tr><td colspan="5">No completed fixtures were used.</td></tr>'
    return "\n".join(
        "<tr>"
        f'<th scope="row" class="mono">{html.escape(row["fixture_id"])}</th>'
        f'<td>{html.escape(row["home"])} vs {html.escape(row["away"])}</td>'
        f'<td class="num mono">{html.escape(row["score"])}</td>'
        f'<td>{_iso(row["kickoff"])}</td>'
        f'<td>{_iso(row["observed_at"])}</td>'
        "</tr>"
        for row in rows
    )


def _excluded_rows(rows: List[Mapping[str, Any]]) -> str:
    return "\n".join(
        "<li>"
        f'<span class="mono">{html.escape(str(row["fixture_id"]))}</span> '
        f'({_iso(row["kickoff"])}): {html.escape(str(row["reason"]))}'
        "</li>"
        for row in rows
    )


def render_page(data: Mapping[str, Any]) -> str:
    """Render the report. Pure function so the layout can be tested directly."""

    fixture = data["fixture"]
    prediction = data["prediction"]
    run = data["run"]
    schedule = data["schedule"]
    probs = prediction["probs"]
    replay = bool(run.get("replay"))
    status_key = "synthetic-replay" if replay else "pre-kickoff"
    status_label = "Synthetic replay" if replay else "Pre-kickoff"
    note = str(run.get("status_note", ""))
    if replay:
        if "after kickoff" not in note:
            note += " The snapshot is after kickoff."
        if "not an on-time forecast" not in note:
            note += " It is not an on-time forecast."
    else:
        if "before kickoff" not in note:
            note += " The snapshot is before kickoff."

    home = str(fixture["home"])
    away = str(fixture["away"])
    title = f"{home} vs {away}: synthetic match report"

    later_items = schedule["later_revisions"]
    if later_items:
        later_html = "".join(
            "<li>"
            f'<span class="mono">revision {row["revision"]}</span>, '
            f'{html.escape(str(row["status"]))}, first seen {_stamp(row["first_seen_at"])}: '
            f'{html.escape(str(row["reason"]))}'
            "</li>"
            for row in later_items
        )
        later_block = f'<ul class="plain">{later_html}</ul>'
    else:
        later_block = '<p class="muted">No later revision was observed.</p>'

    if data["history"]["excluded"]:
        excluded_block = (
            "<h3>Excluded from history</h3>"
            f'<ul class="plain">{_excluded_rows(data["history"]["excluded"])}</ul>'
        )
    else:
        excluded_block = ""

    data_json = json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="{MARKER}">
<meta name="description" content="Synthetic match report with frozen home, draw and away probabilities.">
<title>{html.escape(title)}</title>
<style>
  :root {{
    color-scheme: light;
    --ink: #14201b;
    --muted: #5b6b63;
    --paper: #f5f7f4;
    --card: #ffffff;
    --line: #d9e2db;
    --pitch: #1d6b45;
    --pitch-soft: #e4f0e8;
    --home: #1d6b45;
    --draw: #8a7040;
    --away: #37506b;
    --warn-bg: #fff4df;
    --warn-line: #d9a441;
  }}
  * {{ box-sizing: border-box; }}
  html {{ -webkit-text-size-adjust: 100%; }}
  body {{
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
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
  .wrap {{ max-width: 980px; margin: 0 auto; padding: 1.25rem 1.25rem 3rem; }}
  header.hero {{
    background: linear-gradient(160deg, #143d2c 0%, #1d6b45 62%, #2c7f55 100%);
    color: #fff;
    border-radius: 18px;
    padding: 1.5rem 1.5rem 1.4rem;
  }}
  .eyebrow {{
    display: inline-block;
    font-size: 0.75rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    background: rgba(255, 255, 255, 0.16);
    border: 1px solid rgba(255, 255, 255, 0.28);
    border-radius: 999px;
    padding: 0.2rem 0.65rem;
  }}
  h1 {{ font-size: clamp(1.55rem, 4.2vw, 2.3rem); line-height: 1.15; margin: 0.8rem 0 0.4rem; }}
  .fixture-meta {{ margin: 0; color: #d8ece1; }}
  .scoreline {{
    display: grid;
    grid-template-columns: 1fr auto 1fr;
    align-items: center;
    gap: 0.9rem;
    text-align: center;
    margin: 1.4rem 0 0.2rem;
  }}
  .team {{ font-size: clamp(1.1rem, 3.4vw, 1.45rem); font-weight: 650; text-align: center; }}
  .versus {{
    font-size: 0.78rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: #c8e2d4;
    border: 1px solid rgba(255, 255, 255, 0.35);
    border-radius: 999px;
    padding: 0.25rem 0.6rem;
  }}
  .banner {{
    margin-top: 1rem;
    background: var(--warn-bg);
    border: 1px solid var(--warn-line);
    border-left: 6px solid var(--warn-line);
    border-radius: 12px;
    padding: 0.9rem 1rem;
  }}
  .banner strong {{ display: block; margin-bottom: 0.2rem; }}
  .banner p {{ margin: 0; color: #4a3a16; }}
  .grid {{ display: grid; gap: 1rem; margin-top: 1rem; }}
  @media (min-width: 860px) {{
    .grid.two {{ grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr); }}
  }}
  .card {{
    min-width: 0;
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 1.15rem 1.15rem 1.25rem;
    box-shadow: 0 1px 2px rgba(20, 32, 27, 0.04);
  }}
  .card h2 {{ font-size: 1.02rem; letter-spacing: 0.01em; margin: 0 0 0.85rem; }}
  .card h2 .tag {{
    font-size: 0.7rem;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--muted);
    border: 1px solid var(--line);
    border-radius: 999px;
    padding: 0.1rem 0.5rem;
    margin-left: 0.45rem;
    vertical-align: 0.15em;
  }}
  .card h3 {{ font-size: 0.92rem; margin: 1.2rem 0 0.45rem; }}
  .bars {{ margin: 0.2rem 0 0.6rem; }}
  .bar-row {{
    display: grid;
    grid-template-columns: 6.6rem 1fr 4.2rem;
    align-items: center;
    gap: 0.55rem;
    margin: 0.45rem 0;
  }}
  .bar-label {{ font-size: 0.88rem; color: var(--muted); }}
  .bar-track {{
    display: block;
    height: 0.7rem;
    background: #edf2ee;
    border-radius: 999px;
    overflow: hidden;
  }}
  .bar {{ display: block; height: 100%; border-radius: 999px; }}
  .bar-h {{ background: var(--home); }}
  .bar-d {{ background: var(--draw); }}
  .bar-a {{ background: var(--away); }}
  .bar-value {{ font-size: 0.85rem; text-align: right; }}
  .table-wrap {{ width: 100%; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
  caption {{
    text-align: left;
    color: var(--muted);
    font-size: 0.82rem;
    padding-bottom: 0.45rem;
  }}
  th, td {{ text-align: left; padding: 0.5rem 0.45rem; border-bottom: 1px solid #e8eee9; vertical-align: top; }}
  thead th {{
    font-size: 0.72rem;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--muted);
    border-bottom: 1px solid var(--line);
  }}
  tbody th {{ font-weight: 600; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace; }}
  .code {{
    display: inline-block;
    min-width: 1.35rem;
    text-align: center;
    font-size: 0.72rem;
    background: var(--pitch-soft);
    color: var(--pitch);
    border-radius: 5px;
    padding: 0 0.25rem;
  }}
  dl.meta {{ margin: 0; }}
  dl.meta div {{
    display: grid;
    grid-template-columns: minmax(7rem, 8.5rem) minmax(0, 1fr);
    gap: 0.5rem;
    padding: 0.42rem 0;
    border-bottom: 1px solid #eef3ef;
  }}
  dl.meta div:last-child {{ border-bottom: 0; }}
  dt {{ color: var(--muted); font-size: 0.82rem; min-width: 0; }}
  dd {{ margin: 0; min-width: 0; overflow-wrap: anywhere; font-size: 0.82rem; }}
  dd .hash {{ overflow-wrap: anywhere; }}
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
  ul.plain {{ margin: 0.2rem 0 0; padding-left: 1.1rem; font-size: 0.87rem; }}
  ul.plain li {{ margin: 0.3rem 0; }}
  .cmd {{
    margin: 0.35rem 0 0;
    background: #101a15;
    color: #e7f1ea;
    border-radius: 10px;
    padding: 0.7rem 0.8rem;
    font-size: 0.78rem;
    overflow-x: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }}
  .muted {{ color: var(--muted); }}
  footer {{ margin-top: 1.4rem; color: var(--muted); font-size: 0.8rem; }}
  .visually-hidden {{
    position: absolute; width: 1px; height: 1px; overflow: hidden;
    clip-path: inset(50%); white-space: nowrap;
  }}
  .assistant-intro {{ font-size: 0.85rem; margin: 0 0 0.8rem; }}
  .ask-form {{ display: flex; gap: 0.5rem; align-items: stretch; }}
  .ask-form input {{
    flex: 1 1 auto; min-width: 0; min-height: 2.75rem; border: 1px solid var(--line);
    border-radius: 10px; padding: 0.55rem 0.7rem; font: inherit; font-size: 0.95rem;
    background: var(--paper); color: var(--ink);
  }}
  .ask-form input:focus-visible {{ outline: 3px solid #2f8f61; outline-offset: 1px; }}
  .ask-form button {{
    min-height: 2.75rem; border: 0; border-radius: 10px; padding: 0 1.1rem; font: inherit; font-weight: 600;
    background: var(--pitch); color: #fff; cursor: pointer;
  }}
  .ask-form button:focus-visible {{ outline: 3px solid #2f8f61; outline-offset: 2px; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 0.45rem; margin: 0.7rem 0 0; }}
  .chip {{
    display: inline-flex; align-items: center; min-height: 2.75rem;
    font-size: 0.8rem; border: 1px solid var(--line); background: var(--pitch-soft);
    color: var(--pitch); border-radius: 999px; padding: 0.35rem 0.8rem; cursor: pointer;
    font-family: inherit; text-align: left;
  }}
  .chip:hover {{ border-color: #9ec4ad; }}
  .answer {{
    margin-top: 0.8rem; border: 1px solid var(--line); border-radius: 12px;
    background: #fbfdfb; padding: 0.75rem 0.85rem;
  }}
  .answer.abstain {{ background: var(--warn-bg); border-color: var(--warn-line); border-left: 5px solid var(--warn-line); }}
  .answer-text {{ margin: 0; font-size: 0.92rem; }}
  .answer-cites {{
    margin: 0.5rem 0 0; font-size: 0.78rem; color: var(--muted);
    display: flex; flex-wrap: wrap; align-items: center; gap: 0.25rem 0.35rem;
  }}
  .cite-label {{ font-weight: 600; color: var(--muted); }}
  .cite-link {{
    display: inline-flex; align-items: center; min-height: 1.9rem;
    text-decoration: none; border-radius: 6px;
  }}
  .cite-link code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
    background: var(--pitch-soft); color: var(--pitch); border: 1px solid #c3dccb;
    border-radius: 5px; padding: 0.12rem 0.38rem; text-decoration: underline;
    text-underline-offset: 2px;
  }}
  .cite-link:hover code {{ background: #d4e8db; border-color: var(--pitch); }}
  [id^="evidence-"] {{ scroll-margin-top: 1.2rem; }}
  [id^="evidence-"]:target {{
    outline: 2.5px solid var(--pitch);
    outline-offset: 3px;
    background-color: var(--pitch-soft);
    border-radius: 6px;
  }}
  tr[id^="evidence-"]:target th,
  tr[id^="evidence-"]:target td {{
    background-color: var(--pitch-soft);
  }}
  header.hero [id^="evidence-"]:target {{
    outline-color: #ffffff;
    background-color: rgba(255, 255, 255, 0.2);
    padding: 0 0.2rem;
  }}
  @media (max-width: 720px) {{
    .ask-form {{ flex-direction: column; }}
    .ask-form button {{ width: 100%; padding: 0.55rem; }}
    .cite-link {{ min-height: 2.75rem; padding: 0.2rem 0; }}
  }}
  a {{ color: var(--pitch); }}
  :focus-visible {{ outline: 3px solid #2f8f61; outline-offset: 2px; }}
  @media (max-width: 720px) {{
    .wrap {{ padding: 0.75rem 0.75rem 2rem; }}
    header.hero {{ border-radius: 14px; padding: 1.15rem 1rem 1.05rem; }}
    .card {{ padding: 1rem 0.9rem 1.05rem; border-radius: 13px; }}
    .scoreline {{ gap: 0.55rem; }}
    .versus {{ font-size: 0.68rem; }}
    .bar-row {{ grid-template-columns: 4.6rem 1fr 3.5rem; gap: 0.4rem; }}
    .bar-label {{ font-size: 0.8rem; }}
    dl.meta div {{ grid-template-columns: 1fr; gap: 0.1rem; }}
    table {{ font-size: 0.82rem; }}
    th, td {{ padding: 0.42rem 0.3rem; }}
    .prob-table caption {{ font-size: 0.74rem; }}
    .prob-table th,
    .prob-table td {{ padding: 0.4rem 0.25rem; font-size: 0.76rem; }}
    .prob-table .code {{ min-width: 1.1rem; font-size: 0.66rem; padding: 0 0.2rem; }}
    .history-table thead {{
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
      white-space: nowrap;
    }}
    .history-table tbody tr {{
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 0.15rem 0.6rem;
      padding: 0.6rem 0;
      border-bottom: 1px solid #e8eee9;
    }}
    .history-table tbody th,
    .history-table tbody td {{ border: 0; padding: 0; }}
    .history-table tbody th {{
      grid-column: 1 / -1;
      font-size: 0.75rem;
      letter-spacing: 0.04em;
      color: var(--muted);
    }}
    .history-table tbody td:nth-child(2) {{ grid-column: 1; font-weight: 600; }}
    .history-table tbody td:nth-child(3) {{ grid-column: 2; text-align: right; }}
    .history-table tbody td:nth-child(4),
    .history-table tbody td:nth-child(5) {{
      grid-column: 1 / -1;
      font-size: 0.74rem;
      color: var(--muted);
    }}
    .history-table tbody td:nth-child(4)::before {{ content: "Kickoff "; }}
    .history-table tbody td:nth-child(5)::before {{ content: "Observed "; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    * {{ animation: none !important; transition: none !important; scroll-behavior: auto !important; }}
  }}
</style>
</head>
<body>
<a class="skip" href="#main">Skip to the report</a>
<div class="wrap">
  <header class="hero">
    <span class="eyebrow">Synthetic data</span>
    <h1><span id="{_anchor_id('fixture.home')}">{html.escape(home)}</span> vs <span id="{_anchor_id('fixture.away')}">{html.escape(away)}</span></h1>
    <p class="fixture-meta">Fixture <span class="mono" id="{_anchor_id('fixture.fixture_id')}">{html.escape(fixture["fixture_id"])}</span> &middot; kickoff {_time(fixture["kickoff"])}</p>
    <div class="scoreline" aria-hidden="true">
      <span class="team">{html.escape(home)}</span>
      <span class="versus">vs</span>
      <span class="team away">{html.escape(away)}</span>
    </div>
  </header>

  <section class="banner" id="{_anchor_id('run.replay')}" data-run-status="{status_key}" aria-labelledby="status-heading">
    <strong id="status-heading"><span class="pill {'warn' if replay else ''}">{status_label}</span></strong>
    <p>{html.escape(note)}</p>
  </section>

  <main id="main">
    <div class="grid two">
      <section class="card" aria-labelledby="prob-heading">
        <h2 id="prob-heading">Match probabilities <span class="tag">frozen</span></h2>
        <div class="bars" role="img" aria-label="Home win {_pct(probs["H"])}, draw {_pct(probs["D"])}, away win {_pct(probs["A"])}">
          {_bars(probs, home, away)}
        </div>
        <div class="table-wrap">
        <table class="prob-table">
          <caption>Home, draw and away probabilities stored with this prediction.</caption>
          <thead>
            <tr><th scope="col">Outcome</th><th scope="col" class="num">Share</th><th scope="col" class="num">Stored value</th></tr>
          </thead>
          <tbody>
            {_outcome_rows(probs, home, away)}
          </tbody>
        </table>
        </div>
        <p class="muted" style="font-size:0.8rem;margin:0.75rem 0 0;">Computed from {prediction["history_size"]} completed fixtures with Laplace smoothing. This is a baseline frequency model, not a claim about form, injuries or lineups.</p>
      </section>

      <section class="card" aria-labelledby="run-heading">
        <h2 id="run-heading">Snapshot provenance</h2>
        <dl class="meta">
          <div id="{_anchor_id('run.mode')}"><dt>Mode</dt><dd><span class="pill">{html.escape(str(run["mode"]))}</span></dd></div>
          <div id="{_anchor_id('run.as_of')}"><dt>Cutoff (UTC)</dt><dd class="mono">{_stamp(run["as_of"])}</dd></div>
          <div><dt>Run recorded at (UTC)</dt><dd class="mono">{_stamp(run["frozen_at"])}</dd></div>
          <div id="{_anchor_id('run.snapshot_hash')}"><dt>Snapshot hash</dt><dd class="mono"><span class="hash">{_iso(run["snapshot_hash"])}</span></dd></div>
          <div id="{_anchor_id('prediction.prediction_id')}"><dt>Prediction ID</dt><dd class="mono"><span class="hash">{_iso(prediction["prediction_id"])}</span></dd></div>
          <div id="{_anchor_id('prediction.history_size')}"><dt>History size</dt><dd class="mono">{prediction["history_size"]} completed fixtures</dd></div>
          <div id="{_anchor_id('schedule.revision')}"><dt>Fixture revision</dt><dd class="mono">{schedule["revision"]} ({html.escape(str(schedule["status"]))})</dd></div>
          <div><dt>Linked kickoff</dt><dd class="mono">{_stamp(schedule["kickoff"])}</dd></div>
        </dl>
        <h3>Schedule history</h3>
        <div id="{_anchor_id('schedule.later_revisions')}">{later_block}</div>
      </section>
    </div>

    <section class="card" style="margin-top:1rem;" aria-labelledby="history-heading">
      <h2 id="history-heading">History used at the cutoff</h2>
      <div class="table-wrap">
      <table class="history-table">
        <caption>Only results observed at or before the cutoff enter the probabilities.</caption>
        <thead>
          <tr><th scope="col">Fixture</th><th scope="col">Match</th><th scope="col" class="num">Score</th><th scope="col">Kickoff</th><th scope="col">Observed</th></tr>
        </thead>
        <tbody>
          {_history_rows(data["history"]["used"])}
        </tbody>
      </table>
      </div>
      {excluded_block}
    </section>

    <section class="card assistant" style="margin-top:1rem;" aria-labelledby="ask-heading">
      <h2 id="ask-heading">Ask this report <span class="tag">read-only</span></h2>
      <p class="muted assistant-intro">Answers come only from the fields frozen above. If the report holds no evidence, the assistant abstains instead of guessing.</p>
      <form class="ask-form" id="ask-form" autocomplete="off">
        <label class="visually-hidden" for="ask-input">Your question about this report</label>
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

    <section class="card" style="margin-top:1rem;" aria-labelledby="trace-heading">
      <h2 id="trace-heading">Reproduce and verify</h2>
      <dl class="meta">
        <div><dt>Request file</dt><dd class="mono">{html.escape(data["inputs"]["request"]["path"])}</dd></div>
        <div><dt>Request SHA-256</dt><dd class="mono"><span class="hash">{html.escape(data["inputs"]["request"]["sha256"])}</span></dd></div>
        <div><dt>Schedule file</dt><dd class="mono">{html.escape(data["inputs"]["schedule"]["path"])}</dd></div>
        <div><dt>Schedule SHA-256</dt><dd class="mono"><span class="hash">{html.escape(data["inputs"]["schedule"]["sha256"])}</span></dd></div>
        <div><dt>Generated at</dt><dd class="mono">{_stamp(data["generated_at"])}</dd></div>
      </dl>
      <h3>Forecast command</h3>
      <pre class="cmd">python3 run_forecast.py --input {html.escape(data["inputs"]["request"]["path"])} \\
  --as-of {_iso(run["as_of"])} --db frozen.sqlite \\
  --schedule {html.escape(data["inputs"]["schedule"]["path"])} --json</pre>
      <h3>Report command</h3>
      <pre class="cmd">python3 build_demo.py --output-dir build/report --fixture {html.escape(fixture["fixture_id"])}</pre>
      <p class="muted" style="font-size:0.8rem;margin:0.7rem 0 0;">The builder calls the forecast CLI, reads the frozen SQLite row, and fails if the two disagree. Inputs are sample data; hashes identify the exact bytes used.</p>
    </section>

    <footer>
      <p>Generated by <span class="mono">build_demo.py</span> from synthetic sample data. This page is a static artifact: it contains no database and no third-party asset.</p>
    </footer>
  </main>
</div>
<script type="application/json" id="report-data">
{data_json}
</script>
<script>
{_assistant_script()}
window.CourtPitchAssistant.mount({{
  dataScriptId: "report-data",
  formId: "ask-form",
  inputId: "ask-input",
  outputId: "ask-answer",
  answerId: "ask-text",
  citationsId: "ask-cites",
  chipSelector: "#ask-chips .chip"
}});
</script>
</body>
</html>
"""


def _output_dir_is_safe(output_dir: Path) -> None:
    if output_dir.exists() and not output_dir.is_dir():
        raise BuildError(f"refusing to write: {output_dir} exists and is not a directory")
    if output_dir.is_dir():
        entries = list(output_dir.iterdir())
        unexpected = [entry.name for entry in entries if entry.name != "index.html"]
        if unexpected:
            raise BuildError(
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
        description="Build a standalone synthetic match report as index.html."
    )
    parser.add_argument("--output-dir", required=True, help="Directory for index.html.")
    parser.add_argument("--fixture", default=DEFAULT_FIXTURE, help="Fixture ID to report.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="Forecast request JSON.")
    parser.add_argument("--schedule", default=str(DEFAULT_SCHEDULE), help="Schedule feed JSON.")
    parser.add_argument("--as-of", default=DEFAULT_AS_OF, dest="as_of", help="Cutoff, ISO 8601 with offset.")
    parser.add_argument(
        "--audit-db",
        default=None,
        help="Keep the frozen SQLite snapshot at this path and read the row back from it.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    output_dir = Path(args.output_dir)
    try:
        data = build_report(
            Path(args.input).resolve(),
            Path(args.schedule).resolve(),
            args.as_of,
            args.fixture,
            Path(args.audit_db).resolve() if args.audit_db else None,
        )
        page = render_page(data)
        target = write_page(output_dir, page)
    except (BuildError, OSError, sqlite3.Error, json.JSONDecodeError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(
        "wrote {target} ({fixture}, snapshot {snapshot}, prediction {prediction}, "
        "status {status})".format(
            target=target,
            fixture=data["fixture"]["fixture_id"],
            snapshot=data["run"]["snapshot_hash"][:12],
            prediction=data["prediction"]["prediction_id"][:12],
            status="synthetic-replay" if data["run"]["replay"] else "pre-kickoff",
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
