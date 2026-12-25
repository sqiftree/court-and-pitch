# EPL experiment: history lengths of 1/2/4 seasons

Status: completed on the pinned openfootball data.
Scope: `experiments/`, `tests/test_experiment_runner.py`, this document.
No changes to the M0 package (`courtpitch/`) or the forecast CLI.

## Summary

Four H/D/A forecasting methods were compared at history lengths of 1, 2, and 4
seasons, all evaluated on the **same validation cohort**: 380 Premier League
2023-24 matches. The method was chosen purely by validation log loss. Holdout
metrics (2024-25) are reported separately for every candidate and were **never**
used for selection.

Selected candidate: **`poisson` with 4 seasons of history** (validation log loss
0.9263 at n=380). On the separate holdout, that candidate scored log loss
1.0388 and Brier 0.6254 at n=380.

## Data and split

- Source: `https://github.com/openfootball/football.json`, commit
  `e6744429ee395bc86f247348c6184bb08d4eb361` (2026-09-22).
- Seasons used: 2016-17, 2017-18, 2018-19, 2020-21, 2021-22, 2022-23,
  2023-24, 2024-25 (8 seasons, 3,040 matches). **2019-20 is excluded** because
  the upstream file has stale matchday 32-38 dates and one match without a
  first-half score; the final scores are complete, but the conflicting dates are
  not suitable for a temporal experiment.
- Raw data **does not enter the repo**. JSON files are kept in the local cache
  `~/.cache/courtpitch-openfootball/`, and each file is verified against the
  pinned SHA-256 before use (the per-season hash is recorded in
  `artifacts/epl_experiment.json`).
- Split by season, not by hand-picked dates:
  - Validation: 2023-24, trained on the last `n` seasons available
    **before** 2023-24.
  - Holdout: 2024-25, trained on the last `n` seasons before 2024-25.
  - For every candidate, `experiments/splits.py` rejects the split if any
    evaluation match leaks into training, the evaluation match count is not 380,
    or the training kickoffs do not all precede the evaluation season.

## Methods compared

| Name | Short definition |
|---|---|
| `league_frequency` | League-wide H/D/A frequency with additive smoothing (alpha=1) |
| `team_frequency` | Home/away result rate per team, shrunk toward the league frequency (k=5) |
| `poisson` | Independent Poisson attack/defence strengths + home advantage, ridge penalty 0.5, Adam 4,000 iterations |
| `poisson_dc` | Same as `poisson` plus a Dixon-Coles correction for 0-0/1-0/0-1/1-1 scores |

History lengths: 1, 2, and 4 seasons → 12 candidates (method × history).

## Selection protocol

1. Train each candidate on the split-defined window for the validation season.
2. Compute log loss and Brier on the 380 validation matches of 2023-24.
3. Select the candidate with the **lowest validation log loss**; ties are broken
   deterministically by Brier, method name, then shorter history.
4. Freeze the choice. Only then compute the 2024-25 holdout metrics for all
   candidates, including the losers, so test results cannot be misread as
   selection results.

Log loss is the selection metric because it is *strictly proper*; Brier is
reported as a companion. There is no metric switch after the holdout is seen.

## Validation results (identical cohort, 2023-24, n=380)

| Method | History | Log loss | Brier |
|---|---:|---:|---:|
| league_frequency | 1 | 1.0563 | 0.6386 |
| league_frequency | 2 | 1.0538 | 0.6369 |
| league_frequency | 4 | 1.0540 | 0.6372 |
| team_frequency | 1 | 1.0205 | 0.6120 |
| team_frequency | 2 | 0.9919 | 0.5916 |
| team_frequency | 4 | 0.9746 | 0.5771 |
| poisson | 1 | 1.0053 | 0.5994 |
| poisson | 2 | 0.9575 | 0.5669 |
| **poisson** | **4** | **0.9263** | **0.5459** |
| poisson_dc | 1 | 1.0077 | 0.6003 |
| poisson_dc | 2 | 0.9591 | 0.5678 |
| poisson_dc | 4 | 0.9274 | 0.5466 |

Validation winner: `poisson/h4` (0.9263), ahead by a narrow 0.0011 log loss over
`poisson_dc/h4`.

## Separate holdout results (2024-25, n=380)

Not used for selection; these numbers are a report only.

| Method | History | Log loss | Brier | n |
|---|---:|---:|---:|---:|
| league_frequency | 1 | 1.0832 | 0.6571 | 380 |
| league_frequency | 2 | 1.0859 | 0.6594 | 380 |
| league_frequency | 4 | 1.0797 | 0.6545 | 380 |
| team_frequency | 1 | 1.0612 | 0.6396 | 380 |
| team_frequency | 2 | 1.0438 | 0.6258 | 380 |
| team_frequency | 4 | 1.0532 | 0.6332 | 380 |
| poisson | 1 | 1.0463 | 0.6309 | 380 |
| poisson | 2 | 1.0241 | 0.6139 | 380 |
| **poisson** | **4** | **1.0388** | **0.6254** | **380** |
| poisson_dc | 1 | 1.0456 | 0.6302 | 380 |
| poisson_dc | 2 | 1.0236 | 0.6133 | 380 |
| poisson_dc | 4 | 1.0387 | 0.6251 | 380 |

The result should be read plainly: the selected candidate is **not** the best on
the holdout. `poisson/h2` scored a holdout log loss of 1.0241, 0.0147 lower
than the selected candidate, and `poisson_dc/h2` scored 1.0236. The validation
gap between the top candidates is small (0.9263 vs 0.9575 for h2), so the
different holdout ranking is evidence that one validation season is not enough
to choose history length stably. Per the protocol, the choice remains
`poisson/h4`; the holdout numbers above are reported without re-tuning.

## Reproduction

Prerequisite: Python 3.11+ (run with CPython 3.14.9), no third-party
dependencies. Run the commands from the repository root. The local cache must
be available; `--no-download` forces a failure if a season is missing instead of
downloading it.

```bash
python3 -m experiments.run_experiment --no-download \
    --output artifacts/epl_experiment.json
python3 -m unittest tests.test_experiment_runner -v
python3 -m unittest discover -s tests -v
```

The table output is identical to the two tables above. The JSON result contains
`provenance_sha256` = `c7041a0c4277f27b68492574c647b46365551d5e509a970b61729161f4961205`
over the result object (without the provenance field), the source commit, each
season's hash, the Python version, the reproduction command, and validation and
holdout metrics per candidate.

## Artifacts

- Runner: `experiments/run_experiment.py`
- Splits and loader: `experiments/splits.py`, `experiments/epldata.py`
- Models: `experiments/models.py`
- Offline tests: `tests/test_experiment_runner.py` (11 tests; synthetic dataset,
  no network)
- Results: `artifacts/epl_experiment.json`, **git-ignored**, contains aggregate
  metrics and provenance, not raw data
- This document: `docs/EPL_EXPERIMENT.md`

## Limitations

- Only one validation season (2023-24) and one holdout season (2024-25), each
  380 matches. There are no confidence intervals; the 0.01-0.03 log loss gap
  between top candidates is within unmeasured sampling noise.
- 2019-20 is not used, so the 4-season window skips that season and covers
  2020-21, 2021-22, and 2022-23 for validation.
- The 2024-25 holdout is trained on prior seasons including 2023-24; this is an
  expanding-window evaluation, not a model frozen from 2022-23.
- There is no betting-market comparison on this cohort, so the numbers above
  cannot be directly compared with the odds benchmark in `docs/RESEARCH.md`
  (different cohort and n).
- Model parameters use default values (ridge 0.5; 4,000 iterations) and were not
  tuned on validation; only method × history length was compared.
- This experiment is purely at match/league level. **There are no claims about
  players**: no player ratings, individual statistics, injuries, or lineups are
  modeled or inferred.
