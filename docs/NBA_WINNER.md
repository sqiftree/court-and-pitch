# NBA winner baseline

This slice adds the first NBA model named in the PRD: a chronological home/away
class-frequency baseline with a positive prior. NBA results have no draw, so the
target is home win (H) or away win (A) after overtime. Point totals are not
modeled and football goal distributions are not reused here.

## Requirement

PRD M3 acceptance criteria covered by this slice:

- Winner baseline uses class frequencies with a positive prior.
- NBA winner is home/away including overtime.
- Tests cover normal, boundary, missing, and adversarial cases.
- Synthetic fixtures are clearly labeled while licensed data is unavailable.
- The football default is untouched.

Rotation allocation (M3, already merged) stays separate. The rotation journal
and pre/post-match report are not part of this PR.

## Data and permissions

The only bundled data is `data/synthetic_nba_games.csv`: 32 invented games
between six invented teams, random-looking scores, two overtime games. All
records are fiction and can be regenerated or replaced freely.

No real NBA results are committed. A real ingestion would need a licensed
source with an explicit right to store results, plus a collection timestamp
per final. Until that exists the milestone is limited to the synthetic sample
and its tests.

Real CSV requirements (enforced by `load_games`):

- header: `game_id,tipoff,home,away,home_points,away_points,periods`
- `tipoff` is ISO 8601 with a UTC offset; naive timestamps are rejected
- unique `game_id`; home and away must differ and be non-blank
- whole numbers, points >= 0, `periods` >= 4
- final score cannot be tied; NBA games always end with a winner, overtime
  included

## Model card

**Model.** Additive (Laplace) smoothed frequencies over the two outcomes,
`p(o) = (count(o) + alpha) / (total + 2 * alpha)`, `alpha = 1.0` by default.
An empty history returns 0.5/0.5.

**Features.** Past final results only (H or A), counted from tipoff. No team
names, no points, no rest days, no lineups, no home/away splits beyond the
outcome label itself.

**Time boundaries.** Games are ordered by tipoff instant (UTC offset aware).
A prediction for a game uses finals of games with a strictly earlier tipoff.
Games that share one tipoff form a simultaneity group: they receive the same
probabilities from earlier games only, and their results enter the history
together afterwards. `window=N` keeps only the N most recent results.

**Cohort.** The bundled cohort is 32 synthetic games, 16 tipoff nights, 2 per
night, 2 overtime games, 18 home wins. It is not a sample of real NBA games.

**Performance on the synthetic cohort** (`python run_nba_winner.py --json`):

| Metric | Baseline | Constant 0.5 |
| :--- | ---: | ---: |
| Log loss | 0.7334 | 0.6931 |
| Brier | 0.5390 | 0.5000 |
| Accuracy | 0.3750 | n/a |
| Home win rate | 0.5625 | n/a |

The frequency baseline scores worse than a coin flip on the synthetic sample.
That is expected: the invented scores carry no real home advantage pattern.
The numbers are a smoke test of the pipeline, not evidence of skill.

**Failure modes.**

- Small samples: with `alpha = 1` a few early upsets move probabilities a lot.
- The model is memoryless about teams: it cannot know injuries, back-to-backs,
  or roster changes.
- No freshness control: `window` limits count, not age, so a long offseason gap
  is not treated differently from a two-day rest.
- The default `alpha` was not chosen by tuning; changing it needs the same
  validation discipline as football (no default change because one fold wins).
- Overtime is treated like any other result; it is not modeled as a separate
  process because totals are out of scope.

## Alpha and window sweep

`scripts/nba_alpha_window_sweep.py` scores every `alpha` in `(0.5, 1.0, 2.0, 4.0)`
against every `window` in `(all, 10, 20)` on the same games, with the same
walk-forward code and the same metric functions as `run_nba_winner.py`. The
constant reference floor is recomputed in the same run.

```sh
python scripts/nba_alpha_window_sweep.py
python scripts/nba_alpha_window_sweep.py --json
```

On the synthetic cohort no cell beats the floor: the best log loss is 0.7127 at
`alpha = 4`, `window = all`, still above 0.6931. Higher `alpha` pulls the
frequencies back toward 0.5, which is the right direction when the history holds
no real home advantage pattern. That is a property of the invented data, not
evidence that `alpha = 4` is a better default. A window helps a little because
it caps how stale a single result can get, but at 32 games the window is also
just discarding data.

The grid is deliberately coarse and the script says so in its own output: tuned
defaults need licensed results and a validation split, not 32 invented games.
The 13 tests in `tests/test_nba_alpha_window_sweep.py` pin the grid size, the
determinism, the default cell matching `run_nba_winner.py`, and the honest case
(nothing beats the floor).

## Cases that would break the claim

- A dataset where tipoffs are stored naive or in mixed offsets without offsets:
  rejected by the loader rather than guessed.
- Games rescheduled to share a tipoff after the fact: handled as one group, so
  neither game sees the other, which is conservative.
- A real league feed with ties (for example an abandoned game scored 0-0):
  rejected; such rows need an explicit void policy before ingestion.
- Claiming anything about real NBA accuracy from the bundled numbers.

## Offline commands

```sh
python -m unittest tests.test_nba_winner -v
python run_nba_winner.py
python run_nba_winner.py --json
python run_nba_winner.py --alpha 2 --window 10 --json
python -m unittest discover -s tests
```

## Test results

- `tests.test_nba_winner`: 40 tests, OK (loader rejection cases, overtime,
  smoothing, simultaneity, timezone ordering, window, hand-computed metrics
  and evaluation, constant reference comparison, CLI determinism and labeling).
- Full suite: `Ran 341 tests ... OK` after this slice (333 before).

## Constant reference

`run_nba_winner.py` now scores a constant 0.5/0.5 forecast on the exact same
games, with the same metric code, and prints it next to the model. On the
bundled synthetic cohort the model scores log loss 0.7334 against a reference
of 0.6931 (Brier 0.5390 against 0.5000), so the CLI says plainly that the
cohort has no signal over the reference. The number is a floor, not a target:
beating 0.5 on 32 invented games still proves nothing about real NBA
outcomes. `--json` exposes `reference_probability`, `reference_log_loss`,
`reference_brier` and `beats_reference`.

## Files

| File | Contents |
| :--- | :--- |
| `courtpitch/nba/winner.py` | `Game`, strict CSV loader, smoothed probabilities, walk-forward |
| `courtpitch/nba/evaluate.py` | log loss, Brier, calibration bins, cohort evaluation |
| `courtpitch/nba/rotation.py` | 240-minute regulation allocation, overtime pool, leakage gates ([docs/ROTATION.md](ROTATION.md)) |
| `run_nba_winner.py` | CLI, text and JSON, synthetic flag |
| `data/synthetic_nba_games.csv` | 32 invented games |
| `tests/test_nba_winner.py` | unit and CLI tests |
| `docs/ROTATION.md` | rotation rules, limits and what the tests do not prove |
| `docs/NBA_WINNER.md` | this document |
