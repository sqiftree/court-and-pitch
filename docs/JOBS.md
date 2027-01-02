# M5 job pipeline

This document describes the deterministic job pipeline introduced for M5:
`courtpitch/jobs.py` (library) and `run_job.py` (CLI). A job is a registered,
replayable unit of work that walks five stages in a fixed order and records
every decision in SQLite before anything is published.

The pipeline is fully offline. It reads only the local synthetic fixtures, it
never touches the network, and it never stakes money.

## Registry states

Every job lives in the `jobs` table with one of three states. State changes are
append-only history in `job_state_events`, so muting or disabling a job never
erases why.

| State     | Ingest | Snapshot | Predict | Settle | Report                  |
|-----------|--------|----------|---------|--------|-------------------------|
| enabled   | yes    | yes      | yes     | yes    | published               |
| muted     | yes    | yes      | yes     | yes    | suppressed (never written) |
| disabled  | no     | no       | no      | no     | refused with `JobDisabledError` |

- **enabled**: the normal state. All five stages run and the report is written
  to the output directory as a single self-contained `index.html`.
- **muted**: a shadow dry run. The ledger stages run and the snapshot is frozen
  as complete, but the report stage is recorded as `suppressed` and no output
  directory is created. The run outcome status is `completed_muted`.
- **disabled**: refuses before any source is loaded and before any output
  directory is created. `JobRunner.run` raises `JobDisabledError` and the CLI
  exits with code 2 and a message containing `disabled`.

## Stage contract

`PIPELINE_STAGES` is fixed:

```
ingest -> snapshot -> predict -> settle -> report
```

1. **ingest** loads every source (request, schedule, quotes for slip jobs,
   results when provided). Each attempt is a row in `source_attempts` with the
   status, the backoff slept before the next try, and the failure message.
   Retryable failures are retried with bounded exponential backoff. When a
   required source still fails, the run is quarantined (see below).
2. **snapshot** freezes the forecast through `ForecastStore`, importing the
   schedule revisions in the same transaction so predictions link to the
   revision visible at the cutoff.
3. **predict** freezes the reviewed parlay slip through `SlipStore` (slip
   jobs) or records the match prediction facts (match jobs).
4. **settle** applies only result revisions whose `observed_at` is at or
   before the evaluation instant, so no future observation can leak into a
   settlement. Corrections append as new settlement versions; each correction
   records the version it supersedes. Rows in `prediction_settlements` are
   append-only: SQLite triggers reject both UPDATE and DELETE.
5. **report** calls the existing single-file HTML builders
   (`build_demo.py` for match reports, `build_slip_demo.py` for slip
   replays). The output directory must contain exactly `index.html` after
   collection (`courtpitch.deploy.collect` returns `['index.html']`).

Every run also gets one row in `job_snapshots` with a status of `complete`
or `quarantined`, an `is_complete` flag, and the JSON list of failed sources.

## Retry policy

`RetryPolicy(max_attempts, base_delay_seconds, max_delay_seconds,
multiplier)` validates its arguments and computes the delay slept after a
failed attempt `n` as:

```
delay(n) = min(base * multiplier ** (n - 1), max_delay)
```

The last failed attempt never sleeps, and a `JobSourceError` raised with
`retryable=False` quarantines immediately after a single attempt with zero
sleeps.

### Worked example

With `max_attempts=5, base_delay_seconds=0.5, max_delay_seconds=2.0,
multiplier=2.0`:

| Failed attempt | Delay slept before retry |
|----------------|---------------------------|
| 1              | 0.5 s                     |
| 2              | 1.0 s                     |
| 3              | 2.0 s (capped)            |
| 4              | 2.0 s (capped)            |
| 5              | none (max attempts reached, run quarantines) |

A source that recovers on the third attempt produces the ledger `failed`,
`failed`, `succeeded` with backoffs `0.5`, `1.0`, `0.0`.

## Quarantine guarantee

If a required source fails after all retries, the runner quarantines the run
instead of publishing a partial snapshot. Concretely:

- the run status is `quarantined` and `snapshot_complete` is false;
- no report is published and no output directory is created;
- the rows in `forecast_runs`, `predictions` and `frozen_slips` stay empty,
  because the freeze happens only after every required source has loaded;
- one `job_snapshots` row is written with `status='quarantined'`,
  `is_complete=0` and `failed_sources` naming the failed source IDs.

Quarantined snapshots are immutable: a SQLite trigger rejects any UPDATE that
would promote a quarantined row to complete, and another trigger rejects every
DELETE. Settlement history is likewise append-only.

## Determinism

`JobRunner(db_path, clock=..., sleeper=...)` accepts an injected clock and
sleeper. Tests run with a fake clock and a no-op sleeper, so a full lifecycle
settles in zero wall-clock seconds and the recorded timestamps only depend on
the injected time line. `run_job.py --now` pins the same clock for CLI runs.

## CLI usage

```
python3 run_job.py register --db jobs.sqlite --job-id daily-match \
    --kind match --fixture SYN-UP-U1 --state enabled --json
python3 run_job.py set-state --db jobs.sqlite --job-id daily-match \
    --state muted --reason "quiet mode" --json
python3 run_job.py run --db jobs.sqlite --job-id daily-match \
    --output-dir site --now 2025-09-05T10:00:00+00:00 --json
python3 run_job.py demo --db jobs.sqlite --output-dir site --json
```

- `register` creates or updates a job and records the initial state event.
  For slip jobs pass one or more `--pick FIXTURE_ID=H|D|A` flags and
  optionally `--quotes` and `--results`.
- `set-state` transitions the registry state and appends the history event.
- `run` executes the pipeline. Running a disabled job exits with code 2 and
  `disabled` in stderr. With `--json` the full outcome (status, run ID,
  stages, settlement summary) is printed on stdout.
- `demo` registers one enabled and one muted match job in a fresh database,
  runs both and reports `published_run.status` as `completed` and
  `muted_run.status` as `completed_muted`. Only the enabled run writes
  `index.html`.

Exit codes: 0 on success, 2 on a disabled job or any pipeline error.

## Web view of the ledger

`run_app.py` can serve the same job ledger read only:

```
python3 run_app.py --db results.sqlite --jobs-db jobs.sqlite
```

`/jobs` lists every registered job with its state, reason and last update, and
`/jobs/<job_id>` shows the snapshots that job produced. `/api/jobs` and
`/api/jobs/<job_id>` return the same rows as JSON. Both are read only: muting,
disabling and registering still go through `run_job.py`. With no `--jobs-db`
the page shows an empty state, and an ID that is not in the ledger answers 404
with code `unknown_job`.
