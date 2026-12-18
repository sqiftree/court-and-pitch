"""NBA modules. M3 starts with rotation minutes and overtime constraints."""

from .rotation import (
    AllocationResult,
    OvertimeResult,
    RotationConstraintError,
    RotationError,
    RotationPlayer,
    TemporalLeakageError,
    allocate_overtime,
    allocate_regulation,
    chance_of_playing,
    run_negative_controls,
    with_substitution,
)

__all__ = [
    "AllocationResult",
    "OvertimeResult",
    "RotationConstraintError",
    "RotationError",
    "RotationPlayer",
    "TemporalLeakageError",
    "allocate_overtime",
    "allocate_regulation",
    "chance_of_playing",
    "run_negative_controls",
    "with_substitution",
]
