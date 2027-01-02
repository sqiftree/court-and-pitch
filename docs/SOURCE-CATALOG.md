# Source catalog and English league pilot

## Interactive data boundaries

Team Scout requests [OpenFootball season JSON](https://github.com/openfootball/football.json) for England, Spain, Germany, Italy and France. For England 2026/27 it first tries [Fantasy Premier League](https://fantasy.premierleague.com/fixtures) and falls back to OpenFootball. These are changing feeds, not immutable training sets. The cache uses 15-minute windows. Missing scores do not count as draws. Match Lab labels simulations separately from stored predictions. Do not redistribute FPL responses or assume the OpenFootball license applies to them.

Ask reads the selected forecast from SQLite, never the online feed. POST `prediction_id` and `question` as JSON to `/api/ask`. Check `abstain` before interpreting `answer`; `citation_links` point back to the stored report. Jobs exposes source names for failed snapshots, not source payloads.

## Initial decisions

Use league results for the baseline and event data for player experiments. Do not join two sources based only on team names: check competition, season, date, player identity, and the overlap of matches. The [Opta prediction pilot and UEFA analysis](WEB-PILOT.md) stay separate from the training data.

## Reference repos

* **openfootball/football.json**: scores for the baseline; repo license CC0-1.0.[1] The pilot uses a [fixed-version file](https://raw.githubusercontent.com/openfootball/football.json/e6744429ee395bc86f247348c6184bb08d4eb361/2023-24/en.1.json), SHA-256 `03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0`.
* **StatsBomb Open Data**: JSON for competitions, matches, lineups, and events with match IDs.[2] A candidate for shots and pressures from previous matches. Check attribution and data terms before publishing; do not assume every season is fully available.
* **socceraction**: SPADL, xT, and VAEP implementations for valuing player actions, MIT-licensed code.[3] An action-value model is not a ready-made match outcome predictor. Fit action valuers only on the training period.

## Kaggle options

* **European Soccer Database**: top leagues in 11 countries, seasons 2008 through 2016, FIFA attributes, lineups, and results; some players are missing.[4] Priority for club experiments: start with one league and compare on the same matches. Ratings dated before a match may be tested with a conservative lag; without evidence of the announcement time, do not use the target match's actual XI. The source's licensing has not been audited.
* **International Football Results**: men's national teams since 1872, results and scorers, CC0. Scores may include extra time but not penalty shootouts.[5] Keep separate from club models and do not use as 90-minute labels without verifying duration.
* **NBA Games Data**: `games.csv` for matches and `games_details.csv` for per-game player statistics.[6] Candidate for the NBA track: estimate minutes from previous appearances, not the target match's actual minutes. Check season coverage, missing minutes, and usage rights before importing.

## Computed pilot results

EPL 2023/24: 380 matches; home/draw/away result counts = 175/82/123. To replicate, sort by date and start the H/D/A counts at (1,1,1). For each match, each outcome probability is its running count divided by the running total; add all results from that date only after every match on that date has been scored. Mean −ln(p of the actual result) = **1.0667**, compared with **1.0986** for uniform probabilities. Lower is better. This is a retrospective replay of one season, not a frozen forecast or evidence about player features. Kaggle has not been imported and no raw data has been copied into the repo.

## Sources

[1] https://github.com/openfootball/football.json
[2] https://github.com/hudl/open-data
[3] https://github.com/ML-KULeuven/socceraction
[4] https://www.kaggle.com/datasets/hugomathien/soccer
[5] https://www.kaggle.com/datasets/martj42/international-football-results-from-1872-to-2017
[6] https://www.kaggle.com/datasets/nathanlauga/nba-games
