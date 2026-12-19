"""Synthetic M3 rotation demo: prints a 240-minute allocation and the gates.

All inputs are made up. Nothing here is a measured performance claim.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import datetime

from courtpitch.nba.rotation import (
    allocate_overtime,
    allocate_regulation,
    run_negative_controls,
    with_substitution,
)

CUTOFF = datetime(2026, 1, 10, 18, 0)
ROSTER = [
    ("s1", "starter", "available"),
    ("s2", "starter", "available"),
    ("s3", "starter", "confirmed_out"),
    ("s4", "starter", "unknown"),
    ("s5", "starter", "uncertain"),
    ("r1", "rotation", "available"),
    ("r2", "rotation", "available"),
    ("r3", "rotation", "available"),
    ("b1", "bench", "available"),
    ("b2", "bench", "available"),
    ("b3", "bench", "available"),
]


def main() -> int:
    from courtpitch.nba.rotation import RotationPlayer

    players = [RotationPlayer(pid, "HOM", role, status=st) for pid, role, st in ROSTER]
    allocation = allocate_regulation(players, cutoff=CUTOFF)
    print("team HOM regulation minutes (synthetic roster)")
    for pid, minutes in allocation.minutes.items():
        print(f"  {pid:>3} {minutes:>3}")
    print(f"  total {allocation.total}")
    print(f"  unavailable: {', '.join(allocation.unavailable) or 'none'}")
    for absent, sub in allocation.replacements.items():
        print(f"  replacement: {absent} -> {sub}")

    swapped = with_substitution(allocation, "s1", "b1")
    print(f"after swapping s1 and b1, total is still {swapped.total}")

    overtime = allocate_overtime(players, cutoff=CUTOFF, periods=1)
    print(f"overtime (1 period) total {overtime.total}: " + ", ".join(
        f"{pid}={m}" for pid, m in overtime.minutes.items()
    ))

    checks = run_negative_controls()
    for check in checks:
        state = "rejected" if check["rejected"] else "ACCEPTED"
        print(f"  gate {state}: {check['control']}")
    failed = [c for c in checks if not c["rejected"]]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
