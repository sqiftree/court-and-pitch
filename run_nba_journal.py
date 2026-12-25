"""Synthetic M3 availability demo: replay a journal at one cutoff, then allocate.

All inputs are made up. Nothing here is a measured performance claim.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

from courtpitch.nba.journal import (
    AvailabilityEvent,
    availability_at,
    run_negative_controls,
    with_availability,
)
from courtpitch.nba.rotation import RotationPlayer, allocate_regulation

TZ = timezone(timedelta(hours=-5))
CUTOFF = datetime(2026, 1, 10, 18, 0, tzinfo=TZ)
ROSTER = [
    ("s1", "starter"),
    ("s2", "starter"),
    ("s3", "starter"),
    ("s4", "starter"),
    ("s5", "starter"),
    ("r1", "rotation"),
    ("r2", "rotation"),
    ("r3", "rotation"),
    ("b1", "bench"),
    ("b2", "bench"),
    ("b3", "bench"),
]


def at(hours: int, minutes: int = 0) -> datetime:
    return datetime(2026, 1, 10, hours, minutes, tzinfo=TZ)


JOURNAL = [
    AvailabilityEvent("ev-01", "HOM", "s1", "confirmed_out", at(16, 0), source="synthetic"),
    AvailabilityEvent("ev-02", "HOM", "s4", "uncertain", at(17, 0), source="synthetic"),
    AvailabilityEvent("ev-03", "HOM", "s5", "available", at(17, 30), source="synthetic"),
    AvailabilityEvent(
        "ev-04", "HOM", "s4", "available", at(17, 40), supersedes="ev-02", source="synthetic"
    ),
    AvailabilityEvent("ev-05", "HOM", "r1", "confirmed_out", at(19, 0), source="synthetic"),
]


def main() -> int:
    snapshot = availability_at(JOURNAL, cutoff=CUTOFF)
    print(f"journal replay at {CUTOFF.isoformat()} (synthetic)")
    print(f"  visible reports: {', '.join(e.event_id for e in snapshot.applied)}")
    print(f"  superseded: {', '.join(snapshot.superseded) or 'none'}")
    print(f"  withheld (published after cutoff): {', '.join(snapshot.withheld) or 'none'}")

    roster = [RotationPlayer(pid, "HOM", role) for pid, role in ROSTER]
    players = with_availability(roster, snapshot)
    print("  status at cutoff")
    for player in players:
        seen = player.published_at.isoformat() if player.published_at else "no report"
        print(f"    {player.player_id:>3} {player.status:<13} {seen}")

    allocation = allocate_regulation(players, cutoff=CUTOFF)
    print("  regulation minutes from that snapshot")
    for pid, minutes in allocation.minutes.items():
        print(f"    {pid:>3} {minutes:>3}")
    print(f"    total {allocation.total}")
    print(f"    unavailable: {', '.join(allocation.unavailable) or 'none'}")
    for absent, sub in allocation.replacements.items():
        print(f"    replacement: {absent} -> {sub}")

    checks = run_negative_controls()
    print("  gates")
    for check in checks:
        state = "rejected" if check["rejected"] else "ACCEPTED"
        print(f"    {state}: {check['control']}")
    failed = [c for c in checks if not c["rejected"]]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
