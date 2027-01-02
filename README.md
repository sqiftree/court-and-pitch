# Court and Pitch

**Football forecasts you can check after the final whistle.**

[![Offline tests](https://img.shields.io/github/actions/workflow/status/sqiftree/court-and-pitch/offline.yml?branch=main&label=offline%20tests&style=flat-square)](https://github.com/sqiftree/court-and-pitch/actions/workflows/offline.yml) ![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square) [![MIT license](https://img.shields.io/badge/license-MIT-287A55?style=flat-square)](LICENSE)

Court and Pitch is an open-source lab for football analysts who want to know what a model could have predicted *before kickoff*. Estimate the probability of a home win, draw or away win, save the original forecast in SQLite, and compare it with the result later. The offline demo runs on the Python standard library.

[Try the demo](#run-your-first-backtest) · [Freeze a forecast](docs/FORECAST.md) · [Ask the report](docs/ASSISTANT.md) · [Follow a parlay slip](docs/SLIP_LIFECYCLE.md) · [Reproduce the EPL experiment](docs/EPL_EXPERIMENT.md) · [Preview deployment](docs/DEPLOY.md)

## Match Lab v1.0

[Public example](https://sqiftree.github.io/court-and-pitch/v1/) (static snapshot) · [Full application](https://github.com/sqiftree/court-and-pitch/releases/tag/v1.0.0) (Docker)

Compare two clubs in Team scout, then select Predict match. Swap venues to see how home and away records affect the estimates. The [performance page](http://127.0.0.1:8765/performance) explains the 2025/26 holdout: 126 correct top picks from 280 eligible Premier League games. Log loss was 1.066 against 1.103 for league frequencies. These are historical results, not a guarantee.

## Preview the forecast board

Run `docker compose up -d` and open [the local board](http://127.0.0.1:8765/).
Compare home, draw and away probabilities, then open a match report to see its source snapshot.
The demo uses synthetic fixtures and quotes, not live matches. It builds a temporary SQLite ledger
inside the container and mounts the repository read-only. `docker compose down` removes the demo
and discards the draft basket.

### Explore real clubs separately

Open [Team scout](http://127.0.0.1:8765/teams) and select a league and season.
Choose Explore to list clubs, or enter one or two names. Club names stay local. The 2026/27 Premier League
uses [Fantasy Premier League](https://fantasy.premierleague.com/fixtures) fixtures
and team names. [OpenFootball](https://github.com/openfootball/football.json)
provides other seasons and fallback data. The server caches one FPL season and
up to six OpenFootball files in memory in 15-minute windows.

Try [MU vs Brighton](http://localhost:8765/teams?league=en&season=2026&q=MU&vs=Brighton&lab=1#lab).
Match Lab uses independent Poisson scores, venue-specific scoring and concession
rates and an eight-match league-average prior. Each side needs five games at its
respective venue. Simulations pause for missing scores involving either club,
more than two missing scores league-wide or a current league feed over 14 days old.
Historical scenarios use the reported season as a whole, not a pre-match cutoff.
These experimental probabilities have not been calibrated or backtested. No results are inserted into SQLite or passed to the demo model.
Check the latest score date and missing results before reading form or upcoming dates.
This is not a live feed. For offline-only mode start with `COURTPITCH_SCOUT=0 docker compose up -d`.
Outside Compose the feature is disabled unless `COURTPITCH_SCOUT=1`.

## What four seasons of Premier League data bought us

Does a model that knows each team's attack and defence beat one that only knows how often home teams win? On the **380 matches of the 2024/25 Premier League season**, the four-season Poisson model gave better probabilities than a league-wide frequency baseline trained on the same history.

| Model | Training history | Log loss ↓ | Brier score ↓ |
| :--- | :--- | ---: | ---: |
| League outcome frequencies | 4 seasons | 1.0797 | 0.6545 |
| Team attack and defence (Poisson) | 4 seasons | **1.0388** | **0.6254** |

Lower scores are better. We chose the Poisson model from 12 candidates using the **previous season's** log loss. A two-season Dixon-Coles model later scored 1.0236 on the holdout. We kept the original choice: picking a new winner after seeing the results would answer a different question. [See all 12 candidates, data hashes and reproduction commands.](docs/EPL_EXPERIMENT.md)

## Run your first backtest

From the repository root, with Python 3.11 or later:

```sh
python run_baseline.py --json
```

The bundled demo uses 30 synthetic fixtures, so you can run it offline without an API key. These fields come directly from its JSON output:

```json
{
  "synthetic": true,
  "n": 30,
  "kickoff_groups": 10,
  "log_loss": 1.1327887579973928,
  "brier": 0.6888608101676884,
  "rps": 0.22558413468267968
}
```

Open `fixtures` in the output to check the arithmetic yourself. The first three matches kick off together, so each starts with equal odds. After three home wins, the next group gets probabilities of 4/6 for a home win, 1/6 for a draw and 1/6 for an away win. This CLI uses the frequency baseline, not the Poisson experiment above.

## NBA winner baseline

```sh
python run_nba_winner.py --json
```

NBA games have no draw, so the target is home or away win after overtime. The
bundled file `data/synthetic_nba_games.csv` holds 32 invented games (two went to
overtime). With a Laplace prior, `alpha = 1`, an empty history gives 0.5/0.5 and
games sharing a tipoff never see each other's result. On this synthetic cohort
the baseline scores log loss 0.7334 and Brier 0.5390, which is worse than the
constant 0.5/0.5 reference it is now scored against (0.6931 / 0.5000); the
invented scores carry no real signal, so treat it as a pipeline check.
`scripts/nba_alpha_window_sweep.py` repeats that scoring across an alpha and
window grid; no cell beats the floor on this cohort either.
`run_nba_journal.py` replays a synthetic availability journal at one cutoff: a
report published after the cutoff is listed as withheld instead of applied, a
correction names the report it replaces, and a player with no visible report
stays `unknown` rather than out. Those statuses then feed the rotation
allocation. `run_nba_ingest.py` is the step before that: it reads raw dump
files, gives each report a stable identity of source, record and revision,
counts a repeat of a recorded version as a duplicate rather than appending it
again, and quarantines a revision that comes back with different content
instead of letting the later payload overwrite the earlier one. Details in
[docs/NBA_JOURNAL.md](docs/NBA_JOURNAL.md).

Point totals and football goal distributions are not part of this model. Details
in [docs/NBA_WINNER.md](docs/NBA_WINNER.md).

`python3 run_nba_rotation.py` exercises the separate rotation scaffold: a team's
regulation minutes always add up to 240, overtime gets its own pool, a confirmed
absence is not the same as `unknown`, and any timestamped input published after
the cutoff is rejected. It takes synthetic rosters only and makes no accuracy
claim; see [docs/ROTATION.md](docs/ROTATION.md).

## What was known at kickoff?

A match played on Saturday can still be missing from a Sunday forecast if its result hasn't reached the dataset. The forecast CLI checks when each result was **observed**, not just when the match started. For real fixtures, SQLite accepts a new frozen forecast only before the earliest kickoff in the batch. Late synthetic runs are marked as replays.

The [forecast guide](docs/FORECAST.md) walks through a JSON request and its SQLite record. The project has not published a live track record; the EPL results above are a historical backtest.

## Open the match report

The report builder runs the forecast CLI on the bundled sample request, freezes one prediction in SQLite and renders it as a single self-contained HTML file:

```sh
python3 build_demo.py --output-dir build/synthetic-match-report
```

Then open `build/synthetic-match-report/index.html`. The page shows the home, draw and away probabilities for `SYN-UP-U1` next to the cutoff, snapshot hash, prediction ID and schedule revision, so you can compare them with the stored row. It refuses to write into a directory that contains anything other than its own `index.html`, and it stops when the CLI output and the SQLite row disagree.

Because the snapshot is frozen after kickoff, the page labels the run as a synthetic replay and says plainly that it is not an on-time forecast. Late results are listed as excluded from history, and the later schedule revision is shown as not linked to the prediction.

![Desktop match report](docs/screenshots/match-report-desktop.png)

![Phone match report](docs/screenshots/match-report-mobile.png)

## Open the ledger as a small app

`run_app.py` serves the same frozen rows over HTTP, so a reader can click through fixtures instead of reading JSON. It binds loopback only, is read-only, and refuses a public bind unless you ask for it:

```sh
python3 run_forecast.py --input data/synthetic_upcoming.json --as-of 2025-09-01T12:00:00+07:00 --db results.sqlite
python3 run_app.py --db results.sqlite --port 8765
```

Then open `http://127.0.0.1:8765/`. The home screen names the mode and the snapshot it is reading, each fixture links to `/report/<prediction_id>`, and `/api/health`, `/api/fixtures` and `/api/report/<id>` return the same numbers as JSON. `/jobs` reads the job ledger written by `jobs.py` (pass it with `--jobs-db`) and shows each job's state, reason, and snapshots. `/basket` lets you pick outcomes from the latest frozen run and see the combined price, with the draft held in process memory under a cookie and never written to the ledger. Pass `--quotes data/synthetic_quotes.json` to show prices next to each pick. The handler is a pure function, so the tests drive it without a socket and compare every probability against the CLI output for the same prediction. A missing ledger renders an empty state that tells you which command to run instead of guessing. [Full product spec](docs/PRD-v1.md).

## Ask the report a question

Both report pages include a read-only assistant. It answers only from the fields frozen on the page, and every answer lists its sources as links that jump to the exact evidence row. When the report holds no matching field, it says so instead of guessing. The assistant runs entirely in the page, so it works offline and never calls a model.

![Assistant answer with clickable sources](docs/screenshots/assistant-citations.png)

The [assistant guide](docs/ASSISTANT.md) lists the supported questions and how citations are resolved.

## Follow a parlay slip from freeze to settlement

A parlay needs the same audit trail as a single forecast: what was frozen, when, at which quote, and what happened after results were corrected. The slip lifecycle demo freezes a synthetic two-leg slip in SQLite, voids one leg on an abandoned match, settles the remaining leg as won, then applies a corrected official result that turns the slip into a loss. It renders the whole history as one read-only page:

```sh
python3 run_slip.py demo-lifecycle --db build/slips.sqlite --output-dir build/synthetic-parlay-slip --json
```

The demo prints the slip ID (`800553ab...` in the bundled scenario), the frozen cutoff `2025-09-01T05:00:00+00:00`, the original combined quote `3.00`, and the revision history: pending, won at `2.00`, then lost. Open `build/synthetic-parlay-slip/index.html` and the page shows the same numbers, with each result revision linked to the one it supersedes.

Frozen rows never change. Corrections append a new revision instead of editing history, a voided match is settled at factor 1.00 rather than counted as a loss, and the page refuses to multiply marginal probabilities into a joint win probability: without a dependence model it only shows the possible range. The [slip lifecycle guide](docs/SLIP_LIFECYCLE.md) covers freeze, drift acknowledgement, settlement and replay.

![Desktop slip report](docs/screenshots/slip-report-desktop.png)

![Phone slip report](docs/screenshots/slip-report-mobile.png)

The public preview publishes both reports as one two-page site: [match report](https://sqiftree.github.io/court-and-pitch/) and [slip report](https://sqiftree.github.io/court-and-pitch/slip.html). Build it locally with `python3 tools/build_site.py --output-dir dist`; the script runs both builders and adds a navigation bar between the pages. See the [deployment guide](docs/DEPLOY.md).

## The next experiment

Does knowing a starter is unavailable improve on team ratings alone? To test it, we need a public availability report timestamped before the forecast, an estimate of the player's minutes, and a plausible replacement. A lineup announced later cannot count as an input. The NBA research track asks a related question about rotations and possessions; it does not yet have a forecasting model.

If you have a timestamped source or a model to compare on the same fixtures, start with the [contribution guide](CONTRIBUTING.md). The [research notes](docs/RESEARCH.md) and [project milestones](docs/PRD.md) cover the open questions. Run the offline test suite with `python -m unittest discover -s tests -v`.

## More documentation

- [Job pipeline](docs/JOBS.md): the deterministic five-stage job that records every decision in SQLite before publishing.
- [Source catalog](docs/SOURCE-CATALOG.md): candidate data sources, their licences, and how to check whether two of them overlap.
- [Web source pilot](docs/WEB-PILOT.md): reading a pre-match preview and a post-match analysis without turning them into invented numbers.
- [M4 work session](docs/M4-AGY-TASK.md): the freeze, settle and replay task list used for that milestone.
- [M5 assistant note](docs/PR-m5-assistant.md): what the read-only report assistant answers and where it abstains.
