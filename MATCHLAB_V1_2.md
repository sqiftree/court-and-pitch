# Match Lab v1.2 experimental challenger model card

## Status and scope

This is an experimental challenger for football Match Lab. The original baseline in `courtpitch/labmodel.py` stays unchanged and remains the default model. The Match Lab panel renders the baseline first, then shows the challenger next to it with readable factor explanations. The walk-forward evaluation CLI scores the baseline, the challenger and an Elo comparator on the same eligible fixtures.

This model card makes no claim of profit or of a live track record. The bundled synthetic fixtures are a pipeline check, not evidence of predictive skill. Scout seasons are historical replay data. Local files should state their own provenance in reports and analysis.

## Factors

| Factor | Implementation | Reason |
| :--- | :--- | :--- |
| Elo comparator | Chronological day-group Elo with K 20, home advantage 65 and initial rating 1500. A draw curve turns the rating difference into home, draw and away probabilities. | A simple opponent-strength comparator independent of goal rates. |
| Opponent strength adjustment | Weighted iterative proportional fitting estimates one attack and one defence strength per club against the strength of each opponent. An eight-match league-average prior smooths small samples. | Baseline venue rates do not adjust for who the opponent was. |
| Recency weighting | Fixtures are weighted by `0.5 ** (age_days / half_life_days)` with a 180 day default half-life. League baselines, strengths and the Dixon-Coles fit use the same weights. | Recent form matters more than old form within a season. |
| Dixon-Coles low score correction | A grid search over rho from -0.20 to 0.20 in steps of 0.01 maximises the weighted score log likelihood. The tau factors adjust only 0-0, 1-0, 0-1 and 1-1, then the full score distribution is normalised. | Independent Poisson underestimates or overestimates low score dependence. |
| Probability calibration | Temperature scaling `p ** temperature` (renormalised) is fitted by log loss on earlier out-of-sample challenger predictions. It abstains with fewer than 60 earlier predictions. | Corrects overconfidence or underconfidence without peeking at the scored fixture. |

The score grid and top score list remain the Dixon-Coles score distribution. Calibration adjusts only the home, draw and away probabilities, and both raw and calibrated probabilities are retained in outputs. Calibration status is explicit: when it abstains there are fewer than 60 earlier out-of-sample matches, or calibration is disabled, and the raw probabilities are used.

## Baseline retention

`courtpitch/matchlab.py` still calls the original `courtpitch.labmodel.predict` and renders the same odds, score grid, top scores and baseline note. The challenger is appended in a `labv12` block with its own odds, Elo probabilities, raw probabilities, model goals, factor list and calibration note. If the baseline needs more data, the original panel message is still returned. If the challenger cannot run, it shows an abstention note and the baseline stays visible.

## Walk-forward protocol

The evaluation CLI (`run_matchlab_v12.py`) groups fixtures by day and predicts each day from strictly earlier days only. Results from the same day never enter another match on that day. For each day:

1. Fit the challenger on earlier rows only.
2. Fit the Elo ratings on the same earlier rows.
3. Fit the calibration temperature only on the earlier out-of-sample challenger predictions, with abstention below the minimum sample count.
4. Score baseline, challenger, raw challenger and Elo comparator on the identical set of eligible fixtures.
5. Add that day's raw challenger predictions to the calibration history for later days.

A fixture is skipped for every model when the baseline's own eligibility rule fails, so `n` is identical across models and cohorts. Skipped fixtures are reported separately. Per-cohort metrics cover one league or season file; the pooled block combines predictions with weights proportional to each cohort's count. All metrics use the repository's existing definitions: log loss with a 1e-15 clip, multiclass Brier, ordered ranked probability score and top pick accuracy.

## Files

- `courtpitch/labv2.py`: challenger fitting, prediction, Elo comparator, calibration, walk-forward evaluation.
- `courtpitch/matchlab.py`: baseline panel plus experimental challenger factor block.
- `run_matchlab_v12.py`: local-file and Scout evaluation CLI.
- `data/synthetic_matchlab_v12.csv`: deterministic 120 match offline cohort for CLI smoke runs.
- `tests/test_labv2.py`, `tests/test_matchlab.py`, `tests/test_matchlab_v12.py`: model, panel and CLI tests.

## How to run

Run from the repository root. Tests use the Compose `demo` service with the Python entrypoint:

```sh
docker version
docker compose -p cpmodels run --rm --no-deps --entrypoint python demo -m unittest tests.test_labv2 tests.test_matchlab tests.test_matchlab_v12 -v
```

Run the offline synthetic file evaluation:

```sh
docker compose -p cpmodels run --rm --no-deps --entrypoint python demo run_matchlab_v12.py --data data/synthetic_matchlab_v12.csv --json
```

Run several local league or season files as separate cohorts:

```sh
docker compose -p cpmodels run --rm --no-deps --entrypoint python demo run_matchlab_v12.py --data data/league_en_2025.csv data/league_es_2025.csv
```

Run a cross-league and cross-season evaluation from Team Scout:

```sh
docker compose -p cpmodels run --rm --no-deps --entrypoint python demo run_matchlab_v12.py --scout --leagues en,es --seasons 2026,2025 --json
```

Useful options: `--json` prints the full payload, `--half-life DAYS` changes recency decay, and `--min-calibration N` changes the calibration abstention threshold. The default source when neither `--data` nor `--scout` is given is `data/synthetic_matchlab_v12.csv`, a deterministic 120 match synthetic cohort that exercises the walk-forward eligibility and calibration path.

Local CSV input expects `kickoff` or `date`, `home`, `away`, `home_goals` and `away_goals`, for example the shape of `data/synthetic_matchlab_v12.csv`. Local JSON input accepts a list or an object with `fixtures`, `matches`, `results` or `rows`; records may use `day`, `date` or `kickoff`, `home`/`away` or `team1`/`team2`, and score columns, `score` pairs or a `score` object with `ft`. Rows without final scores are skipped. Scout input uses `courtpitch.scout` season feeds and validates league and season names.

## Limitations

- Calibration is one global temperature per cohort and abstains on short histories. It does not claim per-league or per-horizon calibration.
- Elo is a comparator, not a betting market. No odds or market reference are included in this card.
- Attack and defence strength are single venue-pooled club values with an eight-match prior; lineups, travel, injuries and shot quality are out of scope.
- The fixed rho grid, Elo parameters and half-life are experimental defaults, not tuned on a final holdout.
- Reports should keep synthetic, local and Scout runs separate and should check sample size before claiming that one model beats another.
## Historical walk-forward check

Source: [OpenFootball snapshot](https://github.com/openfootball/football.json/tree/968ca0175b30f684414ef1e71b8aafd840823fc4). Run `python run_matchlab_v12.py --data /benchmark/*.json` with one file per league and season. Copy `{2023-24,2024-25,2025-26}/{de,en,es,fr,it}.1.json` from that snapshot to `/benchmark/<country>-<start-year>.json`. Each season starts from scratch. Of 5,132 scored results, 3,749 were eligible for all models. Training excludes the entire prediction day. These scores describe these files, not a guarantee for future seasons.

| Model | Log loss | Brier | RPS | Accuracy |
| :-- | --: | --: | --: | --: |
| Baseline | 1.015217 | 0.607828 | 0.208804 | 50.01% |
| Challenger without calibration | 1.001257 | 0.598141 | 0.204233 | 51.72% |
| Challenger with calibration when available | 1.004402 | 0.600168 | 0.205003 | 51.72% |
| Elo | 1.013035 | 0.607386 | 0.208784 | 49.77% |

Calibration applied to 2,826 predictions and fell back to raw probabilities for 923. It worsened pooled log loss relative to the raw challenger. Keep the baseline as default pending independent validation.
