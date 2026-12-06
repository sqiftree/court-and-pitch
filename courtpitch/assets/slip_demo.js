(function () {
  "use strict";

  function parseExactDecimal(text) {
    if (text === null || text === undefined) return null;
    const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(String(text).trim());
    if (!match) return null;
    const whole = match[2] || "";
    const frac = match[3] || "";
    if (whole === "" && frac === "") return null;
    const sign = match[1] === "-" ? -1n : 1n;
    return { units: sign * BigInt((whole || "0") + frac), scale: BigInt(frac.length) };
  }

  function computeCombinedQuote(selectedLegs) {
    if (selectedLegs.length === 0) return { value: null, missing: [] };
    const missing = [];
    let units = 1n;
    let scale = 0n;
    for (const leg of selectedLegs) {
      const quote = leg.quote || null;
      const exact =
        quote && quote.decimal_quote_exact !== undefined && quote.decimal_quote_exact !== null
          ? quote.decimal_quote_exact
          : (quote ? quote.decimal_quote : null);
      const parsed = parseExactDecimal(exact);
      if (parsed === null) {
        missing.push(leg.fixture_id);
      } else {
        units *= parsed.units;
        scale += parsed.scale;
      }
    }
    if (missing.length > 0) return { value: null, missing };
    // Multiply the exact stored quotes, then round half up once to 2 decimals.
    const divisor = 10n ** scale;
    const cents = (units * 200n + divisor) / (2n * divisor);
    const whole = cents / 100n;
    const rem = cents % 100n;
    return { value: whole.toString() + "." + rem.toString().padStart(2, "0"), missing: [] };
  }

  // Node harnesses require this script directly to test the shipped arithmetic.
  if (typeof module === "object" && module && module.exports) {
    module.exports = { computeCombinedQuote: computeCombinedQuote };
    return;
  }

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

  function pickLabel(fixture, outcome) {
    if (outcome === "H") return fixture.home + " win";
    if (outcome === "D") return "Draw";
    return fixture.away + " win";
  }

  function formatPct(value) {
    return (value * 100).toFixed(2) + "%";
  }

  function updateButtons() {
    const selectedMap = new Map(legs.map((leg) => [leg.fixture_id, leg.outcome]));
    document.querySelectorAll(".pick-btn").forEach((btn) => {
      const fid = btn.getAttribute("data-fixture-id");
      const out = btn.getAttribute("data-outcome");
      const pressed = selectedMap.get(fid) === out;
      btn.setAttribute("aria-pressed", pressed ? "true" : "false");
      const fixture = fixturesById.get(fid);
      if (fixture && fixture.quotes && fixture.quotes[out]) {
        const qEl = btn.querySelector(".pick-quote");
        if (qEl) {
          qEl.textContent = fixture.quotes[out].decimal_quote || "No quote";
        }
      }
    });
  }

  function renderSlip() {
    updateButtons();
    const count = legs.length;
    countEl.textContent = String(count);

    if (pendingDrift.length > 0 && count > 0) {
      driftBanner.hidden = false;
      driftDetails.textContent = pendingDrift
        .map((c) => c.fixture_id + " (" + c.outcome + "): " + c.oldQuote + " -> " + c.newQuote)
        .join("; ");
    } else {
      driftBanner.hidden = true;
      driftDetails.textContent = "";
    }

    if (count === 0) {
      typeEl.textContent = "Empty";
      containerEl.innerHTML =
        '<div class="slip-empty">No selections yet. Pick one fixture for a single or two fixtures for an accumulator.</div>';
      reviewEl.hidden = true;
      return;
    }

    typeEl.textContent = count === 1 ? "Single" : "Accumulator";
    const list = document.createElement("ul");
    list.className = "leg-list";

    for (const leg of legs) {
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
      removeBtn.addEventListener("click", function () {
        removeLeg(leg.fixture_id);
      });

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
    }

    containerEl.innerHTML = "";
    containerEl.appendChild(list);

    const quoteSummary = computeCombinedQuote(legs);
    if (quoteSummary.value !== null) {
      combinedQuoteEl.textContent = quoteSummary.value;
      quoteNoteEl.textContent =
        "Product of synthetic sample decimal quotes, not a model probability.";
    } else {
      combinedQuoteEl.textContent = "Not shown";
      quoteNoteEl.textContent =
        "Combined quote omitted because a quote is missing for: " +
        quoteSummary.missing.join(", ") +
        ".";
    }

    if (count === 1) {
      jointProbEl.textContent = formatPct(legs[0].model_probability);
      jointProbNoteEl.textContent =
        "Single-leg model probability from the frozen forecast.";
    } else {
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
    }

    if (pendingDrift.length > 0) {
      freezeCmdNote.textContent =
        "Review invalidated by draft quote change. Acknowledge the change above before freezing offline.";
      freezeCmdBox.textContent = "Freeze blocked until quote change is acknowledged.";
    } else {
      const pickFlags = legs.map((l) => "--pick " + l.fixture_id + "=" + l.outcome).join(" ");
      freezeCmdNote.textContent =
        "Static HTML is read-only and does not write to SQLite. Run offline to freeze this reviewed draft:";
      freezeCmdBox.textContent =
        "python3 run_slip.py freeze --db /tmp/slips.sqlite " + pickFlags + " --json";
    }

    reviewEl.hidden = false;
  }

  function selectOutcome(fixtureId, outcome) {
    const fixture = fixturesById.get(fixtureId);
    if (!fixture) return;
    const nextLeg = {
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
    };

    const existingIndex = legs.findIndex((item) => item.fixture_id === fixtureId);
    if (existingIndex !== -1) {
      if (legs[existingIndex].outcome === outcome) {
        statusEl.textContent =
          nextLeg.pick_label + " is already on the slip (no duplicate added).";
        renderSlip();
        return;
      }
      legs[existingIndex] = nextLeg;
      pendingDrift = [];
      statusEl.textContent =
        "Replaced selection for " + fixture.home + " vs " + fixture.away + " with " + nextLeg.pick_label + ".";
      renderSlip();
      return;
    }

    legs.push(nextLeg);
    pendingDrift = [];
    statusEl.textContent = "Added " + nextLeg.pick_label + " (" + fixture.fixture_id + ") to the slip.";
    renderSlip();
  }

  function removeLeg(fixtureId) {
    const idx = legs.findIndex((item) => item.fixture_id === fixtureId);
    if (idx === -1) return;
    const removed = legs.splice(idx, 1)[0];
    pendingDrift = pendingDrift.filter((c) => c.fixture_id !== fixtureId);
    statusEl.textContent = "Removed " + removed.home + " vs " + removed.away + " from the slip.";
    renderSlip();
  }

  document.querySelectorAll(".pick-btn").forEach((btn) => {
    btn.addEventListener("click", function () {
      selectOutcome(
        btn.getAttribute("data-fixture-id"),
        btn.getAttribute("data-outcome")
      );
    });
  });

  if (clearBtn) {
    clearBtn.addEventListener("click", function () {
      legs.length = 0;
      pendingDrift = [];
      statusEl.textContent = "Cleared all selections from the slip.";
      renderSlip();
    });
  }

  if (driftBtn) {
    driftBtn.addEventListener("click", function () {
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
        {
          fixture_id: targetLeg.fixture_id,
          outcome: targetLeg.outcome,
          oldQuote: oldVal,
          newQuote: nextVal,
        },
      ];
      statusEl.textContent =
        "Draft quote changed (" + oldVal + " -> " + nextVal + "). Acknowledge before freezing; any frozen slip remains unchanged.";
      renderSlip();
    });
  }

  if (ackDriftBtn) {
    ackDriftBtn.addEventListener("click", function () {
      pendingDrift = [];
      statusEl.textContent = "Draft quote change acknowledged. Slip is reviewed and ready to freeze offline.";
      renderSlip();
    });
  }

  // Interactive revision switcher for the read-only frozen replay section.
  if (payload.replay_report && Array.isArray(payload.replay_report.settlement_history)) {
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

    function badgeClass(status) {
      if (status === "won") return "pill status-won";
      if (status === "lost") return "pill status-lost";
      if (status === "void") return "pill status-void";
      return "pill warn";
    }

    function showRevision(verStr) {
      const rev = historyByVer.get(verStr);
      if (!rev) return;
      document.querySelectorAll(".rev-btn").forEach((b) => {
        b.setAttribute("aria-pressed", b.getAttribute("data-settlement-version") === verStr ? "true" : "false");
      });
      if (statusBadge) {
        statusBadge.textContent = rev.status;
        statusBadge.className = badgeClass(rev.status);
      }
      if (settledQuoteEl) {
        settledQuoteEl.textContent = rev.settled_quote_display || "Not shown";
      }
      if (revLabelEl) {
        revLabelEl.textContent = "Rev " + verStr;
      }
      if (legsListEl) {
        legsListEl.innerHTML = "";
        for (const sleg of rev.legs) {
          const fleg = frozenLegsById.get(sleg.fixture_id);
          const li = document.createElement("li");
          li.className = "leg-item";
          const legSlug = String(sleg.fixture_id || "")
            .replace(/[^A-Za-z0-9_-]+/g, "-")
            .replace(/^-+|-+$/g, "");
          if (legSlug) {
            li.id = "evidence-replay_report-legs-" + legSlug;
          }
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
          if (sleg.result_version !== null && sleg.result_version !== undefined) {
            let rText = "Result v" + sleg.result_version;
            if (sleg.supersedes_version !== null && sleg.supersedes_version !== undefined) {
              rText += " (supersedes v" + sleg.supersedes_version + ")";
            }
            details.push(rText);
          }
          if (sleg.actual_outcome) details.push("Actual: " + sleg.actual_outcome);
          if (sleg.void_reason) details.push("Void reason: " + sleg.void_reason);
          if (sleg.note) details.push("Note: " + sleg.note);
          if (details.length > 0) {
            const p = document.createElement("p");
            p.className = "leg-detail";
            p.textContent = details.join(" | ");
            li.appendChild(p);
          }

          legsListEl.appendChild(li);
        }
      }
    }

    document.querySelectorAll(".rev-btn").forEach((btn) => {
      btn.addEventListener("click", function () {
        showRevision(btn.getAttribute("data-settlement-version"));
      });
    });
  }

  renderSlip();
  if (typeof window !== "undefined" && window.CourtPitchAssistant && typeof window.CourtPitchAssistant.mount === "function") {
    window.CourtPitchAssistant.mount({
      dataScriptId: "slip-data",
      formId: "ask-form",
      inputId: "ask-input",
      outputId: "ask-answer",
      answerId: "ask-text",
      citationsId: "ask-cites",
      chipSelector: "#ask-chips .chip",
    });
  }
})();
