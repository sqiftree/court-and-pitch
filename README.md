# Court and Pitch

**Football forecasts you can check after the final whistle.**

[![Offline tests](https://img.shields.io/github/actions/workflow/status/sqiftree/court-and-pitch/offline.yml?branch=main&label=offline%20tests&style=flat-square)](https://github.com/sqiftree/court-and-pitch/actions/workflows/offline.yml) ![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square) [![MIT license](https://img.shields.io/badge/license-MIT-287A55?style=flat-square)](LICENSE)

Court and Pitch is an open-source lab for football analysts who want to know what a model could have predicted *before kickoff*. Estimate the probability of a home win, draw or away win, save the original forecast in SQLite, and compare it with the result later. The offline demo runs on the Python standard library.

[Try the demo](#run-your-first-backtest) · [Freeze a forecast](docs/FORECAST.md) · [Reproduce the EPL experiment](docs/EPL_EXPERIMENT.md) · [Preview deployment](docs/DEPLOY.md)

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
  "brier": 0.6888608101676884
}
```

Open `fixtures` in the output to check the arithmetic yourself. The first three matches kick off together, so each starts with equal odds. After three home wins, the next group gets probabilities of 4/6 for a home win, 1/6 for a draw and 1/6 for an away win. This CLI uses the frequency baseline, not the Poisson experiment above.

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

## The next experiment

Does knowing a starter is unavailable improve on team ratings alone? To test it, we need a public availability report timestamped before the forecast, an estimate of the player's minutes, and a plausible replacement. A lineup announced later cannot count as an input. The NBA research track asks a related question about rotations and possessions; it does not yet have a forecasting model.

If you have a timestamped source or a model to compare on the same fixtures, start with the [contribution guide](CONTRIBUTING.md). The [research notes](docs/RESEARCH.md) and [project milestones](docs/PRD.md) cover the open questions. Run the offline test suite with `python -m unittest discover -s tests -v`.