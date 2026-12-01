# Worklog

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
