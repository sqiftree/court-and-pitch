# Synthetic 1X2 parlay slip lifecycle (offline guide)

This guide explains how Court and Pitch freezes a reviewed synthetic 1X2 slip,
replays it by ID from SQLite, settles outcomes, appends result corrections
without erasing history, and builds a standalone HTML report.

All fixtures and quotes are synthetic football 1X2 normal-time samples. There
is no network access, no live feed, no staking, no payout calculation, and no
bet placement.

## Persistence boundary

- **Offline ledger (`run_slip.py` + SQLite):** all writes happen locally in
  SQLite (`frozen_slips`, `frozen_slip_legs`, `result_revisions`, and
  `settlement_revisions`). Every table has SQLite `BEFORE UPDATE` and
  `BEFORE DELETE` triggers so frozen inputs and past settlements cannot be
  mutated or erased.
- **Standalone report (`build_slip_demo.py`):** reads the frozen slip and
  settlement history from SQLite and writes one self-contained `index.html`
  into `--output-dir`. The output directory contains only `index.html` (no
  SQLite file, no sidecars, no third-party assets). The HTML page is read-only
  and never writes to a database.

## End-to-end offline acceptance example (Alpha 2.00 + Delta 1.50)

Run the entire Alpha/Delta lifecycle in one command (uses a temporary SQLite
ledger and temporary output directory):

```bash
python3 run_slip.py demo-lifecycle \
  --db /tmp/courtpitch-m4-demo/slips.sqlite \
  --output-dir /tmp/courtpitch-m4-demo/site
```

This executes the PRD acceptance story:

1. Freezes Alpha win (`SYN-UP-U1=H`, synthetic `2.00`) and Delta win
   (`SYN-UP-U2=A`, synthetic `1.50`) at cutoff `2025-09-01T05:00:00+00:00`
   with explicit UTC freeze clock `2025-09-05T10:00:00+00:00` (before both
   kickoffs). Original combined synthetic decimal quote is `3.00`; joint win
   probability stays `not_estimable` (Frechet bounds `0.00%` to `37.50%`).
2. Records `SYN-UP-U2` v1 as `void` (waterlogged pitch) and settles ->
   **settlement rev 1: `pending`** (Delta void, Alpha still pending; original
   `3.00`, settled quote not shown).
3. Records `SYN-UP-U1` v1 as `final` (`H`, `2-1`) and settles ->
   **settlement rev 2: `won`** (settled quote `2.00`, original `3.00` intact).
4. Records `SYN-UP-U1` v2 (`supersedes=1`, `final`, `A`, `1-2`, disallowed home
   goal correction) and settles -> **settlement rev 3: `lost`** (original
   `3.00` and frozen picks remain untouched; rev 1, rev 2, and rev 3 all stay
   readable).
5. Builds `/tmp/courtpitch-m4-demo/site/index.html` containing the frozen slip,
   original vs settled quote comparison, void reason, and interactive revision
   switcher.

Serve the built standalone report locally to inspect it in a browser:

```bash
python3 -m http.server 8765 --bind 127.0.0.1 --directory /tmp/courtpitch-m4-demo/site
```

Or run the standalone draft slip smoke preview:

```bash
python3 tools/smoke_preview.py --builder build_slip_demo.py
```

## Step-by-step commands

Freeze a slip explicitly:

```bash
python3 run_slip.py freeze \
  --db /tmp/slips.sqlite \
  --pick SYN-UP-U1=H \
  --pick SYN-UP-U2=A \
  --cutoff 2025-09-01T12:00:00+07:00 \
  --frozen-at 2025-09-05T10:00:00+00:00 \
  --json
```

Reload a frozen slip and inspect a specific historical settlement revision:

```bash
python3 run_slip.py show --db /tmp/slips.sqlite --slip-id <SLIP_ID> --version 2 --json
python3 run_slip.py show --db /tmp/slips.sqlite --slip-id <SLIP_ID> --json
```

Rebuild the static replay page for any frozen slip ID:

```bash
python3 build_slip_demo.py \
  --output-dir /tmp/slip-replay-site \
  --db /tmp/slips.sqlite \
  --slip-id <SLIP_ID>
```

## Settlement and arithmetic rules (`m4-sandbox-1x2-v1`)

- Any `lost` leg settles the whole slip as `lost`, even if another leg is still
  `pending`.
- Otherwise, any `pending` leg keeps the slip `pending`. A `postponed` match
  alone stays `pending` and is never marked `lost`.
- All legs `void` settles the slip as `void` (factor `1.00`).
- All remaining non-void legs `won` settles the slip as `won`; void legs
  contribute factor `1` to settlement only while the frozen original combined
  quote remains intact.
- Exact decimal quotes (for example `1.235`) are stored as plain decimal
  strings and multiplied before rounding half-up once at display (`1.235 * 1.235 = 1.525225` -> `1.53`).
- Missing quotes remain `null`/`None` (never `0` or `1`) and omit combined or
  active settled quotes rather than inventing a number.
