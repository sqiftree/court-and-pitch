- 2026-12-19 (cron): Hardened M3 rotation. New scripts/m3_hand_check.py (commit 4cdb617): independent hand-computed expectations for the 240-minute allocation (largest-remainder, weights 32/18/8, chance-of-playing, replacement s3->r1) plus overtime 5x2x5=50 check. All 301 tests OK. Branch feat/nba-rotation-scaffold pushed; PR #23 open.

## M3: NBA winner baseline

- Added `courtpitch/nba/winner.py` (strict CSV loader, binary Laplace-smoothed frequencies, tipoff-ordered walk-forward with simultaneity groups) and `courtpitch/nba/evaluate.py` (log loss, binary Brier, calibration bins, cohort evaluation).
- Overtime is part of the final result; tied finals are rejected at load time. Point totals and football goal distributions are not reused. Real NBA data is not committed; `data/synthetic_nba_games.csv` has 32 clearly labeled invented games, 2 going to overtime.
- Added `run_nba_winner.py` (text and `--json`, deterministic, SYNTHETIC label), `tests/test_nba_winner.py` (32 tests), `docs/NBA_WINNER.md` model card with data licence status, assumptions, failure modes, and falsification cases. Added CLI smoke to the offline workflow.
- Synthetic cohort: log loss 0.7334, Brier 0.5390, accuracy 0.3750, home rate 0.5625. Worse than a constant 0.5 (0.6931 / 0.5000), reported as a pipeline check, not skill evidence. Football default untouched.
- Verification: `python -m unittest tests.test_nba_winner` 32 tests OK; `python -m unittest discover -s tests` 333 tests OK.
