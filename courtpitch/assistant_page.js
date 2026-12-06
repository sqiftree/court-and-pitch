/* Read-only assistant for the static report page.
 *
 * Mirrors courtpitch/assistant.py so the page works with no network and no
 * model call. tests/test_assistant_parity.py runs this file under node and
 * compares its answers with the Python implementation, so the two cannot
 * drift apart silently.
 */
(function (root) {
  "use strict";

  var ABSTAIN_TEXT =
    "The report does not answer that. It only holds the frozen probabilities, " +
    "the snapshot provenance and the history used at the cutoff.";

  var OUTCOME_WORDS = [
    ["home", "H"],
    ["draw", "D"],
    ["tie", "D"],
    ["away", "A"],
  ];

  function normalise(question) {
    var cleaned = String(question || "").trim().toLowerCase();
    cleaned = cleaned.replace(/[?!.,]/g, " ");
    return cleaned.split(/\s+/).filter(Boolean).join(" ");
  }

  function probWords(prob) {
    return (prob * 100).toFixed(2) + "%";
  }

  function outcomeFor(text) {
    var words = text.split(" ");
    for (var i = 0; i < OUTCOME_WORDS.length; i += 1) {
      if (words.indexOf(OUTCOME_WORDS[i][0]) !== -1) return OUTCOME_WORDS[i][1];
    }
    return null;
  }

  function hasAny(text, tokens) {
    for (var i = 0; i < tokens.length; i += 1) {
      if (text.indexOf(tokens[i]) !== -1) return true;
    }
    return false;
  }

  function asksProbability(t) {
    return hasAny(t, ["probab", "chance", "odds", "percent", "likelihood", "win"]);
  }
  function asksHistory(t) {
    return hasAny(t, ["history", "how many match", "sample size"]);
  }
  function asksProvenance(t) {
    return hasAny(t, ["cutoff", "snapshot", "hash", "provenance", "frozen", "when"]);
  }
  function asksFixture(t) {
    return hasAny(t, ["fixture", "who play", "who is playing", "which match", "teams"]);
  }
  function asksMode(t) {
    return hasAny(t, ["mode", "synthetic", "replay", "live"]);
  }

  function result(answer, citations) {
    return { answer: answer, citations: citations, abstain: false };
  }
  function abstain() {
    return { answer: ABSTAIN_TEXT, citations: [], abstain: true };
  }

  function labels(data) {
    var f = (data && data.fixture) || {};
    var home = String(f.home == null ? "" : f.home);
    var away = String(f.away == null ? "" : f.away);
    var id = String(f.fixture_id == null ? "" : f.fixture_id);
    return { label: home + " vs " + away, id: id, both: home + " vs " + away + " (" + id + ")" };
  }

  function answerProbability(text, data) {
    var code = outcomeFor(text);
    var probs = ((data && data.prediction) || {}).probs || {};
    if (!code || !(code in probs)) return abstain();
    var names = { H: "home win", D: "draw", A: "away win" };
    return result(
      "The frozen " + names[code] + " probability for " + labels(data).both + " is " +
        probWords(Number(probs[code])) + ".",
      ["prediction.probs." + code]
    );
  }

  function answerAllProbabilities(data) {
    var probs = ((data && data.prediction) || {}).probs || {};
    var codes = ["H", "D", "A"].filter(function (c) {
      return c in probs;
    });
    if (!codes.length) return abstain();
    var names = { H: "home win", D: "draw", A: "away win" };
    var parts = codes.map(function (c) {
      return names[c] + " " + probWords(Number(probs[c]));
    });
    return result(
      "Frozen probabilities for " + labels(data).both + ": " + parts.join(", ") + ".",
      codes.map(function (c) {
        return "prediction.probs." + c;
      })
    );
  }

  function answerFixture(data) {
    var l = labels(data);
    if (!l.label.replace(/\s+vs\s*$/, "").trim() || !l.id) return abstain();
    var kickoff = String(((data && data.fixture) || {}).kickoff || "");
    var suffix = kickoff ? " Kickoff is " + kickoff + "." : "";
    return result(
      "This report covers " + l.label + ", fixture " + l.id + "." + suffix,
      ["fixture.home", "fixture.away", "fixture.fixture_id"]
    );
  }

  function answerProvenance(data) {
    var run = (data && data.run) || {};
    var asOf = String(run.as_of == null ? "" : run.as_of);
    var snap = String(run.snapshot_hash == null ? "" : run.snapshot_hash);
    if (!asOf || !snap) return abstain();
    return result(
      "The cutoff is " + asOf + " and the snapshot hash is " + snap + ". " +
        "Only results observed at or before the cutoff entered the probabilities.",
      ["run.as_of", "run.snapshot_hash"]
    );
  }

  function answerHistory(data) {
    var p = (data && data.prediction) || {};
    var id = String(p.prediction_id == null ? "" : p.prediction_id);
    var size = p.history_size;
    if (size == null || !id) return abstain();
    return result(
      size + " completed fixtures were used. The prediction ID is " + id + ".",
      ["prediction.history_size", "prediction.prediction_id"]
    );
  }

  function answerMode(data) {
    var run = (data && data.run) || {};
    var mode = String(run.mode == null ? "" : run.mode);
    if (!mode) return abstain();
    var label = run.replay
      ? "a synthetic replay (treat it as a demonstration only)"
      : "a pre-kickoff run";
    return result("The stored run mode is " + mode + "; it is " + label + ".", [
      "run.mode",
      "run.replay",
    ]);
  }

  function answer(question, data) {
    var text = normalise(question);
    if (!text) return abstain();

    var f = (data && data.fixture) || {};
    var home = String(f.home == null ? "" : f.home).toLowerCase();
    var away = String(f.away == null ? "" : f.away).toLowerCase();
    if (text.indexOf("who will win") !== -1 && text.indexOf(home) === -1 && text.indexOf(away) === -1) {
      return abstain();
    }

    if (asksProbability(text)) {
      return outcomeFor(text) ? answerProbability(text, data) : answerAllProbabilities(data);
    }
    if (asksHistory(text)) return answerHistory(data);
    if (asksMode(text)) return answerMode(data);
    if (asksProvenance(text)) return answerProvenance(data);
    if (asksFixture(text)) return answerFixture(data);
    return abstain();
  }

  var api = { answer: answer, abstainText: ABSTAIN_TEXT };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.CourtPitchAssistant = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
