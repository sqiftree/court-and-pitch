# Read-only report assistant

Both static reports (`build_demo.py` and `build_slip_demo.py`) carry a deterministic question box ("Ask this report"). It answers strictly from the frozen payload embedded in the page: probabilities, fixtures, synthetic quote metadata, cutoff, snapshot hash, schedule revisions, history size, and any embedded slip replay. It never calls a model, never touches the network, and never invents a number: when the payload holds no evidence for a question, it abstains and says so.

This fulfills the M5 read-only assistant gate from the [PRD](PRD.md): *sources are clickable; no evidence means abstain*. Every non-abstaining answer renders clickable `<a class="cite-link" href="#evidence-...">` links that jump to and highlight (`:target`) the exact frozen field in the report, moving keyboard focus to the cited element.

## Where it lives

- `courtpitch/assistant.py`: the reference Python implementation. Pure functions over either a single-match report payload (`fixture` + `prediction`) or a multi-fixture parlay slip report payload (`fixtures` + optional `replay_report`):

  ```python
  from courtpitch.assistant import answer_question, citation_anchor
  answer_question("what are the frozen probabilities?", data)
  # {
  #   'answer': 'Frozen probabilities for Alpha vs Gamma (SYN-UP-U1): home win 37.50%, ...',
  #   'citations': ['prediction.probs.H', 'prediction.probs.D', 'prediction.probs.A'],
  #   'citation_links': [
  #     {'field': 'prediction.probs.H', 'href': '#evidence-prediction-probs-H'},
  #     ...
  #   ],
  #   'abstain': False,
  # }
  ```

- `courtpitch/assistant_page.js`: the identical client-side logic and DOM binder (`CourtPitchAssistant.mount`), inlined into `index.html` by both `build_demo.py` and `build_slip_demo.py` so every published report stays a single offline HTML file (`courtpitch.deploy.collect` allowlist `['index.html']`).
- `tests/test_assistant.py`: single-match and slip intent, clickable anchor, grounding, and abstention tests.
- `tests/test_assistant_parity.py`: runs `courtpitch/assistant_page.js` under `node` across single-match, draft slip, and frozen replay slip payloads and asserts byte-identical answers, citations, and `citation_links` against Python.
- `tests/test_build_demo.py` and `tests/test_build_slip_demo.py`: verify that every cited `#evidence-...` target exists as a real `id` attribute in the rendered HTML.

## Intents handled

### Single-match report (`build_demo.py`)

| Question | Cited report fields (`#evidence-...`) |
| --- | --- |
| Home, draw, or away probability | `prediction.probs.H`, `.D`, `.A` |
| All frozen probabilities | `prediction.probs.H`, `prediction.probs.D`, `prediction.probs.A` |
| Which fixture / who is playing | `fixture.home`, `fixture.away`, `fixture.fixture_id` |
| Cutoff, snapshot, provenance | `run.as_of`, `run.snapshot_hash` |
| History size / prediction ID | `prediction.history_size`, `prediction.prediction_id` |
| Linked schedule revision | `schedule.revision`, `schedule.later_revisions` (when present) |
| Run mode / synthetic replay | `run.mode`, `run.replay` |

### Parlay slip report (`build_slip_demo.py`)

| Question | Cited report fields (`#evidence-...`) |
| --- | --- |
| Multi-fixture or single-fixture probabilities | `fixtures.<FID>.probs.H`, `.D`, `.A` |
| Synthetic sample decimal quotes | `fixtures.<FID>.quotes.H`, `.D`, `.A`, `quote_meta.source` |
| Combined / joint win probability (frozen slip only) | `replay_report.slip.joint_probability_status` (abstains in draft mode) |
| Slip settlement, original vs settled quote, void reason | `replay_report.slip.slip_id`, `replay_report.current_settlement.status`, `replay_report.slip.combined_quote_display`, `replay_report.current_settlement.settled_quote_display`, `replay_report.legs.<FID>` (abstains in draft mode) |
| Cutoff, snapshot, mode, fixtures, schedule, history | `run.as_of`, `run.snapshot_hash`, `run.mode`, `run.replay`, `fixtures.<FID>`, `fixtures.<FID>.schedule_revision`, `fixtures.<FID>.history_size`, `fixtures.<FID>.prediction_id` |

Everything else (form, injuries, lineups, staking advice, or "who will win" for teams absent from the report) abstains with zero citations.

## Verification

```bash
python3 -m unittest discover -s tests -v
python3 tools/smoke_preview.py --builder build_demo.py --dry-run
python3 tools/smoke_preview.py --builder build_slip_demo.py --dry-run
```
