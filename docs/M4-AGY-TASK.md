# M4 work session: freeze, settle, replay

## Start here (paste into Antigravity)

Implement the next Court & Pitch milestone using this file as the task list, not merely a planning prompt. Start at Preflight. Deliver the smallest complete offline freeze-to-settlement story first. Work through the remaining gates in order while there is useful work and budget. Test every slice before moving on. Leave reproducible evidence and an exact resume point. Do not merge, deploy, or push. Keep project code and docs in English. Report to Yashif in Indonesian.

## Preflight (10 min target)

- Read `CONTRIBUTING.md`, `docs/PRD.md` (educational parlay, steps 1–4, offline acceptance example), `WORKLOG.md`, `courtpitch/parlay.py`, `build_slip_demo.py` and their tests. Inspect existing SQLite, fixture revision and replay helpers before creating new ones. PRD defines the behavior; these times are prioritization guides, not deadlines.
- Fetch origin, inspect status and `git worktree list`. Use the existing feature checkout; do not create another folder or clone. Preserve unrelated edits. Start a fresh `feat/m4-slip-lifecycle` branch from the current PR #9 tip, or updated main if #9 has merged and includes the fix. If a lifecycle branch exists, inspect and resume it instead. Verify exact-quote parity tests exist; do not rebuild the draft-slip feature.
- Run baseline tests. Record initial HEAD and any existing failures separately. All fixtures synthetic, football 1X2 normal time only. No network data, new services, credentials, gambling transactions or payout calculations.

## A. Freeze one reviewable slip (70 min target, highest priority)

- [ ] Write a failing test for Alpha 2.00 and Delta 1.50, then freeze a reviewed draft before both kickoffs. Use an explicit UTC clock; reject naive timestamps, cutoff at or after earliest kickoff, and inputs observed after cutoff. Never advance a cutoff when the fixture schedule changes. Label a retrospective reconstruction replay, not live.
- [ ] A changed draft quote invalidates review. Surface old and new values and require explicit acknowledgement before freezing; a later draft change must not reprice a frozen slip. Preserve missing quotes as missing, not 0 or 1.
- [ ] Persist immutable inputs transactionally in SQLite: stable slip ID, cutoff, picks, prediction IDs, fixture revisions, quote versions with exact decimal strings, rule version and mode. Follow existing identity conventions. Repeated identical freeze is idempotent; conflicting content cannot overwrite an existing identity. Force a write failure in a test and prove no partial slip survives.
- [ ] Close/reopen the database, retrieve by ID, and show the original combined quote 3.00 after draft quotes change. Keep joint probability unknown. Commit a green, usable freeze slice even if time runs out here.

## B. Settle and correct without erasing history (70 min target)

- [ ] Put pure settlement rules in a domain module independent of storage and rendering. Test legs and whole slips: any loss beats pending; otherwise an active pending leg keeps the slip pending; all void means void; all remaining active legs won means won. Postponement alone is not a loss. Store void reason and result version.
- [ ] Keep frozen original quote intact. Void leg factor is 1 for settlement only. With Delta void and Alpha pending show pending; once Alpha wins show won, settled quote 2.00 and original 3.00. Do not invent a numeric quote if required inputs are missing. Test exact values such as 1.235, rounding once only at display.
- [ ] Append result corrections with a supersedes reference in a transaction. Duplicate submission is a no-op; conflicting same-version data must not silently replace history. Reopen DB and retrieve both original and corrected reports. Verify a correction can change won to lost without changing frozen picks or original quote.

## C. Make the story visible (60 min target)

- [ ] Expose a reproducible offline command or extend the existing builder to take a slip ID and generate the frozen report. Connect the freeze/review interaction and follow view without suggesting a static HTML file can write server-side SQLite. Document exactly where persistence occurs and how replay is loaded.
- [ ] Show picks, UTC cutoff, synthetic/replay badge, current status, original vs settled quote and correction history. Explain unknown probability in plain language. Keep domain rules outside template code; don't add a framework. Keep the distributable HTML standalone, no DB or private data in the output directory.
- [ ] Exercise the actual page at mobile and desktop sizes. Check select/replace, price change acknowledgement, freeze/replay, void and correction display, keyboard navigation and overflow. Record what was clicked and seen. If no browser is available mark this gate unverified; HTTP 200 is not an interaction test.

## D. Verification and handoff (reserve 35 min before stopping)

- [ ] Run `python3 -m unittest discover -s tests -v`, `python3 run_baseline.py`, `python3 tools/smoke_preview.py --builder build_slip_demo.py --dry-run`, and `git diff --check`. Also run the new end-to-end replay command in a temporary output dir and record exact command, slip ID and observed states. Verify generated public artifacts contain no SQLite files.
- [ ] Update user-facing offline reproduction instructions and `WORKLOG.md`. Record tests passed/skipped, browser evidence, decisions, current branch/HEAD and open risks. Use clean local commits without attribution trailers. No push, force-push, merges, deploys or destructive resets. Leave the tree reviewable for Hermes.
- [ ] Stop before budget exhaustion; leave last green commit, any unfinished changes, failing command and next smallest step. Do not claim unexecuted gates passed. If blocked on a dependency, do independent tests/docs instead of retrying in a loop.

## Stretch queue (only after A–D are green)

1. Add a deterministic fixture matrix covering rescheduling, corrected results, time zones, duplicate revisions, missing quotes and replay after process restart. Check historical views remain unchanged.
2. Split the slip builder's static CSS/JS into source assets if they can still produce exactly one offline HTML artifact; preserve Node parity coverage and repeat browser checks. Do not mix refactor with lifecycle commits.
3. Add a short demo walkthrough and a mobile screenshot captured from the real synthetic report. No generated mock screenshots or inflated portfolio claims. Stop when the next change has no clear acceptance test.
