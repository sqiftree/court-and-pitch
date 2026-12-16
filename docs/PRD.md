# PRD: Court and Pitch

Version 0.1. This document defines the target behavior; a module only counts as available if it has a reproduction command and tests. The product is for viewers and research contributors, not for placing bets. The first goal: a user can trace a single probability from the report back to the inputs available at prediction time, and repeat its evaluation without a network connection.

## User flow and decision boundaries

Before a match, pick the fixture, target, horizon, and model. Read the full distribution, player status, latest sources, and the reason a model abstained, if any. After the match, see the result, each model's score, and its gap to the baseline on the same cohort of matches. Ask the assistant about a reason or a paper: answers must link a prediction ID, data, or reference. The assistant may not invent probabilities, quotes, injury status, or results that were not found. There are no transactions, sportsbook accounts, or live predictions in v1.

## Data and time contract

Use UTC with explicit zones, stable internal IDs, and a table mapping provider IDs. Names are not primary keys. Separate event time, source publish time, and the time the system first observed a version. Live snapshots may only use versions with published_at (if known) and first_seen_at no later than the cutoff. Unknown publish times must not be back-guessed. For archive replay, use evidence of historical availability time; without it, mark the result retrospective/unverified rather than live performance. Never mutate old rows to correct a source.

- `fixture`: id, sport, competition, season, home/away, scheduled_start, schedule version, status. Schedules change after a prediction: store revisions and do not move the old cutoff. A cancelled match is not a model loss.
- `observation`: source_id, source_record_id, revision, subject_id, value, unit, event_time, published_at, first_seen_at, license_ref, checksum. Identical duplicate = no-op; differing values under the same version identity = quarantine.
- `snapshot`: hash over ordered observation versions, cutoff, and configuration. `run`: id, git revision, model/config version, seed, training cutoff, dataset hash. A model only learns labels available before the training boundary.
- `prediction`: id, fixture_revision, target_version, cutoff, snapshot_hash, run_id, mode (live/replay/synthetic), horizon, ordered_labels, probabilities or abstain_reason. Use a semantic unique key so retries do not record two predictions. Reject NaN, inf, values outside [0,1], missing or duplicate labels, and a probability sum that differs from 1 by more than 1e-9. Do not round numbers used in calculations.
- `settlement`: prediction_id, result_revision, observed_at, status, and actual label. Flow: scheduled → predicted/abstained → settled/void; corrections add revisions with supersedes and do not overwrite a settlement. Publish the version of the report that was used. Initial storage: SQLite with transactions and unique constraints, not a separate service.

## Sports logic and player experiments

Football 1X2 = home/draw/away after normal time plus injury time, without extra time or penalties. NBA winner = home/away including overtime. Total goals, points, and corners each use their own target, unit, interval, and settlement rule. Different target IDs must not be merged into one score. For predictions independent of the lineup publication schedule, choose fixed horizons, for example T-24h and T-15m, and report each one. If the pipeline runs late, do not backdate a prediction.

The league baseline uses class frequencies with a positive prior. Next compare a goals model with attack/defence strengths and home effect, then a variant with players. From the score distribution, sum every score pair in the win/draw/loss regions; for a bounded grid set a tail mass threshold and test the error, and never silently drop the tail. Promoted teams and new players revert to the league/position prior, not zero strength.

Players: model status (confirmed out, uncertain, available, unknown), chance of playing, conditional minutes, role, and likely replacement. Estimate from previous matches; do not feed in actual minutes or a starting XI announced after the cutoff. For mutually exclusive lineup scenarios, P(result)=Σ P(scenario) P(result|scenario). Distinguish missing from confirmed out. NBA: regulation rotation must allocate 240 minutes per team; overtime is a separate process. Do not allocate the same minutes twice when two starters are absent. For football, model substitutions and red cards according to the target definition, or document that they are not modeled.

Run ablation tests on identical cohorts and horizons: team only → team + availability → team + role/replacement. Report coverage across all fixtures and paired results on the overlap of predictions; abstaining must not hide hard matches. If performance does not improve, keep the finding and do not change the default. NBA starts with a winner baseline and a rotation journal; do not copy football goal distributions onto basketball points.

### M2 acceptance example: coverage is not paired performance

Use one synthetic holdout, one target and one horizon. Suppose the baseline predicts settled fixtures A, B and C; the player variant predicts A and C but abstains on B. Report coverage as 3/3 and 2/3, and keep B's abstention reason visible. For the paired score, use only A and C for **both** models. For example, if baseline Brier losses on A and C are 0.30 and 0.50, and player losses are 0.20 and 0.70, the mean paired difference (player minus baseline) is +0.05 over two fixtures. Positive means worse for the player variant. These numbers illustrate the calculation; they are not measured results. If there is no overlap, report `n=0` and no paired score, not zero loss.

## Evaluation and simulator

Split walk-forward by time; choose parameters and fit calibration only on the past, and lock them before the final holdout. Simultaneous matches are predicted as a batch before results are updated. Log loss = mean of -ln(actual p_label); if p=0, report infinity or a preregistered smoothing policy, not a correction made after seeing results. Multiclass Brier = mean of the squared differences between probabilities and the one-hot vector, without dividing by the number of classes. Add a reliability plot per class with the number of examples per bin; an empty bin is not a zero. For paired comparisons, report the mean difference, sample size, time range, and bootstrap intervals per week block; without sample support, do not conclude superiority. Keep synthetic, replay, and live separate in all reports.

Educational parlay: a ticket wins only if all active legs are correct. A marginal probability is not the ticket probability. Multiplication only in explicit independent mode. For legs from the same match, use a joint simulation from one match outcome per draw; without a dependence model show "not estimable" or the bounds [max(0, Σp−(n−1)), min(p)]. Validate match identity, duplicates, contradictions, and logical implications. Sandbox rules: void legs are removed at settlement; all void = ticket void. Store the rule version and the original probabilities; do not recompute the original odds as a new prediction result. Tests: home win AND home scores = home win; home win AND away win = 0. No staking and no profit promises.

### M4 first release: build and replay a slip

The reference is the familiar sportsbook accumulator flow: browse fixtures, select an outcome, inspect the slip, then follow each selection through settlement. This is a research simulator, not a replica of any operator's prices or rules. Start with synthetic pre-match football 1X2 across distinct fixtures. No provider account, scraping, deposits, stake entry, payout or bet placement.

1. **Build.** On mobile, select a fixture outcome and see it appear in the slip with the teams, kickoff, market, pick and model probability. Show the leg count and let the reader remove or replace a pick. A single pick is a single; two or more form an accumulator. Tapping the same pick twice must not duplicate it. A different pick on the same 1X2 market requires replacement, not an extra leg.
2. **Review.** Show synthetic decimal quotes separately from model probabilities. Record the quote source, observation time and market rule. For eligible cross-fixture legs, the displayed combined decimal quote is the product of their quotes, not a model probability. If a quote is missing, show the selection without a combined quote. Never infer independence just because fixtures differ. Show a joint model estimate only with its method and assumptions, otherwise show bounds or 'not estimable'. Same-match builders are a later slice, gated on a tested joint model.
3. **Freeze.** Before the earliest kickoff, freeze the simulated slip at one UTC cutoff with its ID, leg prediction IDs, fixture revisions, quote versions and settlement rule version. Reject post-cutoff inputs. If a quote changes while drafting, show old and new values and require review; never silently reprice a frozen slip. A reconstruction after kickoff is labeled replay, regardless of the chosen cutoff.
4. **Follow.** Show pending, won, lost or void for each leg and the whole slip. Under the sandbox rule a lost leg settles the slip as lost; otherwise an unsettled active leg keeps it pending. Void legs contribute a factor of 1 to the settled quote, all void means void, and all remaining legs won means won. Keep the original quote visible alongside any settled quote. Record why a leg was void; a postponement alone does not imply a loss.

**Offline acceptance example:** select Alpha to win at a synthetic 2.00 and Delta to win in another fixture at 1.50. The combined quote is 3.00 even if the joint probability is unknown. Freeze it, change the draft quote, and verify that replay by slip ID still shows 3.00. If Delta is void and Alpha is pending, the slip stays pending; when Alpha wins, show won with a settled quote of 2.00. A corrected result creates a new settlement revision. The mobile report must make the original picks, synthetic label and settlement reason readable without opening the database.

## Implementation order and acceptance gates

|Stage|Agent output|Done criteria|
|---|---|---|
|M0 offline|Baseline CLI + synthetic fixtures + scoring|Hand calculation matches; changing future results leaves old distributions unchanged; no token needed|
|M1 provenance|Licensed single-league adapter, the schema above, idempotent import, SQLite tracker|Replaying twice yields the same IDs/numbers; rollback on crash; revisions do not erase history; postponed matches and time zone boundaries are tested|
|M2 football|Goals model and player ablation, walk-forward evaluation|Pre-match snapshot is auditable; a negative control with post-match features is rejected; coverage + baseline report on the holdout|
|M3 NBA|Winner, rotation, pre/post-match report|Unknown status is distinct from out; minutes are valid; overtime and team substitutions are tested|
|M4 parlay|Synthetic simulator, optional dependent model|Implication, contradiction, void, and bounds tests; with no known dependence there is no fake joint number|
|M5 research + automation|Read-only assistant and job ingest → snapshot → predict → settle → report|Sources are clickable; no evidence means abstain; retries with bounded backoff; one source failing does not publish a snapshot as if complete; jobs can be muted/disabled|

## Instructions for agents and the community

One PR per milestone or per smaller vertical slice. State the requirement, papers/datasets and their permissions, assumptions, cases that would break the claim, offline commands, and test results. Write failing tests first for new logic. Include normal, boundary, missing, and adversarial fixtures (for example late timestamps); a model PR must include a model card with features, time boundaries, cohort, performance, and failure modes. Third-party raw data does not go into Git. CI does not use credentials for tests. Do not automatically change a default just because one fold wins. If licensed data or temporal history is unavailable, block the relevant milestone and continue only with clearly labeled synthetic fixtures. The UI and chatbot must not get ahead of an auditable ledger.
