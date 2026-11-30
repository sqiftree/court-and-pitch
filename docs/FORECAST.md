# Upcoming match forecasts for agent integration

This document describes a new offline tool for forecasting matches that have not
been played. The tool reads a single JSON file, computes home, draw, and away
probabilities (H/D/A), and can then freeze the result to SQLite.

There is no network access and there are no credentials inside the input file.

## New files

| File | Contents |
|---|---|
| `courtpitch/forecast.py` | `as_of` validation, history filtering, smoothed frequency model, snapshot, and JSON loading |
| `courtpitch/store.py` | Idempotent SQLite freezing and immutability triggers |
| `run_forecast.py` | `argparse` CLI with exit code 0 or 2 |
| `tests/test_forecast.py` | Unit tests and synthetic end-to-end tests |
| `data/synthetic_upcoming.json` | Synthetic example, all teams and scores are fictional |
| `docs/FORECAST.md` | This document |

Existing files are unchanged.

## Command

```bash
python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json
```

Options:

| Option | Required | Meaning |
|---|---|---|
| `--input` | yes | Request JSON file |
| `--as-of` | yes | Explicit cutoff, ISO 8601, must have an offset |
| `--db` | no | Destination SQLite file for freezing |
| `--json` | no | Print JSON for agents instead of text |
| `--alpha` | no | Laplace smoothing, default from JSON or 1.0 |
| `--window` | no | Number of most recent matches to use |
| `--mode` | no | Mode label, default from JSON |

Exit code 0 means success. Exit code 2 means invalid input, with an
`error: ...` message on stderr.

Use from Python for agents:

```python
from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.store import ForecastStore

request = load_forecast_request("data/synthetic_upcoming.json", as_of=cutoff)
forecast = forecast_upcoming(
    request.history,
    request.upcoming,
    cutoff,
    alpha=request.alpha,
    window=request.window,
    mode=request.mode,
)
payload = forecast.to_payload()

with ForecastStore("frozen.sqlite") as store:
    result = store.freeze(forecast)
```

## JSON contract

```json
{
  "as_of": "2025-09-01T12:00:00+07:00",
  "mode": "synthetic",
  "alpha": 1.0,
  "window": null,
  "history": [
    {
      "fixture_id": "SYN-UP-H1",
      "kickoff": "2025-08-03T19:00:00+07:00",
      "home": "Alpha",
      "away": "Beta",
      "home_goals": 2,
      "away_goals": 0,
      "observed_at": "2025-08-03T21:00:00+07:00"
    }
  ],
  "upcoming": [
    {
      "fixture_id": "SYN-UP-U1",
      "kickoff": "2025-09-06T19:00:00+07:00",
      "home": "Alpha",
      "away": "Gamma"
    }
  ]
}
```

Rules enforced:

1. `as_of` must be explicit and timezone-aware. A value without an offset is
   rejected. Valid values are normalized to UTC, so `2025-09-01T12:00:00+07:00`
   and `2025-09-01T05:00:00+00:00` are the same cutoff: their hash,
   `prediction_id`, and SQLite row are identical.
2. Every `history` row must have `observed_at`, that is, when the match result
   actually became known. A row without `observed_at` is rejected. The
   `home_goals` and `away_goals` scores must also be present so that a completed
   match is not silently treated as a 0-0 draw.
3. History rows with `observed_at` after `as_of` are not used. This prevents
   leakage of results that were not known at the cutoff.
4. `observed_at` must be after kickoff. An observation that precedes kickoff is
   rejected.
5. Every `upcoming` row must have a kickoff after `as_of`. A kickoff equal to or
   before the cutoff is rejected.
6. `upcoming` rows must not carry `observed_at`, and any scores they might
   contain are ignored. Results of upcoming matches never enter the history.
7. `fixture_id` is unique within the history and within the upcoming list. An ID
   that appears in both lists is rejected.
8. Identical duplicates are ignored. Duplicates with different contents are
   rejected as a conflict.
9. `home` and `away` must be filled in and must not be the same.
10. `alpha` must be a positive number. `window` must be a positive integer or
    `null`.

If `--as-of` and `as_of` in the JSON are both present, they must refer to the
same time. A time difference is rejected so the cutoff is not ambiguous.

## Model and output

H/D/A probabilities are computed from the result frequencies in the history that
passes the filter, plus Laplace smoothing. With `alpha = 1.0` and `n` matches:

```text
p(H) = (count_H + alpha) / (n + 3 * alpha)
p(D) = (count_D + alpha) / (n + 3 * alpha)
p(A) = (count_A + alpha) / (n + 3 * alpha)
```

If `window` is set, only the last `window` matches are used. The snapshot is
identified by SHA-256 over `as_of`, mode, alpha, window, the sorted history, and
the list of upcoming matches. Each prediction gets a `prediction_id` derived
from the snapshot and the `fixture_id`.

The `--json` output contains:

- `as_of`, `mode`, `snapshot_hash`
- `history`, that is, the history actually used
- `upcoming`, one object per match with `probs`, `history_size`, and
  `prediction_id`
- `freeze`, that is, `db`, `inserted`, `skipped`, `replay`, and `prediction_ids` if
  `--db` is provided

All timestamps in the output (`as_of`, `kickoff`, `frozen_at`) are written in UTC
with the `+00:00` suffix.

Agents can read `upcoming[].probs` and use `prediction_id` as a stable key.

## SQLite freezing

`ForecastStore.freeze` writes one row in `forecast_runs` and one row per match
in `predictions` within a single `BEGIN IMMEDIATE` transaction.

- The first call reports `inserted` equal to the number of predictions.
- A repeated call with the same snapshot reports `skipped` and adds no rows.
- A snapshot with the same key but different contents is rejected with
  `StoreError`.
- SQLite triggers reject `UPDATE` and `DELETE` on both tables. Immutability does
  not depend on the caller's code.
- If one row fails, the entire transaction is rolled back.
- The `forecast_runs` row stores `frozen_at` (the UTC wall clock when the freeze
  actually happened) and `replay`.

Manual verification:

```bash
python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json

python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json

python - <<'PY'
import sqlite3

connection = sqlite3.connect("/tmp/courtpitch-forecast.sqlite")
print(connection.execute("SELECT COUNT(*) FROM forecast_runs").fetchone()[0])
print(connection.execute("SELECT COUNT(*) FROM predictions").fetchone()[0])
try:
    connection.execute("UPDATE predictions SET home = 'diubah'")
except sqlite3.DatabaseError as error:
    print("immutable:", error)
PY
```

The second call must report `inserted = 0` and `skipped` equal to the number of
predictions. The `UPDATE` command must fail.

## Freeze cutoff: on time vs replay

`freeze` reads the clock after acquiring the SQLite write lock, not before
waiting for the lock:

| Condition | `synthetic` mode | `real` mode |
|---|---|---|
| `frozen_at <` first kickoff | accepted, `replay = false` | accepted, `replay = false` |
| `frozen_at >=` first kickoff | accepted, `replay = true` | rejected `StoreError` |
| `as_of > frozen_at` | rejected `StoreError` | rejected `StoreError` |

This means a snapshot frozen after kickoff can never pass itself off as an
on-time forecast. For synthetic data, replay is still allowed but is flagged
`replay = 1` on the run row and `replay = true` in `load_run`,
`load_prediction`, and the `--json` output. For real data, replay is rejected
because the match results are already known at freeze time.

`frozen_at` can be injected through `store.freeze(forecast, frozen_at=...)` for
testing, but it is still validated under the same rules and must have an offset.
Example:

```python
from datetime import datetime, timezone

with ForecastStore("frozen.sqlite") as store:
    result = store.freeze(
        forecast,
        frozen_at=datetime(2025, 9, 5, 10, 0, tzinfo=timezone.utc),
    )
    assert result.replay is True
```

An older database without a `replay` column is migrated automatically when
`ForecastStore` is opened, with a default value of `0`. A stored `replay` status
cannot be downgraded: re-freezing the same snapshot with an earlier `frozen_at`
is rejected, while a later re-freeze still reports `replay` from the first row.

## Automated verification

```bash
python -m unittest discover -s tests -v
```

The new tests cover:

- `as_of` without an offset, wrong format, and inconsistent `as_of`
- history without `observed_at`, observations after the cutoff, and observations
  before kickoff
- identical duplicates and conflicting duplicates
- upcoming kickoffs equal to or before the cutoff
- results of upcoming matches that must not leak
- probabilities that match a hand calculation
- a snapshot that is stable against input order and changes when the history
  changes
- first freeze, re-freeze, rejection of different contents, rollback, and
  immutability triggers
- `as_of` with different offsets but the same instant producing the same hash
  and `prediction_id`, with the re-freeze then reported as `skipped`
- rejection of a `real` mode freeze after kickoff, acceptance before kickoff,
  and `replay` flagging for synthetic data
- rejection of an `as_of` later than `frozen_at` and of `frozen_at` without an
  offset
- the end-to-end JSON CLI with SQLite, including the `replay` flag

## Limits

- This model is only a smoothed result frequency, not a team strength or score
  model. It is useful as an integration baseline, not as a claim of accuracy.
- `data/synthetic_upcoming.json` is entirely synthetic. Do not mix it with real
  data without a label.
- The tool does not fetch data from the network and does not manage credentials.
  The caller is responsible for preparing a clean JSON file.
- `replay = true` means the snapshot was computed well after kickoff. Do not use
  it to claim on-time forecast performance.
- Frozen results must not be updated. A change to the cutoff or history produces
  a new snapshot with a new `snapshot_hash` and `prediction_id`.
