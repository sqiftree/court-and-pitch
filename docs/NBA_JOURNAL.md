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
| `first_seen_at` | when the pipeline could first read it, same format; blank means same as `published_at` |
| `supersedes` | `event_id` of the report this one corrects, empty if none |
| `source` | where the report came from; blank is rejected |

Reports are never edited in place. A correction is a new row that names the row
it replaces.

## From a dump to a row

`courtpitch/nba/ingest.py` is the step between a source and this file. A dump is
a CSV with these columns:

| column | meaning |
| --- | --- |
| `source` | source label, no colon |
| `source_record_id` | the identifier the source uses for that record |
| `revision` | the source's revision counter for that record |
| `team` | as in the journal |
| `player_id` | as in the journal |
| `status` | as in the journal |
| `published_at` | as in the journal |

A row's identity is `(source, source_record_id, revision)`, written as
`source:record:rREVISION`. The player and team are payload, not identity: a
renamed player does not become a new report, and a reused revision does not
become a second one.

`ingest_sources(paths, clock=..., existing=...)` appends rows with
`first_seen_at` equal to the clock the caller passes in. It never reads a file
modification time, since a copied file would rewrite history, and it never
edits a row that is already recorded. Each row ends in one of four places:

- appended: new identity, every field parses, publication time not after the
  clock
- duplicate: identity already recorded with the same payload, or twice in one
  batch with the same payload; the first sighting is kept untouched
- quarantined: same identity with a different payload, blank required field,
  unknown status label, timestamp without an offset, publication time after
  the clock, or a colon inside an identity field
- refused: missing columns end the whole file, because a dump that is missing
  a column is not a dump with bad rows, it is the wrong file

A correction arrives as a new revision, so it becomes a new row and the old
row stays where it was. Two payloads under one revision are never resolved by
last-writer-wins; the later one goes to the quarantine list and names the
recorded version it collided with.

## Replay rules

`availability_at(events, cutoff=...)` replays the journal as of one instant:

- A report whose visibility instant is after the cutoff does not enter the
  snapshot. It is listed in `withheld`, and `withheld_reasons` says why, so the
  output shows what was excluded instead of hiding it. A late lineup
  announcement therefore cannot reach an earlier forecast.
- Visibility is `first_seen_at` when the row has one, else `published_at`. A
  report published before the cutoff but first read after it was not available
  to the run that froze the forecast, so it is withheld with
  `first seen after the cutoff` even though its publication time looks safe.
  Requiring both instants is what `docs/PRD.md` asks for.
- A report with `first_seen_at` earlier than its own `published_at` is rejected
  at load: the pipeline cannot read a report before it exists.
- Among visible reports, the newest publication wins.
- A correction (`supersedes`) must name the report currently applied for that
  player. Pointing at a report published later, at an event id that does not
  exist, or at itself is rejected.
- A correction whose original was never visible before the cutoff is withheld
  with `supersedes a report not yet visible`. Applying it alone would describe
  a correction to a history the run never saw, so the row is kept out and the
  player stays at whatever the visible rows say.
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
python run_nba_ingest.py           # synthetic demo: two dumps, duplicates, quarantine
python -m unittest tests.test_nba_journal tests.test_nba_ingest -v
```

The demo prints the visible reports, the superseded chain, the withheld report,
the status at cutoff, the resulting regulation allocation, and one line per
gate. It exits non-zero if any gate stops rejecting its malformed input.

`run_nba_ingest.py` writes two dumps to `build/synthetic-nba-ingest/`, ingests
them at one clock, runs a second pass at a later clock, prints every accepted
row with its first sighting, every duplicate, every quarantined row with its
reason, then replays the merged journal at both cutoffs and checks that the
report first seen later stays out of the earlier one.

## What it does not do

- It does not estimate minutes or look up replacements. Those stay in
  `rotation.py`.
- It does not authenticate a source. `source` is a label the caller supplies and
  is only checked for being non-empty.
- It does not fetch anything. Ingest reads files that are already on disk; a
  collector that talks to a network is a different job with different failure
  modes.
- It does not rate forecast quality. A journal alone cannot show whether
  availability information is useful, only whether a given run was allowed to
  see the report it used.

## Not yet modeled

`docs/PRD.md` keeps event time, source publish time, and first-seen time apart.
This schema now stores publication and first sighting, and a version enters a
snapshot only if both fall before the cutoff. What is still missing:

- Event time. "The player was ruled out on Tuesday for Thursday's game" and
  "ruled out an hour before tip-off" keep the same row here.
- A live collector. Ingest turns dumps that already exist into journal rows;
  nothing here schedules a fetch, retries a failed one, or notices that a source
  went quiet, so a clean run shows the reader is honest, not that a feed exists.
- `published_at` stays required rather than "if known". A report whose
  publication time nobody recorded is rejected, which is stricter than the PRD
  and safe until there is a source that reliably omits it.

