"""Read-only assistant over one frozen match report.

The assistant answers questions about a report payload that was already
built by ``build_demo.py``. It is deliberately narrow: it recognises a
fixed set of intents, quotes the value stored in the report and cites the
field it came from. When the report holds no evidence for a question it
abstains instead of guessing. There is no live data, no model call and no
network access here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ABSTAIN_TEXT = (
    "The report does not answer that. It only holds the frozen probabilities, "
    "the snapshot provenance and the history used at the cutoff."
)

OUTCOME_WORDS: Tuple[Tuple[str, str], ...] = (
    ("home", "H"),
    ("draw", "D"),
    ("tie", "D"),
    ("away", "A"),
)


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


def _asks_history(text: str) -> bool:
    return any(token in text for token in ("history", "how many match", "sample size"))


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
    return {"answer": answer, "citations": list(citations), "abstain": False}


def _abstain() -> Dict[str, Any]:
    return {"answer": ABSTAIN_TEXT, "citations": [], "abstain": True}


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
    outcome_name = {"H": "home win", "D": "draw", "A": "away win"}[code]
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
    for code, name in (("H", "home win"), ("D", "draw"), ("A", "away win")):
        if code in probs:
            parts.append(f"{name} {_prob_words(float(probs[code]))}")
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


def _answer_provenance(data: Mapping[str, Any]) -> Dict[str, Any]:
    run = data.get("run", {})
    as_of = str(run.get("as_of", ""))
    snapshot = str(run.get("snapshot_hash", ""))
    if not as_of or not snapshot:
        return _abstain()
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


def _answer_mode(data: Mapping[str, Any]) -> Dict[str, Any]:
    run = data.get("run", {})
    mode = str(run.get("mode", ""))
    if not mode:
        return _abstain()
    replay = bool(run.get("replay"))
    label = "a synthetic replay (treat it as a demonstration only)" if replay else "a pre-kickoff run"
    return _result(f"The stored run mode is {mode}; it is {label}.", "run.mode", "run.replay")


def answer_question(question: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    """Answer one question about a report payload, or abstain."""

    text = _normalise(question or "")
    if not text:
        return _abstain()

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

    if _asks_mode(text):
        return _answer_mode(data)

    if _asks_provenance(text):
        return _answer_provenance(data)

    if _asks_fixture(text):
        return _answer_fixture(data)

    return _abstain()


def suggested_questions() -> List[str]:
    """Questions the report can always answer, for prompt chips in the page."""

    return [
        "What are the frozen probabilities?",
        "What is the cutoff and snapshot hash?",
        "Which fixture is this?",
        "How many matches are in the history?",
    ]
