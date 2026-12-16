"""Read-only assistant over frozen match and parlay slip reports.

The assistant answers questions about a report payload that was already
built by ``build_demo.py`` or ``build_slip_demo.py``. It is deliberately
narrow: it recognises a fixed set of intents, quotes the value stored in
the report and cites the field it came from with a deterministic HTML
anchor. When the report holds no evidence for a question it abstains
instead of guessing. There is no live data, no model call and no network
access here.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ABSTAIN_TEXT = (
    "The report does not answer that. It only holds the frozen probabilities, "
    "the snapshot provenance and the history used at the cutoff."
)

SLIP_ABSTAIN_TEXT = (
    "The report does not answer that. It only holds the frozen fixture "
    "probabilities, synthetic quote metadata, snapshot provenance and any "
    "embedded slip replay."
)

OUTCOME_WORDS: Tuple[Tuple[str, str], ...] = (
    ("home", "H"),
    ("draw", "D"),
    ("tie", "D"),
    ("away", "A"),
)

OUTCOME_NAMES: Dict[str, str] = {
    "H": "home win",
    "D": "draw",
    "A": "away win",
}


def citation_anchor(field: str) -> str:
    """Return the deterministic HTML element id for a cited report field."""

    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(field or "")).strip("-")
    return f"evidence-{slug}" if slug else "evidence"


def _prob_words(prob: float) -> str:
    return f"{prob * 100:.2f}%"


def _normalise(question: str) -> str:
    cleaned = question.strip().lower()
    for old, new in (("?", " "), ("!", " "), (".", " "), (",", " ")):
        cleaned = cleaned.replace(old, new)
    return " ".join(cleaned.split())


def _outcome_for(text: str) -> Optional[str]:
    words = set(text.split())
    for word, code in OUTCOME_WORDS:
        if word in words:
            return code
    return None


def _asks_probability(text: str) -> bool:
    return any(
        token in text
        for token in ("probab", "chance", "odds", "percent", "likelihood", "win")
    )


def _asks_joint_probability(text: str) -> bool:
    return any(
        token in text
        for token in (
            "joint",
            "combined probability",
            "combined win",
            "parlay probability",
            "accumulator probability",
        )
    )


def _asks_slip_settlement(text: str) -> bool:
    return any(
        token in text
        for token in (
            "settle",
            "void",
            "correction",
            "slip status",
            "slip settlement",
            "slip id",
            "frozen slip",
            "settled quote",
            "combined quote",
            "parlay quote",
            "accumulator quote",
        )
    )


def _asks_quotes(text: str) -> bool:
    return any(token in text for token in ("quote", "quotes", "price"))


def _asks_history(text: str) -> bool:
    return any(
        token in text
        for token in ("history", "how many match", "sample size", "prediction id")
    )


def _asks_schedule(text: str) -> bool:
    return any(token in text for token in ("schedule", "revision", "postpon"))


def _asks_provenance(text: str) -> bool:
    return any(
        token in text
        for token in ("cutoff", "snapshot", "hash", "provenance", "frozen", "when")
    )


def _asks_fixture(text: str) -> bool:
    return any(
        token in text
        for token in ("fixture", "who play", "who is playing", "which match", "teams")
    )


def _asks_mode(text: str) -> bool:
    return any(token in text for token in ("mode", "synthetic", "replay", "live"))


def _result(answer: str, *citations: str) -> Dict[str, Any]:
    cites = list(citations)
    return {
        "answer": answer,
        "citations": cites,
        "citation_links": [
            {"field": field, "href": f"#{citation_anchor(field)}"}
            for field in cites
        ],
        "abstain": False,
    }


def _abstain(slip_mode: bool = False) -> Dict[str, Any]:
    return {
        "answer": SLIP_ABSTAIN_TEXT if slip_mode else ABSTAIN_TEXT,
        "citations": [],
        "citation_links": [],
        "abstain": True,
    }


def _fixture_label(data: Mapping[str, Any]) -> Tuple[str, str, str]:
    fixture = data.get("fixture", {})
    home = str(fixture.get("home", ""))
    away = str(fixture.get("away", ""))
    fixture_id = str(fixture.get("fixture_id", ""))
    return f"{home} vs {away}", fixture_id, f"{home} vs {away} ({fixture_id})"


def _answer_probability(text: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    code = _outcome_for(text)
    prediction = data.get("prediction", {})
    probs = prediction.get("probs", {})
    if code is None or code not in probs:
        return _abstain()
    _, _, label = _fixture_label(data)
    outcome_name = OUTCOME_NAMES[code]
    return _result(
        f"The frozen {outcome_name} probability for {label} is {_prob_words(float(probs[code]))}.",
        f"prediction.probs.{code}",
    )


def _answer_all_probabilities(data: Mapping[str, Any]) -> Dict[str, Any]:
    probs = data.get("prediction", {}).get("probs", {})
    if not probs:
        return _abstain()
    _, _, label = _fixture_label(data)
    parts = []
    for code in ("H", "D", "A"):
        if code in probs:
            parts.append(f"{OUTCOME_NAMES[code]} {_prob_words(float(probs[code]))}")
    if not parts:
        return _abstain()
    return _result(
        f"Frozen probabilities for {label}: " + ", ".join(parts) + ".",
        *[f"prediction.probs.{code}" for code in ("H", "D", "A") if code in probs],
    )


def _answer_fixture(data: Mapping[str, Any]) -> Dict[str, Any]:
    label, fixture_id, _ = _fixture_label(data)
    if not label.strip(" vs") or not fixture_id:
        return _abstain()
    kickoff = str(data.get("fixture", {}).get("kickoff", ""))
    suffix = f" Kickoff is {kickoff}." if kickoff else ""
    return _result(
        f"This report covers {label}, fixture {fixture_id}.{suffix}",
        "fixture.home",
        "fixture.away",
        "fixture.fixture_id",
    )


def _answer_provenance(data: Mapping[str, Any], slip_mode: bool = False) -> Dict[str, Any]:
    run = data.get("run", {})
    as_of = str(run.get("as_of", ""))
    snapshot = str(run.get("snapshot_hash", ""))
    if not as_of or not snapshot:
        return _abstain(slip_mode)
    return _result(
        f"The cutoff is {as_of} and the snapshot hash is {snapshot}. "
        "Only results observed at or before the cutoff entered the probabilities.",
        "run.as_of",
        "run.snapshot_hash",
    )


def _answer_history(data: Mapping[str, Any]) -> Dict[str, Any]:
    prediction = data.get("prediction", {})
    ground = str(prediction.get("prediction_id", ""))
    size = prediction.get("history_size")
    if size is None or not ground:
        return _abstain()
    return _result(
        f"{size} completed fixtures were used. The prediction ID is {ground}.",
        "prediction.history_size",
        "prediction.prediction_id",
    )


def _answer_schedule(data: Mapping[str, Any]) -> Dict[str, Any]:
    schedule = data.get("schedule", {})
    if not isinstance(schedule, Mapping):
        return _abstain()
    revision = schedule.get("revision")
    status = str(schedule.get("status", ""))
    if revision is None or not status:
        return _abstain()
    later = schedule.get("later_revisions") or []
    citations = ["schedule.revision"]
    extra = ""
    if isinstance(later, Sequence) and not isinstance(later, (str, bytes)) and len(later) > 0:
        count = len(later)
        noun = "revision" if count == 1 else "revisions"
        extra = f" {count} later schedule {noun} arrived after the cutoff and did not alter this prediction."
        citations.append("schedule.later_revisions")
    return _result(
        f"This prediction is linked to schedule revision {revision} (status: {status}).{extra}",
        *citations,
    )


def _answer_mode(data: Mapping[str, Any], slip_mode: bool = False) -> Dict[str, Any]:
    run = data.get("run", {})
    mode = str(run.get("mode", ""))
    if not mode:
        return _abstain(slip_mode)
    replay = bool(run.get("replay"))
    label = (
        "a synthetic replay (treat it as a demonstration only)"
        if replay
        else "a pre-kickoff run"
    )
    return _result(f"The stored run mode is {mode}; it is {label}.", "run.mode", "run.replay")


def _match_slip_fixture(
    text: str, fixtures: Sequence[Mapping[str, Any]]
) -> Optional[Mapping[str, Any]]:
    words = set(text.split())
    for item in fixtures:
        fid = str(item.get("fixture_id", "")).lower()
        home = str(item.get("home", "")).lower()
        away = str(item.get("away", "")).lower()
        if fid and fid in text:
            return item
        if home and home in words:
            return item
        if away and away in words:
            return item
    return None


def _outcome_for_fixture(text: str, fixture: Mapping[str, Any]) -> Optional[str]:
    direct = _outcome_for(text)
    if direct is not None:
        return direct
    words = set(text.split())
    if "win" not in words:
        return None
    home = str(fixture.get("home", "")).lower()
    away = str(fixture.get("away", "")).lower()
    home_hit = bool(home) and home in words
    away_hit = bool(away) and away in words
    if home_hit and not away_hit:
        return "H"
    if away_hit and not home_hit:
        return "A"
    return None


def _item_label(item: Mapping[str, Any]) -> str:
    home = str(item.get("home", ""))
    away = str(item.get("away", ""))
    fid = str(item.get("fixture_id", ""))
    return f"{home} vs {away} ({fid})"


def _answer_slip_joint_probability(data: Mapping[str, Any]) -> Dict[str, Any]:
    replay = data.get("replay_report")
    if not isinstance(replay, Mapping):
        return _abstain(True)
    slip = replay.get("slip")
    if not isinstance(slip, Mapping):
        return _abstain(True)
    status = str(slip.get("joint_probability_status", ""))
    if not status:
        return _abstain(True)
    if status == "single_marginal" and slip.get("joint_probability") is not None:
        pct = _prob_words(float(slip["joint_probability"]))
        return _result(
            f"Single-leg marginal win probability for the frozen slip is {pct}.",
            "replay_report.slip.joint_probability_status",
        )
    bounds = slip.get("joint_probability_bounds")
    bounds_note = ""
    if isinstance(bounds, Sequence) and not isinstance(bounds, (str, bytes)) and len(bounds) == 2:
        low = _prob_words(float(bounds[0]))
        high = _prob_words(float(bounds[1]))
        bounds_note = f" Model-free Frechet bounds are {low} to {high}."
    return _result(
        "Combined win probability is not estimable without a dependence model; "
        f"marginal probabilities are not multiplied.{bounds_note}",
        "replay_report.slip.joint_probability_status",
    )


def _answer_slip_settlement(text: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    replay = data.get("replay_report")
    if not isinstance(replay, Mapping):
        return _abstain(True)
    slip = replay.get("slip")
    cur = replay.get("current_settlement")
    if not isinstance(slip, Mapping) or not isinstance(cur, Mapping):
        return _abstain(True)
    slip_id = str(slip.get("slip_id", ""))
    status = str(cur.get("status", ""))
    if not slip_id or not status:
        return _abstain(True)

    if "void" in text:
        legs = cur.get("legs") or []
        void_legs = [
            leg for leg in legs if isinstance(leg, Mapping) and leg.get("status") == "void"
        ]
        if not void_legs:
            return _result(
                f"No leg is void in the current settlement (status: {status}).",
                "replay_report.current_settlement.status",
            )
        notes = []
        citations = ["replay_report.current_settlement.status"]
        for leg in void_legs:
            fid = str(leg.get("fixture_id", ""))
            reason = str(leg.get("void_reason") or "voided under market rule")
            notes.append(f"{fid}: {reason}")
            if fid:
                citations.append(f"replay_report.legs.{fid}")
        settled_q = str(cur.get("settled_quote_display") or "not shown")
        return _result(
            f"Void leg record ({status}, settled quote {settled_q}): " + "; ".join(notes) + ".",
            *citations,
        )

    orig_q = str(slip.get("combined_quote_display") or "not shown")
    settled_q = str(cur.get("settled_quote_display") or "not shown")
    history = replay.get("settlement_history") or []
    rev_count = len(history) if isinstance(history, Sequence) else 1
    return _result(
        f"Frozen slip {slip_id} is {status} (original combined quote {orig_q}, "
        f"settled quote {settled_q}, {rev_count} settlement revisions recorded).",
        "replay_report.slip.slip_id",
        "replay_report.current_settlement.status",
        "replay_report.slip.combined_quote_display",
        "replay_report.current_settlement.settled_quote_display",
    )


def _answer_slip_quotes(
    text: str, data: Mapping[str, Any], fixtures: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    target = _match_slip_fixture(text, fixtures)
    selected = [target] if target is not None else list(fixtures)
    if not selected:
        return _abstain(True)
    segments = []
    citations: List[str] = []
    for item in selected:
        fid = str(item.get("fixture_id", ""))
        quotes = item.get("quotes") or {}
        if not fid or not isinstance(quotes, Mapping):
            continue
        q_parts = []
        for code in ("H", "D", "A"):
            if code in quotes:
                q_obj = quotes.get(code)
                val = (
                    str(q_obj.get("decimal_quote"))
                    if isinstance(q_obj, Mapping) and q_obj.get("decimal_quote") is not None
                    else "missing quote"
                )
                q_parts.append(f"{OUTCOME_NAMES[code]} {val}")
                citations.append(f"fixtures.{fid}.quotes.{code}")
        if q_parts:
            segments.append(f"{_item_label(item)}: " + ", ".join(q_parts))
    if not segments:
        return _abstain(True)
    meta = data.get("quote_meta") or {}
    source = str(meta.get("source", "")) if isinstance(meta, Mapping) else ""
    source_note = f" Source: {source}." if source else ""
    if source:
        citations.append("quote_meta.source")
    return _result(
        "Synthetic sample decimal quotes: " + "; ".join(segments) + "." + source_note,
        *citations,
    )


def _answer_slip_probabilities(
    text: str, fixtures: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    target = _match_slip_fixture(text, fixtures)
    if target is not None:
        fid = str(target.get("fixture_id", ""))
        probs = target.get("probs") or {}
        if not fid or not isinstance(probs, Mapping) or not probs:
            return _abstain(True)
        code = _outcome_for_fixture(text, target)
        if code is not None:
            if code not in probs:
                return _abstain(True)
            return _result(
                f"The frozen {OUTCOME_NAMES[code]} probability for {_item_label(target)} "
                f"is {_prob_words(float(probs[code]))}.",
                f"fixtures.{fid}.probs.{code}",
            )
        parts = [
            f"{OUTCOME_NAMES[c]} {_prob_words(float(probs[c]))}"
            for c in ("H", "D", "A")
            if c in probs
        ]
        if not parts:
            return _abstain(True)
        return _result(
            f"Frozen probabilities for {_item_label(target)}: " + ", ".join(parts) + ".",
            *[f"fixtures.{fid}.probs.{c}" for c in ("H", "D", "A") if c in probs],
        )

    code = _outcome_for(text)
    segments = []
    citations: List[str] = []
    for item in fixtures:
        fid = str(item.get("fixture_id", ""))
        probs = item.get("probs") or {}
        if not fid or not isinstance(probs, Mapping):
            continue
        if code is not None:
            if code in probs:
                segments.append(
                    f"{_item_label(item)} {OUTCOME_NAMES[code]} {_prob_words(float(probs[code]))}"
                )
                citations.append(f"fixtures.{fid}.probs.{code}")
        else:
            parts = [
                f"{OUTCOME_NAMES[c]} {_prob_words(float(probs[c]))}"
                for c in ("H", "D", "A")
                if c in probs
            ]
            if parts:
                segments.append(f"{_item_label(item)}: " + ", ".join(parts))
                for c in ("H", "D", "A"):
                    if c in probs:
                        citations.append(f"fixtures.{fid}.probs.{c}")
    if not segments:
        return _abstain(True)
    return _result("Frozen probabilities: " + "; ".join(segments) + ".", *citations)


def _answer_slip_history(
    text: str, fixtures: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    target = _match_slip_fixture(text, fixtures)
    selected = [target] if target is not None else list(fixtures)
    segments = []
    citations: List[str] = []
    for item in selected:
        fid = str(item.get("fixture_id", ""))
        size = item.get("history_size")
        pid = str(item.get("prediction_id", ""))
        if not fid or size is None or not pid:
            continue
        segments.append(f"{_item_label(item)}: {size} completed fixtures (prediction {pid})")
        citations.append(f"fixtures.{fid}.history_size")
        citations.append(f"fixtures.{fid}.prediction_id")
    if not segments:
        return _abstain(True)
    return _result("History used at the cutoff: " + "; ".join(segments) + ".", *citations)


def _answer_slip_schedule(
    text: str, fixtures: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    target = _match_slip_fixture(text, fixtures)
    selected = [target] if target is not None else list(fixtures)
    segments = []
    citations: List[str] = []
    for item in selected:
        fid = str(item.get("fixture_id", ""))
        rev = item.get("schedule_revision")
        if not fid or rev is None:
            continue
        segments.append(f"{_item_label(item)}: schedule revision {rev}")
        citations.append(f"fixtures.{fid}.schedule_revision")
    if not segments:
        return _abstain(True)
    return _result("Linked schedule revisions: " + "; ".join(segments) + ".", *citations)


def _answer_slip_fixtures(fixtures: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    segments = []
    citations: List[str] = []
    for item in fixtures:
        fid = str(item.get("fixture_id", ""))
        home = str(item.get("home", ""))
        away = str(item.get("away", ""))
        if not fid or not home or not away:
            continue
        kickoff = str(item.get("kickoff", ""))
        suffix = f" (kickoff {kickoff})" if kickoff else ""
        segments.append(f"{home} vs {away} [{fid}]{suffix}")
        citations.append(f"fixtures.{fid}")
    if not segments:
        return _abstain(True)
    return _result("This slip report covers: " + "; ".join(segments) + ".", *citations)


def _answer_slip_report(text: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    raw_fixtures = data.get("fixtures") or []
    fixtures = [f for f in raw_fixtures if isinstance(f, Mapping)]
    if not fixtures:
        return _abstain(True)

    if "who will win" in text:
        known = False
        for item in fixtures:
            home = str(item.get("home", "")).lower()
            away = str(item.get("away", "")).lower()
            if (home and home in text) or (away and away in text):
                known = True
                break
        if not known:
            return _abstain(True)

    if _asks_joint_probability(text):
        return _answer_slip_joint_probability(data)

    if _asks_slip_settlement(text):
        return _answer_slip_settlement(text, data)

    if _asks_quotes(text):
        return _answer_slip_quotes(text, data, fixtures)

    if _asks_probability(text):
        return _answer_slip_probabilities(text, fixtures)

    if _asks_history(text):
        return _answer_slip_history(text, fixtures)

    if _asks_schedule(text):
        return _answer_slip_schedule(text, fixtures)

    if _asks_mode(text):
        return _answer_mode(data, slip_mode=True)

    if _asks_provenance(text):
        return _answer_provenance(data, slip_mode=True)

    if _asks_fixture(text):
        return _answer_slip_fixtures(fixtures)

    return _abstain(True)


def answer_question(question: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    """Answer one question about a report payload, or abstain."""

    is_slip = isinstance(data.get("fixtures"), list)
    text = _normalise(question or "")
    if not text:
        return _abstain(is_slip)

    if is_slip:
        return _answer_slip_report(text, data)

    fixture = data.get("fixture", {})
    home = str(fixture.get("home", "")).lower()
    away = str(fixture.get("away", "")).lower()
    if "who will win" in text and home not in text and away not in text:
        return _abstain()

    if _asks_probability(text):
        code = _outcome_for(text)
        return _answer_probability(text, data) if code else _answer_all_probabilities(data)

    if _asks_history(text):
        return _answer_history(data)

    if _asks_schedule(text):
        return _answer_schedule(data)

    if _asks_mode(text):
        return _answer_mode(data)

    if _asks_provenance(text):
        return _answer_provenance(data)

    if _asks_fixture(text):
        return _answer_fixture(data)

    return _abstain()


def suggested_questions(data: Optional[Mapping[str, Any]] = None) -> List[str]:
    """Questions the report can always answer, for prompt chips in the page."""

    if data is not None and isinstance(data.get("fixtures"), list):
        fourth = (
            "What is the slip settlement status?"
            if isinstance(data.get("replay_report"), Mapping)
            else "Which fixtures are in this report?"
        )
        return [
            "What are the frozen probabilities?",
            "What are the synthetic quotes?",
            "What is the cutoff and snapshot hash?",
            fourth,
        ]
    return [
        "What are the frozen probabilities?",
        "What is the cutoff and snapshot hash?",
        "Which fixture is this?",
        "How many matches are in the history?",
    ]
