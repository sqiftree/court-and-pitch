"""Synthetic M3 ingest demo: raw dumps in, journal rows out, quarantine listed.

All inputs are made up. Nothing here is a measured performance claim.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from courtpitch.nba.ingest import RAW_COLUMNS, ingest_sources, run_negative_controls
from courtpitch.nba.journal import availability_at

TZ = timezone.utc
FIRST_CLOCK = datetime(2026, 1, 10, 17, 0, tzinfo=TZ)
SECOND_CLOCK = FIRST_CLOCK + timedelta(minutes=30)

DUMP_A = [
    # source, record, revision, team, player, status, published_at
    ("wire", "g1-s1", "1", "HOM", "s1", "confirmed_out", "2026-01-10T16:00:00+00:00"),
    ("wire", "g1-s2", "1", "HOM", "s2", "available", "2026-01-10T15:30:00+00:00"),
]

DUMP_B = [
    # the same first report, sent again
    ("wire", "g1-s1", "1", "HOM", "s1", "confirmed_out", "2026-01-10T16:00:00+00:00"),
    # a correction: new revision, later publication
    ("wire", "g1-s1", "2", "HOM", "s1", "available", "2026-01-10T16:40:00+00:00"),
    # an untrusted report: the source has no status like this
    ("wire", "g1-s3", "1", "HOM", "s3", "doubtful", "2026-01-10T16:20:00+00:00"),
    # an untrusted report: no offset on the publication time
    ("wire", "g1-s4", "1", "HOM", "s4", "available", "2026-01-10T16:25:00"),
]

# a later dump, picked up in a second ingest pass
DUMP_C = [
    ("wire", "g1-s6", "1", "HOM", "s6", "confirmed_out", "2026-01-10T17:20:00+00:00"),
    # the revision already recorded, now with a different payload
    ("wire", "g1-s2", "1", "HOM", "s2", "confirmed_out", "2026-01-10T15:30:00+00:00"),
]


def write_dump(path: Path, rows: list[tuple[str, ...]]) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(RAW_COLUMNS)
        writer.writerows(rows)
    return path


def show(name: str, result) -> None:
    print(f"{name} at {result.clock.isoformat()}")
    print(f"  accepted: {result.new_rows}")
    for event in result.accepted:
        print(f"    + {event.event_id:<14} {event.player_id} {event.status:<13} first seen {event.first_seen_at.isoformat()}")
    print(f"  duplicates: {', '.join(result.duplicates) or 'none'}")
    print(f"  quarantined: {len(result.quarantined)}")
    for entry in result.quarantined:
        print(f"    ! {entry.describe()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="build/synthetic-nba-ingest", type=Path)
    args = parser.parse_args(argv)

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    dump_a = write_dump(out / "dump-a.csv", DUMP_A)
    dump_b = write_dump(out / "dump-b.csv", DUMP_B)
    dump_c = write_dump(out / "dump-c.csv", DUMP_C)

    first = ingest_sources([dump_a, dump_b], clock=FIRST_CLOCK)
    show("ingest", first)

    second = ingest_sources([dump_b, dump_c, dump_a], clock=SECOND_CLOCK, existing=first.journal)
    show("ingest", second)

    journal_path = second.write_journal(out / "journal.csv")
    print(f"journal: {journal_path} ({len(second.journal)} rows, old first sightings kept)")

    early = availability_at(second.journal, cutoff=FIRST_CLOCK)
    late = availability_at(second.journal, cutoff=SECOND_CLOCK)
    print(f"  replay at {early.cutoff.isoformat()}: s1 {early.status('HOM', 's1')}, s6 {early.status('HOM', 's6')}")
    print(f"  replay at {late.cutoff.isoformat()}: s1 {late.status('HOM', 's1')}, s6 {late.status('HOM', 's6')}")
    if early.status("HOM", "s1") != "available":
        print("  the correction did not replace the earlier report")
        return 1
    if early.status("HOM", "s6") != "unknown" or late.status("HOM", "s6") != "confirmed_out":
        print("  a report first seen after a cutoff was applied before it")
        return 1

    checks = run_negative_controls()
    print("  gates")
    for check in checks:
        state = "rejected" if check["rejected"] else "ACCEPTED"
        print(f"    {state}: {check['control']}")
    failed = [check for check in checks if not check["rejected"]]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
