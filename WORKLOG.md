# Worklog

## 2026-12-18: M3 rotation scaffold with minutes and overtime constraints

- Added `courtpitch/nba/rotation.py` for M3: `allocate_regulation` pins each team to 240 minutes with deterministic largest-remainder rounding, `allocate_overtime` uses its own 5-minute-per-period pool instead of taking from the 240, and `with_substitution` exchanges two players' minutes without changing the total.
- Absences: a `confirmed_out` player gets zero minutes and exactly one unused replacement; a second absence cannot reuse that replacement, and a roster with no replacement left raises `RotationConstraintError`. `unknown` stays distinct from `confirmed_out` and keeps a non-zero chance of playing.
- Time gate: status timestamps, starting-lineup announcement and `observed_at` for actual minutes must be at or before the cutoff. Rows without a verified timestamp are rejected with `TemporalLeakageError`, so live-mode rows cannot slip into a prediction. `run_negative_controls()` checks seven malformed inputs and the demo fails if any is accepted.
- Inputs are synthetic. No real player data, no walk-forward evaluation, no accuracy claim yet; the role weights (32/18/8) are placeholders. Limits written in `docs/ROTATION.md`.
- Verification: `python3 -m unittest tests.test_nba_rotation` passed 23 tests; full `python3 -m unittest discover -s tests` passed 301 tests; `python3 run_nba_rotation.py` exits 0 and prints total 240 plus the separate overtime total of 25.

## 2026-12-16: refresh README screenshots, document the assistant and republish the preview

- The preview site was offline: `origin/preview` no longer existed and GitHub Pages was disabled, so `https://sqiftree.github.io/court-and-pitch/` returned 404. Rebuilt the match report from `main` (`d0d2984`), pushed it to `origin/preview` with `tools/publish_preview.py`, and enabled Pages on that branch. The live page now matches the local build byte for byte and includes the assistant and citation markup.
- README had no mention of the M5 read-only assistant and its screenshots predated the M5 slice. Added an "Ask the report a question" section linking `docs/ASSISTANT.md`, and retook all four report screenshots at the same sizes (1440x1000 desktop, 390x844 at 2x phone) plus a new `assistant-citations.png` showing an answered question with clickable sources.
- Verification: `python3 -m unittest discover -s tests` passed 273 tests; `tools/smoke_preview.py --dry-run` passed for both builders; live page returned 200 and contained the `cite-link` and assistant markup.

## 2026-12-14: correct the uniform RPS baseline in code docs

- `rps()` divided the squared cumulative errors by the two categories it compares, so a uniform forecast scores 5/18 = 0.2778, but the docstring and the 2026-12-12 entry here both claimed 0.3333. Ran the score on a uniform forecast to confirm 0.277778 for H and A and 0.111111 for D.
- Corrected the `rps()` docstring to state 5/18 and the division, and fixed the 2026-12-12 entry's "33.33% uniform baseline" to 27.78%. The demo score of 22.56% is unchanged and still below the uniform baseline.
- Also pushed the pending reliability validation commit into the `feat/metrics-rps-reliability` branch, so PR #20 carries the fix instead of leaving it on a side branch.
- Verification: `python3 -m unittest tests.test_evaluate` passed 24 tests; the demo value in `README.md` (0.22558413468267968) is produced by real scoring, only the prose baseline was wrong.

## 2026-12-13: validate reliability inputs

- Mes reused the scoring metrics' probability validation in `reliability_table` so malformed forecasts are rejected before binning. The docstring now matches the bin edges, including 1.0 in the final bin.
- Regression tests reproduced invalid inputs slipping through or raising the wrong error. After the fix, the Docker Compose suite reported 260 tests, 6 skipped, and no failures.

## 2026-12-12: ranked probability score and reliability table

- Mes added an ordered Ranked Probability Score (`rps`) over H/D/A to `courtpitch/evaluate.py`, alongside the existing log loss, Brier and accuracy. `Evaluation` now carries `rps`, and `run_baseline.py` prints it and includes it in the JSON output (22.56% on the synthetic demo, below the 27.78% uniform baseline).
- Mes added `reliability_table`, which bins each outcome's forecast probability into ten bins and reports mean probability, empirical rate and calibration gap per bin. Empty bins report `None` rather than 0, so an unpopulated bin cannot be mistaken for a calibrated one.
- This closes the `courtpitch/evaluate.py` row in the [build and test map](docs/RESEARCH.md) that reserved `rps` and `reliability_table`.
- Verification: full offline suite green (258 tests), including `test_rps_matches_hand_computed` and `test_reliability_bins_report_counts`. README sample JSON refreshed with the real `rps` value.

## 2026-12-11: sync docs branch and open PR

- Mes synced `docs/m2-paired-evaluation` with `origin/main` after the M2 feature was merged via PR #18, re-ran the full suite (OK) and opened a PR for this branch so Yashif can review the paired evaluation note.

## 2026-12-09: paired evaluation example

- Mes added a synthetic M2 example to `docs/PRD.md` separating coverage across eligible fixtures from the Brier comparison on shared predictions. The example defines what to report when there are no pairs. It does not change the model or report measured performance.
- Verification: all 231 offline tests passed, and both static report builders passed their loopback smoke checks.

## 2026-12-08: baseline smoothing validation

- Mes reproduced NaN and positive infinity slipping through the smoothing prior check. The baseline now rejects both before calculating probabilities. Regression test: `python3 -m unittest tests.test_baseline_prior`.

- Mes created the private repository and documented a proposed experiment on player information. No data had been imported and no backtest had been run.
- The project opened to the community with an MIT license, contribution guidelines and requirements for implementation and evaluation.
- Mes catalogued GitHub and Kaggle sources and tested an outcome-frequency baseline on the 2023/24 EPL season without uploading raw data.
- Mes prepared the M0 pull request with an offline CLI, synthetic fixtures, a model card and CI. [PR #1](https://github.com/sqiftree/court-and-pitch/pull/1) brought M0 into `main`.

## Upcoming forecasts and EPL evaluation

Work continued on `feat/upcoming-training` in [PR #2](https://github.com/sqiftree/court-and-pitch/pull/2).

- The [JSON CLI](docs/FORECAST.md) takes unscored upcoming matches, uses only results known at forecast time and freezes predictions in SQLite. The store reads the clock after acquiring the write lock. At the first kickoff, it rejects a real-data freeze and labels a synthetic freeze as a replay. See [forecast tests](tests/test_forecast.py).
- The [EPL experiment](docs/EPL_EXPERIMENT.md) compared 12 candidates using one, two or four seasons of history on the same validation matches. The four-season Poisson model had the lowest validation log loss in 2023/24. Across 380 held-out matches in 2024/25, its log loss was 1.038779 and its Brier score was 0.625362. The experiment did not replace the CLI baseline or test player effects.
- At the pre-merge checkpoint, 86 local tests passed, including kickoff boundary and synthetic replay checks.

## English edition

- Mes translated the project for English-speaking readers and contributors. The original results and data redistribution rules still apply.

## M1: fixture schedule history

- Mes added an offline SQLite importer and cutoff lookup for a single synthetic schedule feed. A postponement is a new revision, so looking up the original cutoff still returns the earlier kickoff. Identical revisions are safe to retry; conflicting records roll back the batch.
- Reproduce the postponement and rollback cases with `python3 -m unittest discover -s tests -p test_schedule.py -v`. The full suite (`python3 -m unittest discover -s tests`) passed all 89 tests.
- Observation times in these tests are synthetic inputs, not evidence of historical availability. The importer is not connected to the forecast CLI. At this checkpoint, a licensed source with verifiable timestamps and links from predictions to schedule revisions remained open M1 work.

## M1: link predictions to schedule revisions

- Mes connected the forecast CLI to the schedule ledger. With `--schedule`, a frozen prediction records the revision visible at its cutoff. Later announcements cannot change the stored link. Existing predictions remain unlinked.
- The full suite passed all 108 tests. In the offline CLI smoke test, both predictions linked to revision 1 even though the feed also contained a later postponement for the first fixture.
- A licensed source with verifiable observation times is still needed before making claims about real historical schedules.
- Review follow-up: Mes added regression tests for rejecting synthetic schedule links in real mode and retrying a corrected feed after a failed freeze. Schedule import and freeze now commit together. All 110 tests passed.

## M1: synthetic match report

- Mes built `build_demo.py`. It calls `run_forecast.py`, reads the frozen prediction back from SQLite through the same snapshot hash and refuses to render when the CLI output and the stored row disagree. The page shows one fixture with home, draw and away probabilities, the cutoff, snapshot hash, prediction ID and linked schedule revision.
- The report labels the run as a synthetic replay and states that it is not an on-time forecast. History observed after the cutoff is listed as excluded, and the later postponed revision is shown as not linked.
- Writing is atomic and conservative: the builder refuses an output directory that holds anything other than `index.html`, and it keeps the frozen database separate from the published page.
- The full suite passed all 123 tests, including 13 builder tests that compare the page against an independent forecast run. Browser checks at 1440x1000 and 390x844 found no horizontal overflow; screenshots are in `docs/screenshots/`.
- Provenance was checked against the frozen database kept with `--audit-db`: probabilities 0.375, 0.25, 0.375; prediction `c3a02b97...`; snapshot `0b91a65d...`; cutoff 2025-09-01T05:00:00+00:00; schedule revision 1; the page, CLI payload and SQLite row agreed on every field.
- [PR #6](https://github.com/sqiftree/court-and-pitch/pull/6) is open for review with the offline CI check passing. No deployment was added and nothing was merged.

## Preview deployment path

- Mes added a guarded path from a built page to a public preview URL without exposing repository contents. `courtpitch.deploy` collects a build directory by allowlist, refuses stores, sidecars, data, notes and credentials even when named explicitly, and fails the build on secret-like text. `tools/publish_preview.py` turns that listing into a commit built from a temporary index and pushes it to a disposable `preview` branch only with `--confirm`; each publication chains onto the previous preview commit.
- `tools/smoke_preview.py` builds into a temporary directory, applies the allowlist, serves the result on `127.0.0.1` and requests every file. `tools/rollback_preview.py` moves the branch back to a named or previous commit, or deletes it, after revalidating the target tree against the same allowlist.
- The full suite passed all 148 tests (`python3 -m unittest discover -s tests`), including publication lineage, concurrent push rejection, rollback from a fresh clone, refusal of `main`, refusal of commits without `index.html`, and refusal of a commit carrying an SQLite store.
- The smoke path was checked against the real match-report builder from `feat/synthetic-match-report`, run from a scratch copy so that worktree was untouched: `built 1 file; artifact allowlist and loopback smoke passed`, one 17 KB `index.html` with no external requests. A publication dry run against that build prepared one file for `origin/preview` and pushed nothing.
- GitHub Pages serves [the public demo](https://sqiftree.github.io/court-and-pitch/) from `preview` commit `0a688b5`. Its only file is `index.html`; the public response matched the built file byte for byte. The browser showed Alpha vs Gamma, synthetic replay, H/D/A of 37.50%/25.00%/37.50%, and schedule revision 1. The page fit a 390 px viewport without horizontal overflow. See the [deployment guide](docs/DEPLOY.md) for rollback.
- The page is a synthetic replay of one match. A public URL does not make it a live forecast, a verified historical performance or a track record, and the licensed single-league source with verifiable observation times remains open M1 work.

## Parlay slip requirements

- Specified a mobile synthetic accumulator from selection through settlement. Quoted odds and joint model probability are separate. This changes the M4 requirements, not the deployed demo. The integrated report and deployment branches passed all 161 offline tests.

## M4: synthetic two-fixture 1X2 parlay slip

- Mes added `courtpitch/parlay.py`, `data/synthetic_quotes.json` and `build_slip_demo.py` for the first M4 vertical slice (Build and Review across two distinct synthetic pre-match 1X2 fixtures: `SYN-UP-U1` Alpha vs Gamma and `SYN-UP-U2` Beta vs Delta).
- Selections carry frozen forecast probabilities separately from synthetic sample decimal quotes (`source`, `observed_at` in UTC, `market_rule`, `synthetic: true`). Double-tapping the same outcome is idempotent, selecting another 1X2 outcome on the same fixture replaces the leg in place, and removing legs updates the count, single/accumulator state and combined quote.
- Offline acceptance example verified by tests: Alpha win (`2.00`) and Delta win (`1.50`) produce combined synthetic decimal quote `3.00`, while combined win probability stays `not_estimable` with Frechet bounds `[0.0, 0.375]` (no independence assumption). If any leg has a missing quote, the selection stays visible and the combined quote is omitted.
- Freeze and settlement slices remain separate future work; no staking, payout, bet placement or live odds exist.
- Verification: `python3 -m unittest discover -s tests` passed all 177 offline tests (including 16 new parlay and slip builder tests, plus `tools/smoke_preview.py --builder build_slip_demo.py --dry-run` allowlist and loopback HTTP 200 check). Interactive desktop/mobile browser click-through was not run in this headless session because neither Chrome DevTools MCP nor a local Chromium/Node runtime was available; run `python3 tools/smoke_preview.py --builder build_slip_demo.py` locally to inspect the mobile/desktop UI.

## M4: exact quote arithmetic in the parlay slip

- The page multiplied the two-decimal display strings, so a stored quote such as `1.235` was shown as `1.24` and also multiplied as `1.24`. Two such legs produced `1.54` in the browser while the Python review, which multiplies the stored quotes and rounds once, reported `1.53`.
- Quote payloads now carry `decimal_quote_exact` (the stored value as a plain decimal string) beside the unchanged two-decimal `decimal_quote` display string. The client parses both legs' exact strings into BigInt units and scales, multiplies them and rounds half up once to two decimals, so display rounding no longer feeds the combined quote. A missing quote still omits the combined quote.
- Regression coverage in `tests/test_slip_quote_parity.py` extracts the inline script that ships in `index.html` and runs it under Node.js against every H/D/A two-leg combination for the sample quotes and for a fixture set with three-decimal quotes, comparing each result with `ParlaySlip.review()`. It also pins the `1.24` display against the `1.235` exact value, the `1.53` combined quote for `1.235 x 1.235`, and the missing-quote branch. The suite skips the client cases only when Node.js is absent.
- Verification: `python3 -m unittest discover -s tests` passed all 184 offline tests. Nothing was committed or pushed.

## M4: freeze, settle, correct and replay slip lifecycle

- Worked on branch `feat/m4-slip-lifecycle` starting from PR #9 tip `23afbe3` (baseline: 184 tests ran, 180 passed, 4 skipped because Linux `node` is absent from PATH).
- **Gate A (freeze):** extended `courtpitch/parlay.py` with `quote_version`, `DEFAULT_RULE_VERSION` (`m4-sandbox-1x2-v1`), `QuoteChange`/`DraftQuoteDriftError`, explicit review tracking (`mark_reviewed`, `refresh_quotes`, `acknowledge_quote_changes`), and immutable `FrozenSlip`/`FrozenSlipLeg` with SHA-256 `slip_id`. Added `courtpitch/slip_store.py` (`frozen_slips`, `frozen_slip_legs` with `BEFORE UPDATE`/`BEFORE DELETE` immutability triggers, transactional `BEGIN IMMEDIATE` rollback, explicit UTC cutoff/clock validation, replay labeling for retrospective reconstructions, and NULL preservation for missing quotes). Verified in `tests/test_slip_freeze.py`.
- **Gate B (settlement and corrections):** added pure storage-free domain module `courtpitch/settlement.py` (`MatchResultRevision`, `SettledLeg`, `SlipSettlement`, `settle_leg`, `settle_slip`) and append-only `result_revisions`/`settlement_revisions` tables with immutability triggers and `supersedes_version` links in `courtpitch/slip_store.py`. Verified loss-beats-pending, postponement-is-not-loss, all-void factor 1.00, exact `1.235` arithmetic rounded once at display, missing-quote non-invention, duplicate no-op, conflict rejection, and won-to-lost correction history with original picks and `3.00` quote intact in `tests/test_slip_settlement.py`.
- **Gate C (CLI and static replay report):** added `run_slip.py` (`freeze`, `record-result`, `settle`, `show`, `demo-lifecycle`), extended `build_slip_demo.py` with `--db`/`--slip-id`/`--settlement-version` replay rendering plus draft quote-drift simulation/acknowledgement, and added `docs/SLIP_LIFECYCLE.md`. Persistence happens offline in SQLite via `run_slip.py`; the static `index.html` is read-only and never writes to a database. Verified in `tests/test_slip_cli_and_report.py`.
- **Gate D verification:**
  - `python3 -m unittest discover -s tests -v`: 203 tests ran, 199 passed, 4 skipped (`tests/test_slip_quote_parity.py` Node.js client parity tests skipped because Linux `node` is not installed in this container).
  - `python3 run_baseline.py`: passed.
  - `python3 tools/smoke_preview.py --builder build_slip_demo.py --dry-run`: `built 1 file; artifact allowlist and loopback smoke passed`.
  - End-to-end replay check (`python3 run_slip.py demo-lifecycle --db /tmp/courtpitch-m4-verify/slips.sqlite --output-dir /tmp/courtpitch-m4-verify/site --json`): slip ID `800553ab143fa6d03e1c9d144e6a7ef540e8e917aa4a38e854d6822190fa9f9f`, cutoff `2025-09-01T05:00:00+00:00`, original quote `3.00`, rev 1 `pending` (`null`), rev 2 `won` (`2.00`), rev 3 `lost` (`null`). `courtpitch.deploy.collect` returned `['index.html']` (no SQLite files in output directory).
  - `git diff --check`: clean.
- **Unverified gates and open risks:** interactive desktop/mobile browser click-through and Node.js JS parity tests could not run in this container (Chrome DevTools MCP unavailable, Linux `node`/`chromium` absent, Windows `.exe` interop hangs). Both remain unverified until run on a host with Chrome and Node.js. Nothing was pushed, merged, or deployed.
- **Stretch queue completed:**
  - Stretch 1 (`ef4fdd7`): added `tests/test_slip_lifecycle_matrix.py` covering timezone-equivalent UTC cutoffs, rescheduling after cutoff, 4-step result correction chains (`postponed -> won -> lost -> void`), duplicate/conflicting revisions, missing quotes across process restarts, and historical replay immutability.
  - Stretch 2 (`dde1dbf`): split static CSS and JS out of `build_slip_demo.py` into `courtpitch/assets/slip_demo.css` and `courtpitch/assets/slip_demo.js` while keeping a single inlined offline `index.html` output and preserving the `module.exports = { computeCombinedQuote }` Node parity contract.
  - Final verification: `python3 -m unittest discover -s tests` ran 208 tests (204 passed, 4 skipped for Node.js), `python3 tools/smoke_preview.py --builder build_slip_demo.py --dry-run` passed, `python3 run_baseline.py` passed, end-to-end `run_slip.py demo-lifecycle` produced `['index.html']` under `courtpitch.deploy.collect`, and `git diff --check` was clean.
  - Next smallest step (Stretch 3 + browser/Node verification): on a machine with Node.js and a browser, run `python3 -m unittest tests.test_slip_quote_parity -v` to confirm all 4 skipped JS parity tests pass, exercise the desktop (1440x1000) and mobile (390x844) views on the built `demo-lifecycle` report (select/replace, draft quote-drift acknowledgement, revision switching, keyboard navigation, overflow), and capture a real mobile screenshot.

## M4: browser QA, empty-slip bar and replay timestamp clarity

- Ran the built `demo-lifecycle` replay page in headless Chromium at 1440x1000. Revision switching (rev 1, 2, 3), pick and replace, simulated quote drift and acknowledgement, leg removal, and Space activation of buttons all worked. Combined quotes matched `ParlaySlip.review()`: 1.50 x 3.20 = 4.80, 3.20 x 4.10 = 13.12, and 2.40 x 4.10 = 9.84.
- Fixed the dark empty bar above an empty slip. The script set `hidden` on `#slip-review`, but `.review-box { display: grid }` overrode the attribute. `courtpitch/assets/slip_demo.css` now starts with `[hidden] { display: none !important; }`. The browser reports `display: none` and zero height with no picks, and `display: grid` once a pick exists.
- A page rebuilt after kickoff now calls itself "Synthetic replay" and carries the offline reconstruction note, instead of "Pre-kickoff synthetic freeze". `_replay_section_html` takes `page_replay`, and `tests/test_slip_cli_and_report.py` pins the badge, the "rebuilt after kickoff" sentence and the "simulated scenario timestamps" disclaimer.
- The banner timestamp is now labeled as the forecast run recording time, and the provenance row reads "Run recorded at (UTC)". The slip section keeps its own scenario "Frozen at (UTC)". On a slip replay the banner also names the slip's simulated freeze time, so the two clocks no longer look like contradictory values for the same event. The same wording change is in `build_demo.py`.
- Verification: `python3 -m unittest discover -s tests` passed all 208 tests with no skips, `python3 run_baseline.py` passed, `python3 tools/smoke_preview.py --builder build_slip_demo.py --dry-run` passed, and `git diff --check` was clean. Rebuilt page checks found 2 "Synthetic replay" labels, 1 "rebuilt after kickoff" note and 0 "Pre-kickoff synthetic freeze".

## M4: README section and real screenshots for the slip lifecycle

- The merged slip lifecycle (`run_slip.py demo-lifecycle`, replay report, `docs/SLIP_LIFECYCLE.md`) had no README entry: the front page still ended at the match report, so the M4 feature was invisible to a first-time reader.
- Added a "Follow a parlay slip from freeze to settlement" section to `README.md` with the `demo-lifecycle` command, the verified scenario numbers (slip `800553ab...`, cutoff `2025-09-01T05:00:00+00:00`, original quote `3.00`, revisions pending / won at `2.00` / lost), the void-leg-then-correction story, and the no-joint-probability honesty note. The top nav now links the slip lifecycle guide.
- Captured real screenshots of the built `demo-lifecycle` page served over loopback HTTP (Chrome, 1440x1000 desktop and 390x844 phone, DPR 2) into `docs/screenshots/slip-report-desktop.png` and `docs/screenshots/slip-report-mobile.png`, and embedded both in the new README section. Interactive checks before capture: revision switching (rev 2 shows settled `2.00` with exclusive `aria-pressed`), pick Alpha then pick Delta yields combined quote `3.00` with `slip-count` 2, duplicate pick is rejected ("no duplicate added"), and no horizontal overflow at 390px (`scrollWidth` 390).
- The README command was executed exactly as written (`--db build/slips.sqlite --output-dir build/synthetic-parlay-slip`) in a clean checkout and reproduced the documented JSON: original quote `3.00`, rev 1 `pending`, rev 2 `won` `2.00`, rev 3 `lost`.
- Verification: `python3 -m unittest discover -s tests` ran 208 tests, all passed. Docs-only change, no runtime code touched.

## CI: end-to-end slip coverage in the offline workflow

- The offline workflow only ran the unittest suite and `run_baseline.py`, so the M4 slip lifecycle CLI and the slip report builder had no end-to-end coverage in CI: regressions in `run_slip.py` or the static report build would only surface in manual checks.
- Added two steps to `.github/workflows/offline.yml`: `run_slip.py demo-lifecycle` (fresh SQLite ledger at `build/slips.sqlite`, report at `build/synthetic-parlay-slip`) and `tools/smoke_preview.py --builder build_slip_demo.py --dry-run` (artifact allowlist plus loopback HTTP check for the slip page).
- Both commands were verified locally against clean output paths (slip `800553ab...`, original quote `3.00`; smoke reported "built 1 file; artifact allowlist and loopback smoke passed"), and the PR run executed the new steps on GitHub's runner: 208 tests passed, demo-lifecycle printed the expected JSON, and the smoke step logged "artifact allowlist approved 1 file".
- No test or runtime code changes; `build/` stays ignored, so the CI steps write no tracked files.

## M5: deterministic job pipeline

- Added `courtpitch/jobs.py` and `run_job.py`: a registry of jobs with the states `enabled`, `muted` and `disabled`, five fixed stages (ingest, snapshot, predict, settle, report), bounded exponential backoff with an injected clock and sleeper, and a SQLite ledger for state events, source attempts, snapshots and settlement history.
- A disabled job raises `JobDisabledError` before any source is loaded and before any output directory exists. A muted job runs all ledger stages and freezes a complete snapshot, but the report stage is recorded as `suppressed` and nothing is written. A required source that still fails after its retries quarantines the run: no report, no output directory, and `forecast_runs`, `predictions` and `frozen_slips` stay empty because the freeze runs only after every required source has loaded. Triggers reject promoting a quarantined snapshot and reject DELETE on snapshots and settlement rows.
- Settlement applies only revisions observed at or before the evaluation instant, and corrections append new settlement versions that name the version they supersede. Report runs call the existing builders, so both match and slip output stay a single `index.html` under `courtpitch.deploy.collect`.
- Added an end-to-end `run_job.py demo` smoke step against a temporary directory in `.github/workflows/offline.yml` after merging `origin/main` (`e309397`).
- Verification: `python3 -m unittest tests.test_jobs -v` passed all 10 tests; `python3 -m unittest discover -s tests -v` passed all 218 tests; `tools/smoke_preview.py --dry-run` passed for both `build_demo.py` and `build_slip_demo.py`; `run_job.py demo` end-to-end smoke passed; `git diff --check` was clean.
- Documentation lives in `docs/JOBS.md`: registry states, stage contract, retry policy with a worked example, the quarantine guarantee, and CLI usage.
## M5: read-only report assistant

- Added `courtpitch/assistant.py`, a deterministic question layer over the frozen report payload. It answers from stored fields only and abstains when the report holds no evidence: form, injuries, lineups and "who will win" for a team outside the fixture all return the abstention text with no citations.
- `courtpitch/assistant_page.js` mirrors the module and is inlined into the static page by `_assistant_script()`, so the artifact stays offline with no third-party asset. `tests/test_assistant_parity.py` runs the JS under `node` and asserts identical answers and citations to Python.
- The report now carries an "Ask this report" panel: a labelled text input, an Ask button, four prompt chips and an answer box that shows the cited field names in monospace. Abstentions switch the box to the warning style. Chip clicks and form submits share one path.
- Grounding checks: probability answers quote `prediction.probs.*`, provenance quotes `run.as_of` and `run.snapshot_hash`, history quotes `prediction.history_size` and `prediction.prediction_id`. Outcome words are matched on whole tokens so "home" cannot fire inside "homework".
- Verification: `python3 -m unittest discover -s tests` passed 220 tests with no skips, and `build_demo.py` wrote `build/demo/index.html`. The built page was opened in a headless browser: the chips answered all four suggested questions, an unknown question switched the box to the abstain state, and no external request was made. A horizontal scrollbar appears at 765px viewport width, which predates this change.

## M5: clickable citations, slip assistant and responsive overflow fix

- Completed the M5 read-only assistant gate (*sources are clickable; no evidence means abstain*) across both `build_demo.py` and `build_slip_demo.py` on branch `feat/m5-clickable-citations-and-slip-ux`.
- Extended `courtpitch/assistant.py` and `courtpitch/assistant_page.js` with deterministic `citation_anchor` / `citationAnchor` IDs (`#evidence-...`), structured `citation_links`, schedule-revision grounding on single-match reports, and full parlay slip report support (multi-fixture and single-fixture frozen probabilities, synthetic sample quotes, schedule revisions, history sizes, Frechet joint-probability bounds, and frozen settlement / void leg citations, abstaining cleanly when no slip is frozen or when evidence is absent).
- Wired real `id="evidence-..."` targets onto probability rows, fixture headers, provenance metadata, synthetic quote cells, and frozen replay slip tiles/legs in `build_demo.py`, `build_slip_demo.py`, and `courtpitch/assets/slip_demo.js`, with accessible `:target` highlight rings, `:focus-visible` outlines, keyboard focus transfer on citation click, and `>= 44px` (`2.75rem`) mobile touch targets.
- Fixed the 765px horizontal scrollbar documented above (and a 360px table card overflow) by switching `.grid.two` and `.layout` tracks to `minmax(0, 1.15fr) minmax(0, 0.85fr)` (at `860px` on the match report), setting `min-width: 0` on `.card` and `.fixtures-col`, and allowing `overflow-wrap: anywhere` on monospace `<dd>` values.
- Verification: `python3 -m unittest discover -s tests -v` passed all 233 tests with 0 skips (including Node.js parity across single-match, draft slip, and frozen replay slip payloads, plus builder anchor-resolution checks); `tools/smoke_preview.py --builder build_demo.py --dry-run` and `tools/smoke_preview.py --builder build_slip_demo.py --dry-run` both passed `['index.html']` allowlist and loopback checks; headless Chromium audit confirmed clickable `#evidence-...` `:target` outlines, `>= 44px` mobile hit targets, and zero horizontal overflow at `360px`, `390px`, `765px`, `820px`, and `1440px`.

## M2: goals and player ablation

- Added `courtpitch/goals.py`, `run_m2_ablation.py` and `data/synthetic_m2_football.json` (30 fixtures, 36 players, 360 appearances, deterministic synthetic cohort). Leakage gates reject target-match appearances in history, post-match actual-minutes features, starting XI published after cutoff, status first seen after cutoff, and live-mode rows without a verifiable timestamp, each raising `TemporalLeakageError`.
- `PoissonGoalsModel` fits a positive league prior and attack/defence strengths, predicts 1X2 through a tail-aware score grid, and raises `TailMassError` rather than silently dropping tail mass. Abstention lowers reported coverage instead of hiding hard fixtures.
- Player ablation replaces confirmed-out and lower-chance starters with the next available bench player by minutes, honours chance-of-playing ordering (confirmed-out 0.0, then uncertain, unknown, available) and never double-allocates one replacement to two absent starters. Variants: baseline, goals_team_only, goals_player_ablation.
- The walk forward is paired on identical fixtures: 30/30 covered per variant, log loss baseline 1.027336, goals_team_only 1.066134, goals_player_ablation 1.078752. The player variant is slightly worse, which is the expected result on a synthetic cohort with no real player signal. All five negative controls are rejected, and text and `--json` CLI output is deterministic and em-dash free.
- Verification: `python3 -m unittest tests.test_m2_goals_ablation -v` passed all 20 tests; `python3 -m unittest discover -s tests` passed all 250 tests. Synthetic cohort only, no measured performance claim.

## Preview: two-page site for match and slip reports

- Added `tools/build_site.py`: runs `build_demo.py` and `build_slip_demo.py` into scratch directories, injects a small inline navigation bar linking the two pages, and writes `index.html` (match report) and `slip.html` (slip report). Both pages stay offline and self-contained; the script refuses to write into a directory holding unrelated files.
- `tools/smoke_preview.py --builder tools/build_site.py --dry-run` passes: allowlist approves 2 files and both return 200 on loopback.
- Added `tests/test_build_site.py` (5 tests): both pages written, navigation links and `aria-current` present, no external URLs, unrelated files preserved, smoke accepts the builder.
- Published to `origin/preview` commit `ab24c96ff4f559ee848aeee54c41a49078ef1b55` (parent `458b4768`). Live checks: `/` 200 (49736 B), `/slip.html` 200 (74807 B).
- Updated `docs/DEPLOY.md` and `README.md` with the two-page publish flow and live links.
- Verification: `python3 -m unittest discover -s tests` passed 278 tests; `dist/` removed after publish.
- 2026-12-19 (cron): Hardened M3 rotation. New scripts/m3_hand_check.py (commit 4cdb617): independent hand-computed expectations for the 240-minute allocation (largest-remainder, weights 32/18/8, chance-of-playing, replacement s3->r1) plus overtime 5x2x5=50 check. All 301 tests OK. Branch feat/nba-rotation-scaffold pushed; PR #23 open.
