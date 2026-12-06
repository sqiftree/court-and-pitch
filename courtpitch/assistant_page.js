/* Read-only assistant for the static match and parlay slip report pages.
 *
 * Mirrors courtpitch/assistant.py so the page works with no network and no
 * model call. tests/test_assistant_parity.py runs this file under node and
 * compares its answers and clickable citation links with the Python module,
 * so the two cannot drift apart silently.
 */
(function (root) {
  "use strict";

  var ABSTAIN_TEXT =
    "The report does not answer that. It only holds the frozen probabilities, " +
    "the snapshot provenance and the history used at the cutoff.";

  var SLIP_ABSTAIN_TEXT =
    "The report does not answer that. It only holds the frozen fixture " +
    "probabilities, synthetic quote metadata, snapshot provenance and any " +
    "embedded slip replay.";

  var OUTCOME_WORDS = [
    ["home", "H"],
    ["draw", "D"],
    ["tie", "D"],
    ["away", "A"],
  ];

  var OUTCOME_NAMES = { H: "home win", D: "draw", A: "away win" };

  function citationAnchor(field) {
    var slug = String(field == null ? "" : field)
      .replace(/[^A-Za-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "");
    return slug ? "evidence-" + slug : "evidence";
  }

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
  function asksJointProbability(t) {
    return hasAny(t, [
      "joint",
      "combined probability",
      "combined win",
      "parlay probability",
      "accumulator probability",
    ]);
  }
  function asksSlipSettlement(t) {
    return hasAny(t, [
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
    ]);
  }
  function asksQuotes(t) {
    return hasAny(t, ["quote", "quotes", "price"]);
  }
  function asksHistory(t) {
    return hasAny(t, ["history", "how many match", "sample size", "prediction id"]);
  }
  function asksSchedule(t) {
    return hasAny(t, ["schedule", "revision", "postpon"]);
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
    var cites = citations.slice();
    var links = cites.map(function (field) {
      return { field: field, href: "#" + citationAnchor(field) };
    });
    return {
      answer: answer,
      citations: cites,
      citation_links: links,
      abstain: false,
    };
  }

  function abstain(slipMode) {
    return {
      answer: slipMode ? SLIP_ABSTAIN_TEXT : ABSTAIN_TEXT,
      citations: [],
      citation_links: [],
      abstain: true,
    };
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
    if (!code || !(code in probs)) return abstain(false);
    return result(
      "The frozen " + OUTCOME_NAMES[code] + " probability for " + labels(data).both + " is " +
        probWords(Number(probs[code])) + ".",
      ["prediction.probs." + code]
    );
  }

  function answerAllProbabilities(data) {
    var probs = ((data && data.prediction) || {}).probs || {};
    var codes = ["H", "D", "A"].filter(function (c) {
      return c in probs;
    });
    if (!codes.length) return abstain(false);
    var parts = codes.map(function (c) {
      return OUTCOME_NAMES[c] + " " + probWords(Number(probs[c]));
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
    if (!l.label.replace(/^[ vs]+|[ vs]+$/g, "") || !l.id) return abstain(false);
    var kickoff = String(((data && data.fixture) || {}).kickoff || "");
    var suffix = kickoff ? " Kickoff is " + kickoff + "." : "";
    return result(
      "This report covers " + l.label + ", fixture " + l.id + "." + suffix,
      ["fixture.home", "fixture.away", "fixture.fixture_id"]
    );
  }

  function answerProvenance(data, slipMode) {
    var run = (data && data.run) || {};
    var asOf = String(run.as_of == null ? "" : run.as_of);
    var snap = String(run.snapshot_hash == null ? "" : run.snapshot_hash);
    if (!asOf || !snap) return abstain(Boolean(slipMode));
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
    if (size == null || !id) return abstain(false);
    return result(
      size + " completed fixtures were used. The prediction ID is " + id + ".",
      ["prediction.history_size", "prediction.prediction_id"]
    );
  }

  function answerSchedule(data) {
    var s = data && data.schedule;
    if (!s || typeof s !== "object") return abstain(false);
    var revision = s.revision;
    var status = String(s.status == null ? "" : s.status);
    if (revision == null || !status) return abstain(false);
    var later = Array.isArray(s.later_revisions) ? s.later_revisions : [];
    var cites = ["schedule.revision"];
    var extra = "";
    if (later.length > 0) {
      var noun = later.length === 1 ? "revision" : "revisions";
      extra =
        " " +
        later.length +
        " later schedule " +
        noun +
        " arrived after the cutoff and did not alter this prediction.";
      cites.push("schedule.later_revisions");
    }
    return result(
      "This prediction is linked to schedule revision " + revision + " (status: " + status + ")." + extra,
      cites
    );
  }

  function answerMode(data, slipMode) {
    var run = (data && data.run) || {};
    var mode = String(run.mode == null ? "" : run.mode);
    if (!mode) return abstain(Boolean(slipMode));
    var label = run.replay
      ? "a synthetic replay (treat it as a demonstration only)"
      : "a pre-kickoff run";
    return result("The stored run mode is " + mode + "; it is " + label + ".", [
      "run.mode",
      "run.replay",
    ]);
  }

  function itemLabel(item) {
    var home = String(item.home == null ? "" : item.home);
    var away = String(item.away == null ? "" : item.away);
    var fid = String(item.fixture_id == null ? "" : item.fixture_id);
    return home + " vs " + away + " (" + fid + ")";
  }

  function matchSlipFixture(text, fixtures) {
    var words = text.split(" ");
    for (var i = 0; i < fixtures.length; i += 1) {
      var item = fixtures[i];
      var fid = String(item.fixture_id == null ? "" : item.fixture_id).toLowerCase();
      var home = String(item.home == null ? "" : item.home).toLowerCase();
      var away = String(item.away == null ? "" : item.away).toLowerCase();
      if (fid && text.indexOf(fid) !== -1) return item;
      if (home && words.indexOf(home) !== -1) return item;
      if (away && words.indexOf(away) !== -1) return item;
    }
    return null;
  }

  function outcomeForFixture(text, fixture) {
    var direct = outcomeFor(text);
    if (direct) return direct;
    var words = text.split(" ");
    if (words.indexOf("win") === -1) return null;
    var home = String(fixture.home == null ? "" : fixture.home).toLowerCase();
    var away = String(fixture.away == null ? "" : fixture.away).toLowerCase();
    var homeHit = Boolean(home) && words.indexOf(home) !== -1;
    var awayHit = Boolean(away) && words.indexOf(away) !== -1;
    if (homeHit && !awayHit) return "H";
    if (awayHit && !homeHit) return "A";
    return null;
  }

  function answerSlipJointProbability(data) {
    var replay = data && data.replay_report;
    if (!replay || typeof replay !== "object") return abstain(true);
    var slip = replay.slip;
    if (!slip || typeof slip !== "object") return abstain(true);
    var status = String(slip.joint_probability_status == null ? "" : slip.joint_probability_status);
    if (!status) return abstain(true);
    if (status === "single_marginal" && slip.joint_probability != null) {
      return result(
        "Single-leg marginal win probability for the frozen slip is " +
          probWords(Number(slip.joint_probability)) +
          ".",
        ["replay_report.slip.joint_probability_status"]
      );
    }
    var bounds = slip.joint_probability_bounds;
    var boundsNote = "";
    if (Array.isArray(bounds) && bounds.length === 2) {
      boundsNote =
        " Model-free Frechet bounds are " +
        probWords(Number(bounds[0])) +
        " to " +
        probWords(Number(bounds[1])) +
        ".";
    }
    return result(
      "Combined win probability is not estimable without a dependence model; " +
        "marginal probabilities are not multiplied." +
        boundsNote,
      ["replay_report.slip.joint_probability_status"]
    );
  }

  function answerSlipSettlement(text, data) {
    var replay = data && data.replay_report;
    if (!replay || typeof replay !== "object") return abstain(true);
    var slip = replay.slip;
    var cur = replay.current_settlement;
    if (!slip || typeof slip !== "object" || !cur || typeof cur !== "object") {
      return abstain(true);
    }
    var slipId = String(slip.slip_id == null ? "" : slip.slip_id);
    var status = String(cur.status == null ? "" : cur.status);
    if (!slipId || !status) return abstain(true);

    if (text.indexOf("void") !== -1) {
      var legs = Array.isArray(cur.legs) ? cur.legs : [];
      var voidLegs = legs.filter(function (leg) {
        return leg && typeof leg === "object" && leg.status === "void";
      });
      if (!voidLegs.length) {
        return result(
          "No leg is void in the current settlement (status: " + status + ").",
          ["replay_report.current_settlement.status"]
        );
      }
      var notes = [];
      var cites = ["replay_report.current_settlement.status"];
      voidLegs.forEach(function (leg) {
        var fid = String(leg.fixture_id == null ? "" : leg.fixture_id);
        var reason = String(leg.void_reason || "voided under market rule");
        notes.push(fid + ": " + reason);
        if (fid) cites.push("replay_report.legs." + fid);
      });
      var settledVoidQ = String(cur.settled_quote_display || "not shown");
      return result(
        "Void leg record (" + status + ", settled quote " + settledVoidQ + "): " + notes.join("; ") + ".",
        cites
      );
    }

    var origQ = String(slip.combined_quote_display || "not shown");
    var settledQ = String(cur.settled_quote_display || "not shown");
    var history = Array.isArray(replay.settlement_history) ? replay.settlement_history : [];
    var revCount = history.length;
    return result(
      "Frozen slip " +
        slipId +
        " is " +
        status +
        " (original combined quote " +
        origQ +
        ", settled quote " +
        settledQ +
        ", " +
        revCount +
        " settlement revisions recorded).",
      [
        "replay_report.slip.slip_id",
        "replay_report.current_settlement.status",
        "replay_report.slip.combined_quote_display",
        "replay_report.current_settlement.settled_quote_display",
      ]
    );
  }

  function answerSlipQuotes(text, data, fixtures) {
    var target = matchSlipFixture(text, fixtures);
    var selected = target ? [target] : fixtures.slice();
    if (!selected.length) return abstain(true);
    var segments = [];
    var cites = [];
    selected.forEach(function (item) {
      var fid = String(item.fixture_id == null ? "" : item.fixture_id);
      var quotes = item.quotes;
      if (!fid || !quotes || typeof quotes !== "object") return;
      var qParts = [];
      ["H", "D", "A"].forEach(function (code) {
        if (code in quotes) {
          var qObj = quotes[code];
          var val =
            qObj && typeof qObj === "object" && qObj.decimal_quote != null
              ? String(qObj.decimal_quote)
              : "missing quote";
          qParts.push(OUTCOME_NAMES[code] + " " + val);
          cites.push("fixtures." + fid + ".quotes." + code);
        }
      });
      if (qParts.length) {
        segments.push(itemLabel(item) + ": " + qParts.join(", "));
      }
    });
    if (!segments.length) return abstain(true);
    var meta = (data && data.quote_meta) || {};
    var source = meta && typeof meta === "object" ? String(meta.source || "") : "";
    var sourceNote = source ? " Source: " + source + "." : "";
    if (source) cites.push("quote_meta.source");
    return result("Synthetic sample decimal quotes: " + segments.join("; ") + "." + sourceNote, cites);
  }

  function answerSlipProbabilities(text, fixtures) {
    var target = matchSlipFixture(text, fixtures);
    if (target) {
      var fid = String(target.fixture_id == null ? "" : target.fixture_id);
      var probs = target.probs;
      if (!fid || !probs || typeof probs !== "object") return abstain(true);
      var code = outcomeForFixture(text, target);
      if (code) {
        if (!(code in probs)) return abstain(true);
        return result(
          "The frozen " +
            OUTCOME_NAMES[code] +
            " probability for " +
            itemLabel(target) +
            " is " +
            probWords(Number(probs[code])) +
            ".",
          ["fixtures." + fid + ".probs." + code]
        );
      }
      var codes = ["H", "D", "A"].filter(function (c) {
        return c in probs;
      });
      if (!codes.length) return abstain(true);
      var parts = codes.map(function (c) {
        return OUTCOME_NAMES[c] + " " + probWords(Number(probs[c]));
      });
      return result(
        "Frozen probabilities for " + itemLabel(target) + ": " + parts.join(", ") + ".",
        codes.map(function (c) {
          return "fixtures." + fid + ".probs." + c;
        })
      );
    }

    var allCode = outcomeFor(text);
    var segments = [];
    var cites = [];
    fixtures.forEach(function (item) {
      var itemFid = String(item.fixture_id == null ? "" : item.fixture_id);
      var itemProbs = item.probs;
      if (!itemFid || !itemProbs || typeof itemProbs !== "object") return;
      if (allCode) {
        if (allCode in itemProbs) {
          segments.push(
            itemLabel(item) + " " + OUTCOME_NAMES[allCode] + " " + probWords(Number(itemProbs[allCode]))
          );
          cites.push("fixtures." + itemFid + ".probs." + allCode);
        }
      } else {
        var pCodes = ["H", "D", "A"].filter(function (c) {
          return c in itemProbs;
        });
        if (pCodes.length) {
          var pParts = pCodes.map(function (c) {
            return OUTCOME_NAMES[c] + " " + probWords(Number(itemProbs[c]));
          });
          segments.push(itemLabel(item) + ": " + pParts.join(", "));
          pCodes.forEach(function (c) {
            cites.push("fixtures." + itemFid + ".probs." + c);
          });
        }
      }
    });
    if (!segments.length) return abstain(true);
    return result("Frozen probabilities: " + segments.join("; ") + ".", cites);
  }

  function answerSlipHistory(text, fixtures) {
    var target = matchSlipFixture(text, fixtures);
    var selected = target ? [target] : fixtures.slice();
    var segments = [];
    var cites = [];
    selected.forEach(function (item) {
      var fid = String(item.fixture_id == null ? "" : item.fixture_id);
      var size = item.history_size;
      var pid = String(item.prediction_id == null ? "" : item.prediction_id);
      if (!fid || size == null || !pid) return;
      segments.push(itemLabel(item) + ": " + size + " completed fixtures (prediction " + pid + ")");
      cites.push("fixtures." + fid + ".history_size");
      cites.push("fixtures." + fid + ".prediction_id");
    });
    if (!segments.length) return abstain(true);
    return result("History used at the cutoff: " + segments.join("; ") + ".", cites);
  }

  function answerSlipSchedule(text, fixtures) {
    var target = matchSlipFixture(text, fixtures);
    var selected = target ? [target] : fixtures.slice();
    var segments = [];
    var cites = [];
    selected.forEach(function (item) {
      var fid = String(item.fixture_id == null ? "" : item.fixture_id);
      var rev = item.schedule_revision;
      if (!fid || rev == null) return;
      segments.push(itemLabel(item) + ": schedule revision " + rev);
      cites.push("fixtures." + fid + ".schedule_revision");
    });
    if (!segments.length) return abstain(true);
    return result("Linked schedule revisions: " + segments.join("; ") + ".", cites);
  }

  function answerSlipFixtures(fixtures) {
    var segments = [];
    var cites = [];
    fixtures.forEach(function (item) {
      var fid = String(item.fixture_id == null ? "" : item.fixture_id);
      var home = String(item.home == null ? "" : item.home);
      var away = String(item.away == null ? "" : item.away);
      if (!fid || !home || !away) return;
      var kickoff = String(item.kickoff == null ? "" : item.kickoff);
      var suffix = kickoff ? " (kickoff " + kickoff + ")" : "";
      segments.push(home + " vs " + away + " [" + fid + "]" + suffix);
      cites.push("fixtures." + fid);
    });
    if (!segments.length) return abstain(true);
    return result("This slip report covers: " + segments.join("; ") + ".", cites);
  }

  function answerSlipReport(text, data) {
    var raw = (data && data.fixtures) || [];
    var fixtures = raw.filter(function (f) {
      return f && typeof f === "object";
    });
    if (!fixtures.length) return abstain(true);

    if (text.indexOf("who will win") !== -1) {
      var known = false;
      for (var i = 0; i < fixtures.length; i += 1) {
        var h = String(fixtures[i].home == null ? "" : fixtures[i].home).toLowerCase();
        var a = String(fixtures[i].away == null ? "" : fixtures[i].away).toLowerCase();
        if ((h && text.indexOf(h) !== -1) || (a && text.indexOf(a) !== -1)) {
          known = true;
          break;
        }
      }
      if (!known) return abstain(true);
    }

    if (asksJointProbability(text)) return answerSlipJointProbability(data);
    if (asksSlipSettlement(text)) return answerSlipSettlement(text, data);
    if (asksQuotes(text)) return answerSlipQuotes(text, data, fixtures);
    if (asksProbability(text)) return answerSlipProbabilities(text, fixtures);
    if (asksHistory(text)) return answerSlipHistory(text, fixtures);
    if (asksSchedule(text)) return answerSlipSchedule(text, fixtures);
    if (asksMode(text)) return answerMode(data, true);
    if (asksProvenance(text)) return answerProvenance(data, true);
    if (asksFixture(text)) return answerSlipFixtures(fixtures);
    return abstain(true);
  }

  function answer(question, data) {
    var isSlip = Boolean(data && Array.isArray(data.fixtures));
    var text = normalise(question);
    if (!text) return abstain(isSlip);

    if (isSlip) return answerSlipReport(text, data);

    var f = (data && data.fixture) || {};
    var home = String(f.home == null ? "" : f.home).toLowerCase();
    var away = String(f.away == null ? "" : f.away).toLowerCase();
    if (text.indexOf("who will win") !== -1 && text.indexOf(home) === -1 && text.indexOf(away) === -1) {
      return abstain(false);
    }

    if (asksProbability(text)) {
      return outcomeFor(text) ? answerProbability(text, data) : answerAllProbabilities(data);
    }
    if (asksHistory(text)) return answerHistory(data);
    if (asksSchedule(text)) return answerSchedule(data);
    if (asksMode(text)) return answerMode(data, false);
    if (asksProvenance(text)) return answerProvenance(data, false);
    if (asksFixture(text)) return answerFixture(data);
    return abstain(false);
  }

  function suggestedQuestions(data) {
    if (data && Array.isArray(data.fixtures)) {
      var fourth =
        data.replay_report && typeof data.replay_report === "object"
          ? "What is the slip settlement status?"
          : "Which fixtures are in this report?";
      return [
        "What are the frozen probabilities?",
        "What are the synthetic quotes?",
        "What is the cutoff and snapshot hash?",
        fourth,
      ];
    }
    return [
      "What are the frozen probabilities?",
      "What is the cutoff and snapshot hash?",
      "Which fixture is this?",
      "How many matches are in the history?",
    ];
  }

  function renderCitations(container, res) {
    if (!container) return;
    while (container.firstChild) container.removeChild(container.firstChild);
    var links = (res && Array.isArray(res.citation_links) && res.citation_links) || [];
    if (!links.length) {
      container.hidden = true;
      return;
    }
    container.hidden = false;
    var prefix = container.ownerDocument.createElement("span");
    prefix.className = "cite-label";
    prefix.textContent = "Sources: ";
    container.appendChild(prefix);

    links.forEach(function (item, idx) {
      if (idx > 0) {
        container.appendChild(container.ownerDocument.createTextNode(", "));
      }
      var anchor = container.ownerDocument.createElement("a");
      anchor.className = "cite-link";
      anchor.href = item.href;
      var code = container.ownerDocument.createElement("code");
      code.textContent = item.field;
      anchor.appendChild(code);
      anchor.addEventListener("click", function () {
        var targetId = String(item.href || "").replace(/^#/, "");
        var targetEl = targetId ? container.ownerDocument.getElementById(targetId) : null;
        if (targetEl) {
          if (!targetEl.hasAttribute("tabindex")) {
            targetEl.setAttribute("tabindex", "-1");
          }
          setTimeout(function () {
            try {
              targetEl.focus({ preventScroll: true });
            } catch (_err) {
              targetEl.focus();
            }
          }, 0);
        }
      });
      container.appendChild(anchor);
    });
  }

  function mount(options) {
    var doc = (options && options.document) || (typeof document !== "undefined" ? document : null);
    if (!doc) return;
    var dataNode = doc.getElementById((options && options.dataScriptId) || "report-data");
    var form = doc.getElementById((options && options.formId) || "ask-form");
    var input = doc.getElementById((options && options.inputId) || "ask-input");
    var out = doc.getElementById((options && options.outputId) || "ask-answer");
    var textNode = doc.getElementById((options && options.answerId) || "ask-text");
    var citesNode = doc.getElementById((options && options.citationsId) || "ask-cites");
    if (!dataNode || !form || !input || !out || !textNode || !citesNode) return;

    var data = JSON.parse(dataNode.textContent);
    function run(q) {
      var res = answer(q, data);
      out.hidden = false;
      out.dataset.abstain = res.abstain ? "true" : "false";
      if (out.classList) {
        out.classList.toggle("abstain", Boolean(res.abstain));
      }
      textNode.textContent = res.answer;
      renderCitations(citesNode, res);
    }

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      run(input.value);
    });

    var chips = doc.querySelectorAll((options && options.chipSelector) || ".chip, [data-question]");
    Array.prototype.forEach.call(chips, function (btn) {
      btn.addEventListener("click", function () {
        var q = btn.getAttribute("data-question") || btn.textContent || "";
        input.value = q;
        run(q);
      });
    });
  }

  var api = {
    answer: answer,
    abstainText: ABSTAIN_TEXT,
    slipAbstainText: SLIP_ABSTAIN_TEXT,
    citationAnchor: citationAnchor,
    suggestedQuestions: suggestedQuestions,
    renderCitations: renderCitations,
    mount: mount,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.CourtPitchAssistant = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
