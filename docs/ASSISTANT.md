# Read-only report assistant

The match report carries a small question box. It answers from the frozen payload the page was built from — the probabilities, the fixture, the cutoff, the snapshot hash and the history size. It never calls a model, never reads the network and never invents a number: if the payload holds no evidence for the question, it abstains and says so.

This is the M5 "read-only assistant" gate from the [PRD](PRD.md): *sources are clickable; no evidence means abstain*. It sits behind the ledger, not in front of it — the page still shows the same frozen fields and the same provenance table with or without the assistant.

## Where it lives

- `courtpitch/assistant.py` — the reference implementation. Pure functions over a report payload:

  ```python
  from courtpitch.assistant import answer_question
  answer_question("what are the frozen probabilities?", data)
  # {'answer': 'Frozen probabilities for Alpha vs Gamma (SYN-UP-U1): home win 37.50%, ...',
  #  'citations': ['prediction.probs.H', 'prediction.probs.D', 'prediction.probs.A'],
  #  'abstain': False}
  ```

- `courtpitch/assistant_page.js` — the same logic, inlined into `build/demo/index.html` so the artifact stays offline and asset-free.
- `tests/test_assistant.py` — intent, grounding and abstention tests.
- `tests/test_assistant_parity.py` — runs the JS under `node` and asserts it returns byte-identical answers and citations to the Python module. Skipped when `node` is absent; CI runs it.

## Intents it handles

|Question|Answer source|
|---|---|
|home / draw / away probability|`prediction.probs.H`, `.D`, `.A`|
|all frozen probabilities|all three, in order|
|which fixture / who is playing|`fixture.home`, `.away`, `.fixture_id`, kickoff|
|cutoff, snapshot, provenance|`run.as_of`, `run.snapshot_hash`|
|history size|`prediction.history_size`, `prediction.prediction_id`|
|mode / replay|`run.mode`, `run.replay`|

Everything else — form, injuries, lineups, "who will win" for a team not in the fixture — abstains. That is deliberate: the baseline is an outcome-frequency model, and the report does not carry those inputs.

## Adding an intent

1. Add the failing case to `tests/test_assistant.py` first, citing the field the answer must quote.
2. Implement it in `assistant.py` returning `_result(text, "field.path")` or `_abstain()`.
3. Mirror it in `assistant_page.js` in the same order as `answer_question`.
4. Bump the parity test questions and run `python3 -m unittest tests.test_assistant tests.test_assistant_parity`.

The order of intent checks matters: probability questions are matched before the generic provenance check, and outcome words are matched on whole tokens so "home win" does not fire on "homework".

## Verification

```bash
python3 -m unittest tests.test_assistant tests.test_assistant_parity -v
python3 build_demo.py --output-dir build/demo --fixture SYN-UP-U1
```

The built page must contain no external request: the assistant script is inlined by `_assistant_script()` and the payload sits in `script#report-data`. `tools/smoke_preview.py` still enforces the artifact allowlist.