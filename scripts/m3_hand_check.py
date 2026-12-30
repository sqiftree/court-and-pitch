"""Verify the M3 rotation demo against a hand-computed roster (M3 hardening).

Synthetic inputs only; the expected numbers are derived by hand in this file,
not fitted. The checks are explicit raises instead of ``assert`` statements,
so running this with ``python -O`` cannot strip them and turn a broken
allocation into a pass. If any check fails the script exits non-zero.
"""

from __future__ import annotations

from datetime import datetime

from courtpitch.nba.rotation import (
    AllocationResult,
    RotationPlayer,
    allocate_overtime,
    allocate_regulation,
)

CUTOFF = datetime(2026, 1, 10, 18, 0)

# Hand-checked roster: weights are base minutes times chance of playing.
#   s1, s2 available starters (32 each); s3 confirmed_out (0);
#   s4 unknown (32*0.85=27.2); s5 uncertain (32*0.5=16).
#   r1..r3 rotation (18), b1..b3 bench (8). Weight sum = 185.2.
# s3's replacement is r1 (highest-base non-starter), so r1 gains the absent
# starter's 32 base minutes: r1 weight 50, sum 217.2.
ROSTER = [
    RotationPlayer("s1", "HOM", "starter"),
    RotationPlayer("s2", "HOM", "starter"),
    RotationPlayer("s3", "HOM", "starter", status="confirmed_out"),
    RotationPlayer("s4", "HOM", "starter", status="unknown"),
    RotationPlayer("s5", "HOM", "starter", status="uncertain"),
    RotationPlayer("r1", "HOM", "rotation"),
    RotationPlayer("r2", "HOM", "rotation"),
    RotationPlayer("r3", "HOM", "rotation"),
    RotationPlayer("b1", "HOM", "bench"),
    RotationPlayer("b2", "HOM", "bench"),
    RotationPlayer("b3", "HOM", "bench"),
]


class HandCheckError(RuntimeError):
    """A hand-computed expectation did not match what the code produced."""


def _require(condition: bool, message: str) -> None:
    """Raise unless ``condition`` holds, even under ``python -O``.

    ``assert`` is stripped when Python runs optimized, which would let a wrong
    allocation print "OK" and exit 0. This guard survives that flag.
    """
    if not condition:
        raise HandCheckError(message)


def _expected_minutes() -> dict[str, int]:
    weights = {"s1": 32.0, "s2": 32.0, "s3": 0.0, "s4": 27.2, "s5": 16.0,
               "r1": 50.0, "r2": 18.0, "r3": 18.0,
               "b1": 8.0, "b2": 8.0, "b3": 8.0}
    total = sum(weights.values())
    _require(
        abs(total - 217.2) < 1e-9,
        f"hand weights must sum to 217.2, got {total!r}",
    )
    quotas = {pid: 240 * w / total for pid, w in weights.items()}
    floor = {pid: int(q) for pid, q in quotas.items()}
    short = 240 - sum(floor.values())
    order = sorted(quotas, key=lambda pid: (-(quotas[pid] - floor[pid]), pid))
    for pid in order[:short]:
        floor[pid] += 1
    return floor


def main() -> int:
    allocation = allocate_regulation(ROSTER, cutoff=CUTOFF)
    _require(
        isinstance(allocation, AllocationResult),
        f"allocate_regulation must return AllocationResult, got {type(allocation).__name__}",
    )
    _require(
        allocation.total == 240,
        f"regulation total must be 240, got {allocation.total!r}",
    )
    _require(
        allocation.minutes["s3"] == 0,
        f"confirmed_out starter must get 0 minutes, got {allocation.minutes['s3']!r}",
    )
    _require(
        allocation.replacements == {"s3": "r1"},
        f"replacement must be {{'s3': 'r1'}}, got {allocation.replacements!r}",
    )
    _require(
        allocation.unavailable == ("s3",),
        f"unavailable must be ('s3',), got {allocation.unavailable!r}",
    )

    expected = _expected_minutes()
    _require(
        allocation.minutes == expected,
        f"minutes differ from the hand computation: got {allocation.minutes!r}, "
        f"expected {expected!r}",
    )

    overtime = allocate_overtime(ROSTER, cutoff=CUTOFF, periods=2)
    _require(
        overtime.total == 50,
        f"overtime total must be 50, got {overtime.total!r}",
    )
    _require(
        sum(1 for m in overtime.minutes.values() if m > 0) == 5,
        "overtime must use exactly 5 players",
    )

    print("m3 hand-check: 240 total, replacement s3->r1, overtime 50 minutes OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
