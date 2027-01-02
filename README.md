# Court and Pitch

Compare football clubs, swap home and away, and see how the odds of each score change. Then check how the model performed on past matches.

[**Try Match Lab**](https://sqiftree.github.io/court-and-pitch/v1/) · [Run locally](#run-locally) · [Model performance](https://sqiftree.github.io/court-and-pitch/v1/performance.html) · [Release notes](https://github.com/sqiftree/court-and-pitch/releases/tag/v1.0.0)

[![Offline tests](https://img.shields.io/github/actions/workflow/status/sqiftree/court-and-pitch/offline.yml?branch=main&label=offline%20tests&style=flat-square)](https://github.com/sqiftree/court-and-pitch/actions/workflows/offline.yml) ![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square) [![MIT license](https://img.shields.io/badge/license-MIT-287A55?style=flat-square)](LICENSE)

[![Match Lab: Man Utd vs Brighton, outcome probabilities and a six by six score grid](docs/screenshots/match-lab.png)](https://sqiftree.github.io/court-and-pitch/v1/)

**Why is 1:1 the most likely score if Brighton are favourites?** A draw at 1:1 is just one scoreline. Brighton's win probability combines every score where they finish ahead. [Swap venues](https://sqiftree.github.io/court-and-pitch/v1/swap.html) to see how the estimates change.

## Run locally

The public preview shows a fixed matchup. To search other clubs, run this from the repository root with Docker Compose:

```sh
docker compose up -d
```

- **[Team Scout](http://localhost:8765/teams)** uses online season results. Pick a league and season, enter two clubs, then select **Explore** and **Predict match**. [Try MU vs Brighton](http://localhost:8765/teams?league=en&season=2026&q=MU&vs=Brighton&lab=1#lab).
- **[Forecast board](http://localhost:8765/)** uses synthetic fixtures and quotes. Open a match report to inspect the data saved before kickoff. The demo database is temporary and separate from Team Scout.

- **[Match Lab v1.2](MATCHLAB_V1_2.md)** compares the original baseline with experimental alternatives. See the historical walk-forward scores and calibration limits.
- **[Backtest](http://localhost:8765/backtest)** uses synthetic fixtures by default and compares forecasts on shared fixtures with scores, calibration and coverage.
- **[Basket](http://localhost:8765/basket)** keeps drafts separate from the ledger. [Enable local writes](docs/SLIP_LIFECYCLE.md) to freeze a slip and record settlement revisions.
- **[Ask](http://localhost:8765/ask)** answers questions about a saved forecast. Try “What is the cutoff and snapshot hash?” and follow the evidence link back to the report. Questions outside the saved record get no estimate.
- **[Jobs](http://localhost:8765/jobs)** shows snapshot status and failed sources when a job ledger is attached. The default demo has no scheduler.

For the offline board only, start with `COURTPITCH_SCOUT=0 docker compose up -d`. Stop with `docker compose down`. This discards the demo ledger and draft basket.

![Team Scout showing the league, season, club filters and a missing score warning](docs/screenshots/team-scout.png)

<details>
<summary>Data sources, freshness and model limits</summary>

Club names stay local. The 2026/27 Premier League
uses [Fantasy Premier League](https://fantasy.premierleague.com/fixtures) fixtures
and team names. [OpenFootball](https://github.com/openfootball/football.json)
provides other seasons and fallback data. The server caches one FPL season and
up to six OpenFootball files in memory in 15-minute windows.

Match Lab uses independent Poisson scores, venue-specific scoring and concession
rates and an eight-match league-average prior. Each side needs five games at its
respective venue. Simulations pause for missing scores involving either club,
more than two missing scores league-wide or a current league feed over 14 days old.
Historical scenarios use the reported season as a whole, not a pre-match cutoff.
The estimates are not calibrated. Team Scout does not write results to SQLite. Check the latest score date and missing results before comparing clubs. Outside Compose, set `COURTPITCH_SCOUT=1` to enable online lookup.

</details>

## How did Match Lab perform?

On the 2025/26 Premier League holdout, the model's top pick matched the result in **126 of 280 eligible games (45%)**. Log loss measures the probabilities assigned to actual results, not just the top picks. Lower is better: **1.066** for Match Lab versus **1.103** for league frequencies. This comparison covers one season.

[![Premier League holdout: hit rate, model log loss and reference log loss](docs/screenshots/performance.png)](https://sqiftree.github.io/court-and-pitch/v1/performance.html)

## Documentation

- **Start here:** [Backtests and report screenshots](docs/WALKTHROUGH.md) · [Freeze a forecast](docs/FORECAST.md) · [Ask the report](docs/ASSISTANT.md)
- **Reproduce results:** [Four-season EPL experiment](docs/EPL_EXPERIMENT.md) · [Source catalog](docs/SOURCE-CATALOG.md) · [Web source pilot](docs/WEB-PILOT.md)
- **Run the pipeline:** [Jobs](docs/JOBS.md) · [Slip lifecycle](docs/SLIP_LIFECYCLE.md) · [Static deployment](docs/DEPLOY.md)
- **Basketball research:** [NBA winner baseline](docs/NBA_WINNER.md) · [Journal](docs/NBA_JOURNAL.md) · [Rotations](docs/ROTATION.md)
- **Contribute:** [Guidelines](CONTRIBUTING.md) · [Research questions](docs/RESEARCH.md) · [Product scope](docs/PRD-v1.md)

<details>
<summary>Earlier milestones and design notes</summary>

[Roadmap](docs/PRD.md) · [Freeze and replay](docs/M4-AGY-TASK.md) · [Report assistant](docs/PR-m5-assistant.md)

</details>
