# PRD v1.0: Court and Pitch, one app

Status: design targets. See section 9 for implementation status. Supersedes nothing in `docs/PRD.md`; it folds the milestones in that document into a single product surface and states what the finished app must do. When the two disagree about the data contract, `docs/PRD.md` wins. When they disagree about scope, this file wins.

## 1. The problem

A football forecast is easy to make and hard to audit. Anyone can print a probability. Almost nobody can answer, six weeks later, which inputs were available at the cutoff, which version of the fixture they used, and how the number scored against the baseline on the same matches.

Court and Pitch exists to make that audit cheap. The deliverable is not a better prediction. It is a ledger: every probability traceable to inputs, every score reproducible offline, every abstention recorded with a reason.

## 2. Who uses it

- **The analyst.** Wants to compare models on a holdout without writing another evaluation script. Asks: which model is better on the same cohort, and by how much with an interval.
- **The reader.** Wants to read one match report and check the arithmetic. Does not run Python. Needs the report to be readable on a phone with no network.
- **The contributor.** Wants to add a model, a league adapter, or a source. Needs the contract, the tests, and a reproduction command.
- **The researcher.** Wants a cohort and a metric definition that survives review. Needs synthetic, replay, and live runs to be distinguishable in every output.

Out of scope as users: anyone placing a bet. There is no account, no stake, no payout, no sportsbook integration, and no live money path anywhere in the codebase.

## 3. Product principles

1. **Abstain over invent.** If a probability cannot be computed from inputs visible at the cutoff, the app shows an abstention with a reason. The assistant may not fill the gap with prose.
2. **One number, one provenance.** Every displayed probability carries a prediction ID, a snapshot hash, a run ID, and a cutoff. Artifacts that cannot name these are not rendered as forecasts.
3. **Offline first.** The default demo, the tests, and the report build run with the Python standard library and no network. A network source is an adapter behind a flag, never a requirement.
4. **Synthetic is labeled.** Every surface that shows invented fixtures says so, in the same view as the numbers, not in a footnote.
5. **Never rewrite history.** Corrections add revisions. A frozen slip is never repriced. A settlement is never overwritten.
6. **Same score, same cohort.** Model comparisons are paired on the overlap of predictions. Abstemions do not silently improve an average.

## 4. The single app surface

One entry point: `python3 run_app.py`. It binds `127.0.0.1` on a loopback port, serves one HTML document and a JSON API from the same process, and never reaches the network.

Screens, in the order a user meets them:

| Screen | Route | What it must show | What it must never do |
|---|---|---|---|
| Home | `/` | Kit status: mode (synthetic/replay/live), fixture count, model version, last build, test badge | Show a probability without a mode label |
| Fixtures | `/fixtures` | One card per upcoming fixture: teams, kickoff in UTC and local, competition, schedule revision, target | Sort by anything hidden from the user |
| Report | `/report/<prediction_id>` | Ordered distribution, cutoff, snapshot hash, model and config version, sources with timestamps, abstention reason if any | Round numbers used downstream, hide the tail mass |
| Basket | `/slip` | Legs with model probability, synthetic quote, combined quote, leg count, remove and replace | Multiply marginal probabilities to fake a joint number |
| Freeze | `/slip/<slip_id>` | Frozen legs, cutoff, rule version, original quotes | Reprice after freeze, accept post-cutoff input |
| Follow | `/slip/<slip_id>/settle` | Per leg pending/won/lost/void, whole slip status, settlement revisions | Mark a postponed match as lost |
| Backtest | `/backtest` | Log loss, Brier, RPS, baseline row, paired difference with block bootstrap interval, coverage | Report a paired score with `n = 0` |
| Assistant | `/ask` | Answer with citations to a prediction ID, data row, or reference | Answer without a citation, or invent an injury |
| Jobs | `/jobs` | Last run per job, state, next scheduled run, failure reason | Publish a snapshot when one source failed |

Every screen has a no-JavaScript fallback that renders the same numbers server-side. The JSON API mirrors the screen so a reader can diff the two.

### 4.1 API shape

Read-only JSON, no authentication on loopback, `Content-Type: application/json`, no wildcard CORS.

```
GET /api/health            -> {ok, mode, version, db}
GET /api/fixtures          -> {mode, as_of, fixtures: [...]}
GET /api/report/<id>       -> {prediction: {...}, provenance: {...}, sources: [...]}
GET /api/slip/<id>         -> {slip: {...}, legs: [...], quote_policy: "synthetic"}
GET /api/backtest          -> {cohort, models: [...], paired: {...}}
POST /api/ask              -> {question, answer, citations: [...]}   (input echo only, no state)
POST /api/slip/freeze      -> {slip_id, frozen_at, legs: [...]}      (idempotent on semantic key)
```

Error contract: `{"error": {"code": "...", "message": "...", "detail": {...}}}`, HTTP 400 for bad input, 404 for unknown ID, 409 for a semantic conflict (duplicate freeze, post-cutoff input), 500 only for a bug. Every error names the field that failed.

## 5. Architecture

```
                 data/*.json, data/*.csv, provider adapters
                              |
                    [ingest] -> observations (dedup, quarantine)
                              |
                      [snapshot] hash(cutoff, versions, config)
                              |
             [model] baseline | poisson | poisson+players | nba
                              |
              [store] SQLite: fixture, observation, snapshot,
                      run, prediction, settlement, slip, revision
                              |
        +---------------------+---------------------+
        |                     |                     |
   [webapp]              [assistant]           [jobs]
   HTML + JSON           cited answers         ingest->predict->settle->report
        |                     |                     |
   build_demo / build_site  /ask                  logs, mute, backoff
```

Modules keep the existing names. The web layer is new: `courtpitch/webapp.py` (routes, handlers, JSON encoding) and `run_app.py` (argument parsing, bind, shutdown). The web layer may import from every package module and may be imported by none.

Rules:

- `webapp.py` contains no model math. It calls `forecast_upcoming`, `ForecastStore`, `SlipStore`, `evaluate`, `assistant.answer_question`. A number that appears only in the web layer is a bug.
- Handlers are pure functions of (request, state) and return (status, headers, body bytes), so tests can drive them without a socket. One socket test proves the server wiring.
- The HTML is one string template with no external asset. No CDN, no fonts, no analytics, no `file://`.

## 6. Feature set

### W1 Web shell (this slice)

- `run_app.py --port 8765 --host 127.0.0.1 --db <path>`; refuses a non-loopback host unless `--allow-non-loopback` is passed with a printed warning.
- `/` renders mode, model version, data paths, and a link per available screen; renders without database rows.
- `/healthz` and `/api/health` return build identity: git revision if available, package version, db path, mode.
- Static template inside the module. No template file lookup outside the package.
- Tests: routing table complete, unknown route 404 with the error contract, bad method 405, JSON is valid for every GET, server serves over a real socket on an ephemeral port, non-loopback refused, no external URL in the HTML, no em dash in rendered output.
- Done when: `python3 run_app.py` prints a URL, `curl` returns 200 on `/` and `/api/health`, and the web tests pass in the offline workflow.

### W2 Fixtures and report

- `/api/fixtures` reads the upcoming set through `load_forecast_request` and the schedule feed, and returns revision, kickoff, status, and the cutoff used.
- `/api/report/<prediction_id>` joins the prediction row, its snapshot hash, run row, and source observations. Missing joins are 404 with a reason, never a partial report.
- Server-rendered report HTML carries the same numbers as the CLI text output. Parity test compares the two strings for the same prediction.
- Done when: a test builds a forecast into a temp SQLite file, requests the report over HTTP, and finds every probability from the CLI in the HTML.

### W3 Basket and freeze

- Basket lives in the session, not the database, until freeze. A post to freeze with a post-cutoff leg is 409 and names the leg.
- Same fixture, same market, second pick replaces the first. Duplicate pick is a no-op.
- Joint probability is shown only with a method label, otherwise bounds or "not estimable".
- Done when: implication, contradiction, void, and duplicate tests pass through the HTTP layer, not just the parlay module.

### W4 Backtest view

- `/api/backtest` runs the walk-forward evaluation on the bundled cohort and returns per-model metrics, coverage, and a paired difference with a weekly block bootstrap interval, seeded and reproducible.
- The view must print `n` next to every number and refuse to show a paired score when overlap is zero.
- Done when: two runs with the same seed return byte-identical JSON, and a synthetic case with no overlap returns an explicit "not estimable".

### W5 Assistant in the app

- The answer path is the existing `assistant.answer_question`, unchanged. The app adds the retrieval context and the citation rendering.
- Every answer object carries citations resolvable to a route: prediction ID to `/report/<id>`, slip ID to `/slip/<id>`, document reference to a stable anchor.
- Done when: a test asserts that every answer from the fixture corpus has at least one resolvable citation, and that an out-of-corpus question abstains.

### W6 Jobs and freshness

- `/jobs` shows the pipeline state and the reason the last run failed. Mutations are CLI only; the web layer is read-only.
- A snapshot is published only when all required sources for that cutoff are present and fresh. A partial run is recorded as partial with the missing source named.
- Done when: a test injects a failing source and asserts the snapshot is not published and the view names the source.

### W7 Deploy parity

- The static preview build (`build_demo.py`, `build_site.py`, `courtpitch.deploy`) keeps its allowlist. The web app must not add paths that the deploy build would leak.
- Done when: `tools/smoke_preview.py` still passes and the artifact allowlist test still rejects a database file.

## 7. Data contract summary

Canonical version in `docs/PRD.md`. The app adds no table. It reads:

- `fixture` with schedule revisions, never mutating an old revision;
- `observation` with `event_time`, `published_at`, `first_seen_at`, `checksum`;
- `snapshot` with an ordered-version hash and cutoff;
- `run` with git revision, config version, seed, training cutoff;
- `prediction` with mode, horizon, ordered labels, probabilities or abstain reason;
- `settlement` with result revisions;
- `slip` and `slip_leg` with rule version and original quotes.

The app may show a stored value only. It may not recompute a stored probability for display, because that would hide a drift between code and data.

## 8. Non-goals for v1.0

- Any bet placement, staking, bankroll, profit projection, or operator replication.
- Live in-play prediction.
- Accounts, roles, or multi-tenant storage.
- Scraping a feed whose licence is unclear. Adapters need a documented source and permission status first, per `docs/SOURCE-CATALOG.md`.
- Model capacity chasing. Feature engineering with a time boundary comes before a bigger model, per `docs/RESEARCH.md` section 2.2.

## 9. Milestones and gates

| Milestone | Content | Gate |
|---|---|---|
| M0 | Baseline CLI, synthetic fixtures, scoring | Hand calculation matches; future results cannot change old distributions |
| M1 | Provenance schema, licensed adapter, import, tracker | Replay twice gives identical IDs; crash rolls back; revisions keep history |
| M2 | Goals model and player ablation | Post-match features rejected by a negative control; coverage plus paired report |
| M3 | NBA winner and rotation | Minutes sum to 240; unknown distinct from out; overtime tested |
| M4 | Parlay simulator | Implication, contradiction, void, bounds tests; no fake joint number |
| M5 | Assistant and jobs | Clickable sources; abstain without evidence; partial source never published |
| **M6** | **Unified web app (W1 to W7)** | **Every screen renders server-side; API contract tests; report parity; loopback only** |
| M7 | Research study on a licensed cohort | Preregistered protocol, frozen holdout, reproducible notebook, paper draft |

M0 to M5 have offline regression tests. M6 tracks the local app separately from the static preview. W1 and W2 serve reports with CLI parity. W5 supports forecast questions and report citations, not arbitrary documents or live scouting. W6 exposes snapshot status and failed sources in the job ledger; scheduling is external, so there is no inferred next run. W7 does not turn the static site into a writable app. M7 needs a licensed cohort and a frozen holdout; a historical benchmark alone is not a research finding.

## 10. Research track

The app exists to make one study cheap to run and cheap to check. The protocol:

1. Preregister: target (1X2), horizon (T-24h, T-15m), cohort (league seasons), four arms (frequency, team, player, team+player), metric (log loss primary, Brier and RPS diagnostic), paired block bootstrap by matchweek.
2. Freeze the holdout before looking. The current EPL experiment already does this; the study extends it to a second league and a player availability arm.
3. Report coverage and abstentions as results, not as noise.
4. Publish the ledger, not just the table: prediction IDs, snapshot hashes, and the command that reproduces each row.

The paper contribution is not "we beat the market". It is a reproducible, time-bounded evaluation harness for player availability features with a visible abstention policy, plus the measured effect size on a fixed cohort. That framing survives a negative result, which is what makes it submittable either way.

## 11. Risks

- **Licensed data never arrives.** Mitigation: every milestone has a synthetic path; the study is labeled pipeline-only until the licence exists.
- **Scope creep into a betting product.** Mitigation: the non-goals list is a review checklist; a diff that adds a stake field is rejected.
- **Drift between CLI and web.** Mitigation: parity tests compare the two for the same prediction ID.
- **Overclaiming in the report.** Mitigation: every number carries `n` and a mode label; the paired comparison refuses to report without overlap.
- **Time boundary bugs.** Mitigation: negative controls that feed post-match features and must be rejected, plus tests for late timestamps and timezone boundaries.

## 12. Definition of done for a PR

1. The failing test exists before the code, and the test names the requirement.
2. A reproduction command in the PR body, run from the repository root.
3. The full suite plus `tools/check_docs_commands.py` pass.
4. A model change carries a model card: features, time boundaries, cohort, performance, failure modes.
5. No new network call in a test path, no credential in a fixture, no raw third-party data in Git.
6. Documentation touched in the same PR: `README.md` pointer if user-facing, `WORKLOG.md` entry with verification lines.