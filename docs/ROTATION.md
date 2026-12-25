# M3 rotation scaffold

Status: code and tests only. All inputs are synthetic. No real player data, no evaluation, no performance claim.

Module: `courtpitch/nba/rotation.py`. Tests: `tests/test_nba_rotation.py`. Demo: `python3 run_nba_rotation.py`.

## Rules that are locked down

- Regulation minutes for one team always add up to exactly 240. The allocation is rounded with the largest-remainder method, ordered by `(-remainder, player_id)` so the result is deterministic.
- Overtime is a separate process: its own minute pool (5 minutes x periods x 5 players on the floor), with players picked from whoever is still eligible. The regulation allocation does not change because of overtime.
- A single `confirmed_out` player gets one replacement, and a replacement already used is not reused for another absence. If no replacement is left, the allocation fails with `RotationConstraintError`.
- `unknown` is different from `confirmed_out`: an `unknown` player still gets minutes (chance 0.85), while `confirmed_out` gets 0.
- A substitution swaps the minutes of two players and keeps the total at 240. A `confirmed_out` player cannot be either side of a substitution.
- Time leakage gate: `published_at`, `first_seen_at`, `starter_announced_at`, and `observed_at` for `actual_minutes` must all be <= cutoff. A live row without a verified timestamp is rejected. `actual_minutes` without an observation time is rejected.

## Limits

- Role weights are still fixed (starter 32, rotation 18, bench 8). They are not estimated from data.
- `starter_history` and walk-forward evaluation do not exist yet.
- The tests only prove the arithmetic bounds and the time gates. Minute accuracy has not been tested.
