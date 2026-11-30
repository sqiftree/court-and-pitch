# Research Foundations

A literature synthesis for the Court and Pitch implementation. This document explains the published evidence, the assumptions borrowed, the limits that must be acknowledged, and the mapping to components and tests in the repository. It contains no predictions and does not replace `docs/PRD.md`; the data contract and milestone gates remain in the PRD.

How to read it: `[n]` refers to a source in the **Sources** section. Quoted statistics are the numbers the authors reported on their data, not our replication. Claims without a source are marked `[unverified]`, and claims not tested in this repository must not be presented as our findings.

## 0. Summary that changes build decisions

1. The betting market is the strongest comparator, not just an extra baseline. On 15,181 English league matches, an Elo model reached log loss 1.4995 while the best market odds reached 1.4910, and the gap is significant.[3] Any claim that "our model is good" must be stated relative to the market figure on the same cohort.
2. Player information is not a substitute for team rating. Team ratings and player ratings produce roughly equivalent forecast quality, but a model with both as covariates is significantly better than a model with either alone.[12] The experiment therefore needs four arms: team, player, team+player, and a frequency baseline.
3. Player plus-minus ratings must not be used raw as individual features. RPM correlates with teammate quality and does not control for complementary effects, so its authors conclude that RPM is unsuitable for out-of-sample prediction.[18]
4. Score dependence exists; it is small but real. An independent Poisson model is reasonably accurate, and a bivariate model with correlation 0.2 performs better.[1] The dependence structure used in industry (Dixon–Coles) remains a reference, but its assumptions are not always grounded, and alternatives based on conditional distributions offer practical improvements.[5]
5. Parlay legs within one match are not independent. In American college football, favourite teams that cover the spread are more likely to go over the total, and sportsbooks restrict same-game parlays precisely because of this correlation.[31] Multiplying marginal probabilities is an assumption that must be stated explicitly, not a default.
6. The primary metric remains log loss, but a decision must not rest on one score alone. Log loss is strictly proper,[25] whereas RPS, which is popular for 1X2, is criticized because its non-local property and distance sensitivity add no value, and it loses to the ignorance score in simulation.[27] RPS is used as an ordinal diagnostic, not as the basis for model selection.

## 1. Questions tested and targets kept separate

The first experiment is a predictive-operational question: does player information improve win/draw/loss probabilities compared with a model that knows only teams, at the same horizon and cohort? The literature supplies three things to answer it: the form of the score model, how to measure player ratings, and evidence that player availability information is associated with team performance. Much of the evidence on sports forecast quality actually comes from tests of betting market efficiency because the number of observations is large; the review by Stekler et al. notes that the characteristics of the forecasts themselves are rarely the focus of research.[9]

The literature also forces targets apart. A goals model, a 1X2 result, and corners are three different objects; 1X2 is derived from a joint score distribution, while corners have no established reference model in the literature examined `[unverified]`. For the NBA, the unit of analysis is the possession and the lineup, not goals, so a football model must not be copied onto basketball points.[15]

## 2. Football: from scores to probabilities

### 2.1 Score models and within-match dependence

Maher (1982) modelled home and away goals as Poisson with attack and defence strength parameters per team plus a home effect. Goodness-of-fit tests showed that independent Poisson was reasonably accurate, but a bivariate Poisson model with correlation 0.2 improved on it.[1] This means the independence assumption for scores is a simplification with a cost, not a structural truth.

Dixon and Coles (1997) added time decay and a correction for low scores, then used it to exploit market inefficiencies in 1995-96.[2] This model became an industry reference, but Petretta et al. (2024) show that the dependence assumptions routinely used do not always have a strong basis; they propose more flexible marginal and conditional specifications, validate them on five European leagues, and report practical gains in several betting scenarios.[5]

Build implication: a goals model must produce a joint score distribution, not two independent marginals multiplied together. 1X2 probabilities are computed by summing grid cells in the win/draw/loss regions, with the tail mass limit reported, as required by the PRD. Within-match dependence also means "home win" and "over 2.5" probabilities must not be multiplied when forming a same-game parlay.

### 2.2 Team ratings: Elo, the market, and the ceiling

Hvattum and Arntzen (2010) used Elo differences in an ordered logit regression on 15,181 matches. The Elo model beat a goals model (GOD) and frequency, but still lost to market odds: log loss 1.4995 versus 1.4910 for maximum odds and 1.4917 for average odds; Brier 0.6256 versus 0.6217.[3] They also note that loss functions distinguish methods better than economic measures such as betting return.[3]

Build implication: market odds, when available and stored with timestamps, are a required comparator in the evaluation table. But the market is not perfectly efficient either: the UK fixed-odds market shows a favourite-longshot bias in both results and scores,[7] and the European 1X2 market still shows the same bias pattern while the Asian handicap market can produce efficient predictions under a new mapping methodology.[8] The market is therefore a benchmark, not an oracle.

In the 2017 Soccer Prediction Challenge, the best-performing entry was a simple k-NN built on rating features (mean RPS 0.2054); the authors conclude that the key to success lay in how well domain knowledge was encoded into features, not in algorithm complexity.[4] This is an additional reason to invest effort in player availability and role features before adding model capacity.

### 2.3 Player information: ratings, lineups, and availability

Arntzen and Hvattum (2021) compared Elo team ratings with plus-minus-based player ratings. Player ratings were computed from the starting lineup, then used as a covariate for the difference in average player ratings. The result: no significant difference between the ordered logit and competing risk models for pre-match prediction; team ratings and player ratings were roughly equivalent; the combination of both was significantly better.[12] This is the most directly relevant result for the repository's first experiment, and also a warning: the player information effect appears when combined, not when replacing team ratings.

Hvattum (2020) developed a football plus-minus split into offensive and defensive contributions, so that player ratings do not merely reflect aggregate team results.[11] For the build, this means player ratings should have separate components (offensive/defensive or by role), not one global scalar.

Hägglund et al. (2013) followed 24 professional teams in nine countries over 11 seasons (155 team-seasons) and recorded 7,792 injuries over 1,026,104 hours of exposure. Lower injury burden and higher player availability were associated with better league position and points per match; average availability was 86%.[10] This evidence is at season level, not match level, so it does not automatically mean "player X being absent lowers tomorrow's win probability". It does validate the direction of availability features and provides baseline numbers for a prior.

Wunderlich et al. (2021) analyzed more than 40,000 matches before and during the pandemic, including more than 1,000 professional matches without spectators. Referee bias due to crowds disappeared, home dominance declined, but the home advantage itself fell only insignificantly.[6] This means the home effect is not solely about spectators and must not be modelled as an eternal constant; it needs a time or competition parameter.

### 2.4 Player valuation: market value is not availability

Tunaru et al. (2005) modelled player value as a contingent claim on a performance index, with injury as a Poisson jump process, and showed that value depends on the club because of club revenue and the team's total performance points.[13] Herm et al. (2014) showed that online community market valuations are strong predictors of actual transfer fees, and can be explained by two blocks of determinants: direct talent and judgments from external sources.[14]

Build implication: market value is useful as a quality prior when player minutes are scarce, but it is not an availability feature and not an exogenous variable. Player value changes with club, contract, and public attention; including it without a timestamp and without club normalization would leak future information.

## 3. NBA: possessions, lineups, and player value

Kubatko et al. (2007) laid out the foundations of basketball analysis: the possession as the unit, offensive/defensive efficiency per 100 possessions, pace adjustment, the Four Factors, and plus-minus.[15] For the build, this sets the units: an NBA model predicts the winner and the points distribution in possession units, not with goal parameters.

Deshpande and Jensen (2016) evaluated player impact through win probability, using a Bayesian regression that controls for the other players on the court; this approach separates performance while the game is still open from garbage time.[16] Grassetti et al. (2021) extended adjusted plus-minus to the lineup level with Bayesian regularization, combined several box score statistics, and estimated lineup synergy effects on 240 Euroleague matches.[17] Implication: NBA rotation must be modelled as an allocation of minutes and lineups, not as a sum of independent player minutes; 240 minutes per team is a constraint, and two absent starters must not receive the same replacement twice.[17]

Ghimire et al. (2020) tested the validity of RPM and found a strong correlation with teammate quality and an inability to control for complementarity; their explicit conclusion is that RPM is unsuitable for out-of-sample prediction.[18] Hoffer and Pincin (2020) used individual point spread values from Las Vegas sportsbooks as marginal product estimates and found results consistent with PER, win shares, and VORP.[19] Both mark a limit: player value metrics are retrospective summaries or market prices, not clean causal inputs for predicting the next match.

Yeh et al. (2022) developed a calibration surface for continuously updated win probability forecasts and applied it at ESPN. ESPN forecasts were well calibrated and better than a naive model, but not significantly better than a simple logistic regression using only relative team strength and the running score difference.[20] For the NBA, this suggests a simple, well-calibrated in-game baseline before adding features.

Sarlis and Tjortjis (2024) report peak NBA player performance at ages 27-29 and highest salaries at 29-34, with musculoskeletal injuries accounting for about half of health costs.[21] These figures are used as a prior for age curves in minutes and value, not as match-level features.

## 4. Scoring and calibration

Brier (1950) introduced the quadratic score for probabilistic forecasts,[22] and Murphy (1973) decomposed it into uncertainty, reliability, and resolution.[23] This decomposition matters operationally: a model can win on Brier through resolution (being willing to distinguish matches) while remaining miscalibrated, and a reliability plot per class shows that problem directly.

Dawid (1982) defined calibration: among events assigned a 30% probability, the long-run proportion that occurs is 30%.[24] Gneiting and Raftery (2007) formalized propriety: a proper score forces the forecaster to be honest, and a strictly proper score gives a unique optimum; the log score and Brier are included, as is CRPS for distribution forecasts.[25]

For the ordinal 1X2 target, Constantinou and Fenton (2012) argue that RPS is the right score because it respects the order of outcomes,[26] but Wheatcroft (2021) disputes the value of non-locality and distance sensitivity: in two simulations, the ignorance score (log loss) beat RPS and Brier.[27] This disagreement is not settled by our data; the PRD therefore sets log loss as the primary metric, multiclass Brier as a companion, and RPS only as an ordinal diagnostic. Model selection must not switch metrics after holdout results are seen.

Calibration must be treated as a model in its own right. Kull et al. (2017) show that logistic calibration can make an already calibrated classifier worse, and propose beta calibration, which contains the identity function and performs better across classifiers.[28] For the build: fit calibration only on past data within the walk-forward, store it as a model version, and report its slope/intercept. For binary legs (over/under, handicap), beta calibration is the default; isotonic only when the number of samples per bin is sufficient.

## 5. Dependence and parlays

### 5.1 Within one match

Score dependence already appears in the basic model: correlation 0.2 in Maher's bivariate Poisson,[1] the Dixon-Coles low-score correction,[2] and the conditional specification of Petretta et al.[5] This means the joint probability of "match result" and "total goals" must be computed from the same joint distribution, not from two separate models multiplied together.

### 5.2 Across legs within one match

Davis et al. (2018) documented correlated parlays in college football: when the favourite covers the spread, the game is more likely to go over the total; sportsbooks restrict same-game parlays to prevent exploitation, and the authors judge that restriction to be overly conservative commercially.[31] This evidence is enough to reject the default independence assumption for same-game parlays, although the direction and size of the correlation depend on the sport and the pair of markets.

### 5.3 Across matches within one ticket

For legs from different matches, we found no source that measures residual dependence after team, referee, and schedule conditions are taken into account `[unverified]`. The simulator must therefore distinguish three modes: explicit independence, dependence with a joint model, and not estimable. For the last mode, show Fréchet bounds, not a fake joint number.

### 5.4 Mathematical language for dependence

A copula separates the marginals from the dependence structure: a function that joins a multivariate distribution to its one-dimensional margins.[29] For binary variables, the class of joint distributions is far richer than linear correlation suggests, and multivariate Bernoulli dependence structures have their own characterization.[30] This is the technical reason why "correlation 0.3" alone is not enough to describe a parlay made of several binary markets; the simulator needs to store a joint probability matrix or a generative model, not a single correlation number.[30]

The Fréchet bounds used in the PRD, `[max(0, Σp − (n−1)), min(p)]`, use only the marginals. The bounds are valid but wide; they are useful for stating "we do not know", not for estimating a ticket price.

### 5.5 Why this is a lesson, not a betting strategy

Kelly (1956) derived optimal capital growth when probabilities are known and odds are fair, and generalized it to arbitrary odds.[32] This repository does no staking. Kelly is used only to explain two things: an apparently large edge can disappear through variance, and multiplying marginals gives an edge with the wrong sign when legs are correlated. Positive correlation makes the true joint probability higher than the product, negative correlation makes it lower.

## 6. Assumptions and limits

| Assumption | Basis | What invalidates it | Build mitigation |
|---|---|---|---|
| Home/away scores are independent | Independent Poisson "reasonably accurate"[1] | Real score correlation; bivariate model is better[1] | Joint distribution + low-score correction; test residual dependence |
| Team ratings are stationary within a season | Elo as a summary of results[3] | Promotion/relegation, coaching changes, transfer windows | Time decay, league prior for promoted teams |
| Player ratings measure individual quality | Plus-minus divides team credit[11] | Teammate quality contamination; complementarity[18] | Lineup-level ratings, regularization, out-of-sample tests |
| Season-level player availability applies at match level | Injury burden vs league position association[10] | Match effects are much smaller than season effects | Per-match status features; recalibration; no causal claims |
| Home advantage is stable | Home advantage persists without spectators[6] | Format changes, competition, pandemic | Parameters per competition/time; drift tests |
| The market is a near-correct benchmark | Market beats the Elo model[3] | Favourite-longshot bias[7][8] | Compare on the same cohort; never use odds as labels |
| Model calibration holds at other horizons | Calibration depends on score and data[28] | Score distribution changes across horizons | Fit calibration per horizon and per league; store versions |
| Parlay legs are independent | No basis for a default | Spread-total correlation is demonstrated[31] | Explicit mode; bounds when not estimable |

Additional limits that must be written in experiment reports:

- All performance evidence comes from European leagues or the NBA; there is no guarantee it transfers to Indonesian leagues or competitions with thinner data `[unverified]`.
- Hägglund et al. measured association, not causal effect; teams with many injuries may also be teams with poor squad depth.[10]
- Dixon-Coles reported positive returns in 1995-96, not proof that the strategy is still profitable today; this repository must not claim profit.[2]
- We found no source for the corner target; corner models must be treated as exploration without a literature claim `[unverified]`.

## 7. Build and test map

This table connects literature claims to components that already exist (`courtpitch/`) or are planned, and to tests that must fail first.

| Component | Claim tested | Implementation | Tests | Pass criteria |
|---|---|---|---|---|
| `courtpitch/evaluate.py` | Log loss is strictly proper; Brier = sum of multiclass squares[25][22] | `log_loss`, `brier` already exist; add `rps` and `reliability_table` | `tests/test_evaluate.py` (existing) + `test_rps_matches_hand_computed`, `test_reliability_bins_report_counts` | Values match hand calculation; empty bins are not reported as 0 |
| `courtpitch/baseline.py` | Smoothed frequency baseline with prior; simultaneous matches do not see each other | Existing, walk-forward per kickoff | `tests/test_baseline.py` (existing) | Changing future results does not change old distributions |
| Goals model + 1X2 | Poisson with attack/defence + home; score dependence[1][2][5] | `courtpitch/models/poisson.py` (new): team parameters, low-score correction, score grid with tail limit | `test_grid_mass_within_tolerance`, `test_low_score_correction_changes_only_low_scores` | Grid mass ≥ 1−ε; 1X2 = sum of cells; no mass silently discarded |
| Player ablation | Team vs player vs combined[12] | Three PRD stages (team → +availability → +role) plus a "player only" arm; identical cohort/horizon | `test_ablation_uses_identical_fixtures`, `test_player_features_respect_cutoff` | Differences reported with bootstrap CI per week block; post-match features rejected |
| Player provenance | Status must be available before the cutoff; official lineups must not leak | `observation` + `snapshot` in the PRD; league adapters | `test_late_observation_excluded`, `test_replay_twice_same_ids` | Identical replay; incomplete snapshots are not published |
| NBA baseline | Possessions, efficiency, 240 minutes, overtime[15][16][17] | `courtpitch/nba/rotation.py`: constrained minutes allocation, lineup-level ridge/Bayesian | `test_minutes_sum_to_240`, `test_overtime_is_separate_process`, `test_two_absences_do_not_double_allocate` | Constraints valid; unknown status ≠ out |
| Calibration | Beta calibration is safer than logistic[28]; calibration measured per bin[24][23] | `courtpitch/calibration.py`: fit on train fold, transform on test fold | `test_calibration_fit_only_on_past`, `test_beta_recovers_identity_on_calibrated_input` | Slope/intercept reported; no fitting on holdout |
| Parlay simulator | Same-match legs are dependent;[31] Fréchet bounds[29][30] | `courtpitch/parlay.py`: independent/dependent/not estimable modes; joint from match grids | `test_home_win_and_home_scores_implies_home_win`, `test_home_win_and_away_win_is_zero`, `test_void_leg_removed`, `test_bounds_when_dependence_unknown` | No joint number when dependence is unknown; contradictions = 0 |
| Report | Market as benchmark;[3] metrics per target | `courtpitch/report.py`: tables per model, per target, coverage, paired delta | `test_report_separates_targets`, `test_market_benchmark_on_same_cohort` | Targets not merged; market baseline appears on the same intersection |

Additional gates for M2 (chosen before the holdout is opened):

- Primary metric: the log loss difference of the player model versus the team model on the same prediction intersection. Superiority is claimed only if the 95% bootstrap interval per week block excludes 0 and the direction is consistent in at least two of three blocks.
- Calibration must not worsen: the recalibration slope on the holdout is between 0.8 and 1.2, and the reliability plot shows no systematic deviation in bins with n ≥ 50.
- Coverage is reported for all fixtures; abstention must not be used to hide difficult matches, and performance on the non-abstained intersection is reported separately.
- Negative control: a model with features available only after the match must fail the cutoff test, not merely produce a better score.

## 8. Honest gaps

- We found no study that tests walk-forward whether player availability information improves log loss over team ratings at the T-24h and T-15m horizons separately `[unverified]`. The repository's first experiment is therefore worthwhile, but its result cannot be predicted from the literature.
- The player valuation literature (options, market value) provides no evidence that market value improves match prediction; that relationship must be tested, not assumed.[13][14]
- There is no source for cross-match dependence beyond a single match, and no source for corners `[unverified]`.
- All comparator figures come from liquid European/US markets; leagues with thin markets are likely to present a different picture.

## Sources

[1] https://doi.org/10.1111/j.1467-9574.1982.tb00782.x - Modelling association football scores
    > "Previous authors have rejected the Poisson model for association football scores in favour of the Negative Binomial. This paper, however, investigates the Poisson model further."
[2] https://doi.org/10.1111/1467-9876.00065 - Modelling Association Football Scores and Inefficiencies in the Football Betting Market
    > "SUMMARY A parametric model is developed and fitted to English league and cup football data from 1992 to 1995. The model is motivated by an aim to exploit potential inefficiencies in the association football betting market, and this is examined using bookmakers’ odds from 1995 to 1996."
[3] https://doi.org/10.1016/j.ijforecast.2009.10.002 - Using ELO ratings for match result prediction in association football
    > "Using ELO ratings for match result prediction in association football"
[4] https://doi.org/10.1007/s10994-018-5747-8 - Incorporating domain knowledge in machine learning for soccer outcome prediction
[5] https://doi.org/10.1177/1471082x241238802 - Modelling dependence in football match outcomes: Traditional assumptions and an alternative proposal
    > "The approaches routinely used to model the outcomes of football matches are characterized by strong assumptions about the dependence between the number of goals scored by the two competing teams and their marginal distribution."
[6] https://doi.org/10.1371/journal.pone.0248590 - How does spectator presence affect football? Home advantage remains in European top-class football matches played without spectators during the COVID-19 pandemic
    > "The present paper investigates factors contributing to the home advantage, by using the exceptional opportunity to study professional football matches played in the absence of spectators due to the COVID-19 pandemic in 2020."
[7] https://doi.org/10.1111/1467-9485.00151 - The Favourite‐Longshot Bias and Market Efficiency in UK Football betting
    > "It is shown that the individual fixed‐odds betting market on UK football exhibits the same favourite‐longshot bias as that found in horse‐racing. The bias appears both in betting on results (home win, away win or draw) and in betting on specific scores, and there are certain trading rules which appear to be profitable."
[8] https://doi.org/10.1016/j.ijforecast.2024.06.013 - Forecasting soccer matches with betting odds: A tale of two markets
    > "We compare the properties of betting market odds set in two distinct markets for a large sample of European soccer matches. We confirm inefficiencies in the traditional market for bets on a home win, an away win, or a draw, as found in previous studies such as Angelini and De Angelis (2019)."
[9] https://doi.org/10.1016/j.ijforecast.2010.01.003 - Issues in sports forecasting
    > "A large amount of effort is spent on forecasting the outcomes of sporting events, but few papers have focused exclusively on the characteristics of sports forecasts."
[10] https://doi.org/10.1136/bjsports-2013-092215 - Injuries affect team performance negatively in professional football: an 11-year follow-up of the UEFA Champions League injury study
    > "BACKGROUND: The influence of injuries on team performance in football has only been scarcely investigated. AIM: To study the association between injury rates and team performance in the domestic league play, and in European cups, in male professional football."
[11] https://doi.org/10.3390/app10207345 - Offensive and Defensive Plus–Minus Player Ratings for Soccer
    > "Rating systems play an important part in professional sports, for example, as a source of entertainment for fans, by influencing decisions regarding tournament seedings, by acting as qualification criteria, or as decision support for bookmakers and gamblers."
[12] https://doi.org/10.1177/1471082x20929881 - Predicting match outcomes in association football using team ratings and player ratings
    > "The main goal of this article is to compare the performance of team ratings and individual player ratings when trying to forecast match outcomes in association football."
[13] https://doi.org/10.1016/j.rfe.2004.11.002 - An option pricing framework for valuation of football players
    > "In this paper we develop a contingent claims framework for determining the financial value of professional football players. Contingent claims style modelling is used to develop two models."
[14] https://doi.org/10.1016/j.smr.2013.12.006 - When the crowd evaluates soccer players’ market values: Accuracy and evaluation attributes of an online community
    > "Highlights• This research describes how an online community with interest in professional soccer evaluates players’ market values.• The community's market-value estimates are excellent predictors of actual transfer fees.• The community evaluations can largely be predicted using an econometric model that contains two blocks of determinants.• Blocks: measures that are directly related to players’ talent and variables that result from judgments by external sources.• Organizing variables into these two blocks provides a more differentiated look at the popularity of players."
[15] https://doi.org/10.2202/1559-0410.1070 - A Starting Point for Analyzing Basketball Statistics
    > "The quantitative analysis of sports is a growing branch of science and, in many ways one that has developed through non-academic and non-traditionally peer-reviewed work."
[16] https://doi.org/10.1515/jqas-2015-0027 - Estimating an NBA player’s impact on his team’s chances of winning
    > "Traditional NBA player evaluation metrics are based on scoring differential or some pace-adjusted linear combination of box score statistics like points, rebounds, assists, etc."
[17] https://doi.org/10.1093/imaman/dpaa022 - An extended regularized adjusted plus-minus analysis for lineup management in basketball using play-by-play data
    > "In this work we analyse basketball play-by-play data in order to evaluate the efficiency of different five-man lineups employed by teams. Starting from the adjusted plus-minus framework, we present a model-based strategy for the analysis of the result of partial match outcomes, extending the current literature in two main directions."
[18] https://doi.org/10.1371/journal.pone.0237920 - Measuring individual worker output in a complementary team setting: Does regularized adjusted plus minus isolate individual NBA player contributions?
    > "Adjusted plus minus (APM) measures have redefined our understanding of player value in basketball and hockey, where both are team games featuring player productivity spillovers."
[19] https://doi.org/10.32731/ijsf.153.082020.03 - Las Vegas Point Spread Values and Quantifying the Value of an NBA Player
    > "This paper uses Las Vegas Sportsbooks individual point spread values (PSVs) to estimate the first marginal product estimates of NBA players. Starting with the individual PSVs, we predict PSVs from performance statistics and use the predicted values to estimate a player's marginal product."
[20] https://doi.org/10.1080/00031305.2021.1967781 - Evaluating Real-Time Probabilistic Forecasts With Application to National Basketball Association Outcome Prediction
    > "Motivated by the goal of evaluating real-time forecasts of home team win probabilities in the National Basketball Association, we develop new tools for measuring the quality of continuously updated probabilistic forecasts."
[21] https://doi.org/10.3390/info15040242 - Sports Analytics: Data Mining to Uncover NBA Player Position, Age, and Injury Impact on Performance and Economics
    > "In the intersecting fields of data mining (DM) and sports analytics, the impact of socioeconomic, demographic, and injury-related factors on sports performance and economics has been extensively explored."
[22] https://doi.org/10.1175/1520-0493%281950%29078%3C0001:vofeit%3E2.0.co;2 - VERIFICATION OF FORECASTS EXPRESSED IN TERMS OF PROBABILITY
    > "VERIFICATION OF FORECASTS EXPRESSED IN TERMS OF PROBABILITY"
[23] https://doi.org/10.1175/1520-0450%281973%29012%3C0595:anvpot%3E2.0.co;2 - A New Vector Partition of the Probability Score
    > "A new vector partition of the probability, or Brier, score (PS) is formulated and the nature and properties of this partition are described. The relationships between the terms in this partition and the terms in the original vector partition of the PS are indicated."
[24] https://doi.org/10.1080/01621459.1982.10477856 - The Well-Calibrated Bayesian
    > "Suppose that a forecaster sequentially assigns probabilities to events. He is well calibrated if, for example, of those events to which he assigns a probability 30 percent, the long-run proportion that actually occurs turns out to be 30 percent."
[25] https://doi.org/10.1198/016214506000001437 - Strictly Proper Scoring Rules, Prediction, and Estimation
    > "Scoring rules assess the quality of probabilistic forecasts, by assigning a numerical score based on the predictive distribution and on the event or value that materializes."
[26] https://doi.org/10.1515/1559-0410.1418 - Solving the Problem of Inadequate Scoring Rules for Assessing Probabilistic Football Forecast Models
    > "Despite the massive popularity of probabilistic (association) football forecasting models, and the relative simplicity of the outcome of such forecasts (they require only three probability values corresponding to home win, draw, and away win) there is no agreed scoring rule to determine their forecast accuracy."
[27] https://doi.org/10.1515/jqas-2019-0089 - Evaluating probabilistic forecasts of football matches: the case against the ranked probability score
    > "A scoring rule is a function of a probabilistic forecast and a corresponding outcome used to evaluate forecast performance. There is some debate as to which scoring rules are most appropriate for evaluating forecasts of sporting events."
[28] https://doi.org/10.1214/17-ejs1338si - Beyond sigmoids: How to obtain well-calibrated probabilities from binary classifiers with beta calibration
    > "For optimal decision making under variable class distributions and misclassification costs a classifier needs to produce well-calibrated estimates of the posterior probability."
[29] https://doi.org/10.1007/0-387-28678-0 - An Introduction to Copulas
    > "Copulas are functions that join multivariate distribution functions to their one-dimensional margins."
[30] https://doi.org/10.1016/j.jmva.2004.02.015 - Dependence structures of multivariate Bernoulli random vectors
[31] https://doi.org/10.5750/jpm.v12i2.1562 - Correlated Parlay Betting: An Analysis of Betting Market Profitability Scenarios in College Football
    > "In this paper we consider the case of potential “correlated parlays” in American college football wagering. The structure of college football games is such that games in which favorites prevail in “against-the-spread” (spread) bets are expected to be more likely to go over the posted “total” of the game."
[32] https://doi.org/10.1002/j.1538-7305.1956.tb03809.x - A New Interpretation of Information Rate
    > "If the input symbols to a communication channel represent the outcomes of a chance event on which bets are available at odds consistent with their probabilities (i.e., “fair” odds), a gambler can use the knowledge given him by the received symbols to cause his money to grow exponentially."
