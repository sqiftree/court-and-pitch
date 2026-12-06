## Requirement

PRD M5 gate: *read-only assistant; sources are clickable; no evidence means abstain.* This slice adds a deterministic question layer over the frozen report payload and surfaces it on the static demo page. It does not add a model, a network call or any new data source.

## What changed

- `courtpitch/assistant.py` answers nine intents (per-outcome probabilities, all probabilities, fixture identity, cutoff, snapshot hash, history size, run mode) by quoting the exact report field, and returns the field path in `citations`.
- Unsupported questions abstain: form, injuries, lineups, "who will win" for a team outside the fixture, empty input. The abstention carries no citations.
- `courtpitch/assistant_page.js` is the same logic as a browser script with no dependencies. `build_demo.py` inlines it and adds an "Ask this report" panel: labelled input, Ask button, four prompt chips, answer box with cited field names.
- Outcome words match on whole tokens, so "home" does not fire inside "homework" and "tie" does not fire inside "entries".

## Assumptions

- The assistant reads a payload that `build_demo.py` already froze. It never recomputes probabilites and never sees the database, so a wrong number in the report cannot be "corrected" by the assistant.
- The page stays a single file with no external asset. That is why the JS is inlined rather than fetched.

## Cases that would break the claim

- A question that names an outcome word in another sense ("drawings from the hat", "away tickets") would answer the probability instead of abstaining. Mitigated by requiring a probability word as well, but not eliminated.
- The JS and Python copies could drift if a future intent is added to only one. `tests/test_assistant_parity.py` runs both over the same question list including adversarial and empty inputs, and fails on any difference. It skips when `node` is missing, so a host without Node still merges with the check unenforced; CI installs Node.

## Offline commands

```bash
python3 -m unittest tests.test_assistant -v
python3 -m unittest tests.test_assistant_parity -v
python3 -m unittest discover -s tests
python3 build_demo.py --output-dir build/demo --fixture SYN-UP-U1
```

## Test results

- `python3 -m unittest discover -s tests` — **220 tests, all passed, no skips** (Node is present on this host, so the four previously skipped parity tests now run).
- `build_demo.py --output-dir build/demo --fixture SYN-UP-U1` — wrote one file, snapshot `0b91a65db898`, prediction `c3a02b974b4a`, status `synthetic-replay`.
- Headless browser on the built page: the four chips answered with the expected percentages, `who will win the world cup in 2030?` returned the abstain text with an empty citation line, and the page made no external request.
- Layout checked at 765px width: input, button and chips wrap without overflow inside the card. A page-level horizontal scrollbar of 8px exists and predates this change.

## Not verified

- The assistant is untested on a real licensed source, because no licensed schedule or results feed is connected yet. Every answer here comes from synthetic fixtures.
- The 8px page overflow was not fixed in this PR to keep the diff on the assistant.
