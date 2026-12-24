# NBA availability journal

A file format and replay rule for pre-game availability reports. It answers one
question: what did we know about a player at the moment the forecast was frozen?

All data in this document and in the demo is invented. There is no live feed, no
scraped injury report, and no evidence here that availability improves a
forecast. This module is the input discipline that any real test would need
before it could be trusted.

## Journal format

A journal is a CSV with one row per published report:

| column | meaning |
| --- | --- |
| `event_id` | unique label for this report; the only way to point at it |
| `team` | team the player belongs to |
| `player_id` | player the report is about |
| `status` | `available`, `uncertain`, or `confirmed_out` |
| `published_at` | when the report became public, ISO 8601 with a UTC offset |
| `supersedes` | `event_id` of the report this one corrects, empty if none |
| `source` | where the report came from; blank is rejected |

Reports are never edited in place. A correction is a new row that names the row
it replaces.

## Replay rules

`availability_at(events, cutoff=...)` replays the journal as of one instant:

- A report with `published_at` after the cutoff does not enter the snapshot. It
  is listed in `withheld`, so the output shows what was excluded instead of
  hiding it. A late lineup announcement therefore cannot reach an earlier
  forecast.
- Among visible reports, the newest publication wins.
- A correction (`supersedes`) must name the report currently applied for that
  player. Pointing at a report published later, at an event id that does not
  exist, or at itself is rejected.
- Two visible reports for one player at the same instant must agree. If they do
  not, replay is rejected rather than broken by an arbitrary tie-break.
- A player with no visible report is `unknown`, not `confirmed_out`. Members of
  an unconfirmed lineup are not silently written off, and `with_availability`
  leaves their `published_at` empty so the rotation gate can tell "no report"
  apart from "reported available".
- Naive timestamps, unknown status labels, duplicate `event_id` values, and
  blank strings in required columns are rejected at load and at replay.

## Hand-off to rotation

`with_availability(roster, snapshot)` carries the status and its publication
instant onto `RotationPlayer` rows. `allocate_regulation` then applies the same
gate it already had: a player whose report was published after the forecast
cutoff is a data leak and fails the run. `unknown` players keep the reduced
weight from `courtpitch/nba/rotation.py`; `confirmed_out` players get zero
minutes and the replacement logic.

## Run it

```sh
python run_nba_journal.py          # synthetic demo: replay, allocation, gates
python -m unittest tests.test_nba_journal -v
```

The demo prints the visible reports, the superseded chain, the withheld report,
the status at cutoff, the resulting regulation allocation, and one line per
gate. It exits non-zero if any gate stops rejecting its malformed input.

## What it does not do

- It does not estimate minutes or look up replacements. Those stay in
  `rotation.py`.
- It does not authenticate a source. `source` is a label the caller supplies and
  is only checked for being non-empty.
- It does not rate forecast quality. A journal alone cannot show whether
  availability information is useful, only whether a given run was allowed to
  see the report it used.

## Not yet modeled

`docs/PRD.md` keeps event time, source publish time, and first-seen time apart,
and lets a version into a snapshot only if both publication and first sighting
fall before the cutoff. This schema stores `published_at` only and rejects a
report without it, which is the strict half of that rule. A real ingest will
need `first_seen_at` before any report is treated as observed rather than
assumed.
