"""Read-only adapter between stored forecast reports and the offline assistant."""

import json
from html import escape
from urllib.parse import parse_qs, quote

from courtpitch.assistant import answer_question, suggested_questions


def request(body, content_type):
    text = body.decode("utf-8")
    if content_type.split(";")[0].strip().lower() == "application/json":
        fields = json.loads(text)
    else:
        fields = {k: v[0] for k, v in parse_qs(text).items() if len(v) == 1}
    if not isinstance(fields, dict):
        raise ValueError
    pid, question = fields.get("prediction_id"), fields.get("question") or fields.get("custom")
    if not all(isinstance(s, str) and s.strip() for s in (pid, question)) or len(question) > 300:
        raise ValueError
    return pid.strip(), question.strip()


def answer(report, question):
    prediction = report["prediction"]
    pid = prediction["prediction_id"]
    context = {
        "run": dict(report["provenance"], snapshot_hash=prediction["snapshot_hash"]),
        "fixture": prediction,
        "prediction": dict(prediction, probs={
            row["outcome"]: row["probability"] for row in prediction["outcomes"]
        }),
    }
    result = answer_question(question, context)
    for link in result["citation_links"]:
        link["href"] = "/report/" + quote(pid, safe="")
    return dict(result, question=question, prediction_id=pid)


def page(fixtures, selected, result=None):
    intro = ("<h1>Ask a forecast</h1><p>Choose a frozen prediction. Answers come from "
             "that report only, not live news, injuries or Match Lab simulations.</p>")
    if not fixtures:
        return intro + '<p class="empty">No forecasts available.</p>'
    options = []
    for row in fixtures:
        pid = row["prediction_id"]
        title = f'{row["home"]} vs {row["away"]} · {row["kickoff"]}'
        active = " selected" if pid == selected else ""
        options.append(f'<option value="{escape(pid)}"{active}>{escape(title)}</option>')
    prompts = " ".join(f'<button name="question" value="{escape(q)}">{escape(q)}</button>'
                       for q in suggested_questions())
    body = (intro + '<form method="post" action="/ask"><label>Forecast '
            '<select name="prediction_id">' + "".join(options) + '</select></label>'
            '<p><label>Question <input maxlength="300" name="custom" '
            'placeholder="Which fixture is this?"></label> <button>Ask</button></p>'
            '<p>Or pick a question</p>' + prompts + '</form>')
    if result:
        body += f'<h2>{escape(result["question"])}</h2><p>{escape(result["answer"])}</p>'
        if result["citation_links"]:
            body += '<p>Evidence: ' + ' · '.join(
                f'<a href="{escape(link["href"])}">{escape(link["field"])}</a>'
                for link in result["citation_links"]) + '</p>'
    return body