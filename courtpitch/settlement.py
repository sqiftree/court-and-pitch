"""Pure settlement rules for frozen synthetic 1X2 parlay slips.

This module has no storage (SQLite) or rendering (HTML) dependencies.

Sandbox settlement rules (``m4-sandbox-1x2-v1``):
- Any lost leg settles the whole slip as ``lost``, even if other legs are
  still ``pending``.
- Otherwise, any active ``pending`` leg keeps the slip ``pending``.
- Postponement alone keeps a leg ``pending``; it is never treated as a loss.
- If all legs are ``void``, the slip settles as ``void`` (settled factor 1.00).
- If all remaining non-void legs are ``won`` (with at least one active leg),
  the slip settles as ``won``.
- Void legs contribute a factor of 1 to the settled quote for settlement only;
  the frozen original combined quote is never overwritten.
- Exact stored quotes are multiplied before rounding half-up once at display.
  Missing quotes on active legs never invent a numeric settled quote.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from courtpitch.parlay import (
    OUTCOMES,
    FrozenSlip,
    FrozenSlipLeg,
    exact_decimal_quote,
    format_decimal_quote,
)

RESULT_STATUSES: Tuple[str, ...] = ("pending", "postponed", "final", "void")
LEG_STATUSES: Tuple[str, ...] = ("pending", "won", "lost", "void")
SLIP_STATUSES: Tuple[str, ...] = ("pending", "won", "lost", "void")


class SettlementError(ValueError):
    """Raised when a match result revision or settlement input is invalid."""


def _parse_utc_iso(value: Union[str, datetime], field: str) -> str:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError as error:
            raise SettlementError(f"{field} is not valid ISO 8601: {value!r}") from error
    else:
        raise SettlementError(f"{field} must be an ISO 8601 timestamp with offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SettlementError(f"{field} must include an explicit UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc).isoformat()


def _outcome_from_goals(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "H"
    if home_goals == away_goals:
        return "D"
    return "A"


@dataclass(frozen=True)
class MatchResultRevision:
    """One versioned observation or correction of a fixture result."""

    fixture_id: str
    result_version: int
    observed_at: str
    status: str
    actual_outcome: Optional[str]
    home_goals: Optional[int] = None
    away_goals: Optional[int] = None
    void_reason: Optional[str] = None
    supersedes_version: Optional[int] = None
    note: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.fixture_id, str) or not self.fixture_id.strip():
            raise SettlementError("fixture_id must be a non-empty string")
        if type(self.result_version) is not int or self.result_version < 1:
            raise SettlementError("result_version must be a positive integer")
        if self.status not in RESULT_STATUSES:
            raise SettlementError(
                f"status must be one of {RESULT_STATUSES}, got {self.status!r}"
            )
        normalized_observed = _parse_utc_iso(self.observed_at, "observed_at")
        object.__setattr__(self, "observed_at", normalized_observed)

        if self.supersedes_version is not None:
            if (
                type(self.supersedes_version) is not int
                or self.supersedes_version < 1
                or self.supersedes_version >= self.result_version
            ):
                raise SettlementError(
                    "supersedes_version must be a positive integer less than result_version"
                )
        elif self.result_version > 1:
            raise SettlementError(
                "correction revisions (result_version > 1) must specify supersedes_version"
            )

        if self.status == "final":
            if self.actual_outcome not in OUTCOMES:
                raise SettlementError(
                    f"final result requires actual_outcome in {OUTCOMES}, got {self.actual_outcome!r}"
                )
            if (self.home_goals is None) != (self.away_goals is None):
                raise SettlementError("home_goals and away_goals must both be set or both None")
            if self.home_goals is not None and self.away_goals is not None:
                if (
                    type(self.home_goals) is not int
                    or type(self.away_goals) is not int
                    or self.home_goals < 0
                    or self.away_goals < 0
                ):
                    raise SettlementError("home_goals and away_goals must be non-negative integers")
                derived = _outcome_from_goals(self.home_goals, self.away_goals)
                if derived != self.actual_outcome:
                    raise SettlementError(
                        f"score {self.home_goals}-{self.away_goals} implies {derived}, "
                        f"not {self.actual_outcome}"
                    )
        elif self.status == "void":
            if self.actual_outcome is not None:
                raise SettlementError("void result must have actual_outcome=None")
            if not isinstance(self.void_reason, str) or not self.void_reason.strip():
                raise SettlementError("void result requires a non-empty void_reason")
        else:
            if self.actual_outcome is not None:
                raise SettlementError(f"{self.status} result must have actual_outcome=None")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "result_version": self.result_version,
            "observed_at": self.observed_at,
            "status": self.status,
            "actual_outcome": self.actual_outcome,
            "home_goals": self.home_goals,
            "away_goals": self.away_goals,
            "void_reason": self.void_reason,
            "supersedes_version": self.supersedes_version,
            "note": self.note,
        }


@dataclass(frozen=True)
class SettledLeg:
    """Settlement state for one frozen slip leg."""

    fixture_id: str
    home: str
    away: str
    outcome: str
    pick_label: str
    status: str
    original_quote_exact: Optional[str]
    original_quote_display: Optional[str]
    settlement_factor_exact: Optional[str]
    result_version: Optional[int]
    result_status: Optional[str]
    actual_outcome: Optional[str]
    void_reason: Optional[str]
    observed_at: Optional[str]
    supersedes_version: Optional[int]
    note: Optional[str]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "home": self.home,
            "away": self.away,
            "outcome": self.outcome,
            "pick_label": self.pick_label,
            "status": self.status,
            "original_quote_exact": self.original_quote_exact,
            "original_quote_display": self.original_quote_display,
            "settlement_factor_exact": self.settlement_factor_exact,
            "result_version": self.result_version,
            "result_status": self.result_status,
            "actual_outcome": self.actual_outcome,
            "void_reason": self.void_reason,
            "observed_at": self.observed_at,
            "supersedes_version": self.supersedes_version,
            "note": self.note,
        }


@dataclass(frozen=True)
class SlipSettlement:
    """Whole-slip settlement evaluation keeping original frozen quotes intact."""

    slip_id: str
    rule_version: str
    status: str
    legs: Tuple[SettledLeg, ...]
    original_combined_quote_exact: Optional[str]
    original_combined_quote_display: Optional[str]
    settled_quote_exact: Optional[str]
    settled_quote_display: Optional[str]
    active_leg_count: int
    won_leg_count: int
    lost_leg_count: int
    void_leg_count: int
    pending_leg_count: int
    result_versions: Mapping[str, int]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "slip_id": self.slip_id,
            "rule_version": self.rule_version,
            "status": self.status,
            "original_combined_quote_exact": self.original_combined_quote_exact,
            "original_combined_quote_display": self.original_combined_quote_display,
            "settled_quote_exact": self.settled_quote_exact,
            "settled_quote_display": self.settled_quote_display,
            "active_leg_count": self.active_leg_count,
            "won_leg_count": self.won_leg_count,
            "lost_leg_count": self.lost_leg_count,
            "void_leg_count": self.void_leg_count,
            "pending_leg_count": self.pending_leg_count,
            "result_versions": dict(self.result_versions),
            "legs": [leg.to_payload() for leg in self.legs],
        }


def settle_leg(
    leg: FrozenSlipLeg,
    result: Optional[MatchResultRevision],
) -> SettledLeg:
    """Evaluate one frozen leg against an optional match result revision."""

    if result is not None and result.fixture_id != leg.fixture_id:
        raise SettlementError(
            f"result fixture_id {result.fixture_id!r} does not match leg {leg.fixture_id!r}"
        )

    if result is None or result.status in ("pending", "postponed"):
        return SettledLeg(
            fixture_id=leg.fixture_id,
            home=leg.home,
            away=leg.away,
            outcome=leg.outcome,
            pick_label=leg.pick_label,
            status="pending",
            original_quote_exact=leg.quote_exact,
            original_quote_display=leg.quote_display,
            settlement_factor_exact=leg.quote_exact,
            result_version=result.result_version if result is not None else None,
            result_status=result.status if result is not None else "pending",
            actual_outcome=None,
            void_reason=None,
            observed_at=result.observed_at if result is not None else None,
            supersedes_version=result.supersedes_version if result is not None else None,
            note=result.note if result is not None else None,
        )

    if result.status == "void":
        return SettledLeg(
            fixture_id=leg.fixture_id,
            home=leg.home,
            away=leg.away,
            outcome=leg.outcome,
            pick_label=leg.pick_label,
            status="void",
            original_quote_exact=leg.quote_exact,
            original_quote_display=leg.quote_display,
            settlement_factor_exact="1",
            result_version=result.result_version,
            result_status="void",
            actual_outcome=None,
            void_reason=result.void_reason,
            observed_at=result.observed_at,
            supersedes_version=result.supersedes_version,
            note=result.note,
        )

    leg_status = "won" if result.actual_outcome == leg.outcome else "lost"
    return SettledLeg(
        fixture_id=leg.fixture_id,
        home=leg.home,
        away=leg.away,
        outcome=leg.outcome,
        pick_label=leg.pick_label,
        status=leg_status,
        original_quote_exact=leg.quote_exact,
        original_quote_display=leg.quote_display,
        settlement_factor_exact=leg.quote_exact if leg_status == "won" else None,
        result_version=result.result_version,
        result_status="final",
        actual_outcome=result.actual_outcome,
        void_reason=None,
        observed_at=result.observed_at,
        supersedes_version=result.supersedes_version,
        note=result.note,
    )


def settle_slip(
    slip: FrozenSlip,
    results_by_fixture: Mapping[str, MatchResultRevision],
) -> SlipSettlement:
    """Evaluate a whole frozen slip using exact arithmetic and sandbox rules."""

    if not slip.legs:
        raise SettlementError("cannot settle a slip with no legs")

    settled_legs: List[SettledLeg] = []
    result_versions: Dict[str, int] = {}
    for leg in slip.legs:
        result = results_by_fixture.get(leg.fixture_id)
        if result is not None:
            result_versions[leg.fixture_id] = result.result_version
        settled_legs.append(settle_leg(leg, result))

    won_count = sum(1 for item in settled_legs if item.status == "won")
    lost_count = sum(1 for item in settled_legs if item.status == "lost")
    void_count = sum(1 for item in settled_legs if item.status == "void")
    pending_count = sum(1 for item in settled_legs if item.status == "pending")
    active_count = len(settled_legs) - void_count

    if lost_count > 0:
        slip_status = "lost"
    elif pending_count > 0:
        slip_status = "pending"
    elif void_count == len(settled_legs):
        slip_status = "void"
    else:
        slip_status = "won"

    settled_quote_exact: Optional[str] = None
    settled_quote_display: Optional[str] = None

    if slip_status == "void":
        settled_quote_exact = "1"
        settled_quote_display = "1.00"
    elif slip_status == "won":
        product = Decimal("1")
        missing_required_quote = False
        for item in settled_legs:
            if item.status == "void":
                continue
            if item.original_quote_exact is None:
                missing_required_quote = True
                break
            product *= Decimal(item.original_quote_exact)
        if not missing_required_quote:
            settled_quote_exact = exact_decimal_quote(product)
            settled_quote_display = format_decimal_quote(product)

    return SlipSettlement(
        slip_id=slip.slip_id,
        rule_version=slip.rule_version,
        status=slip_status,
        legs=tuple(settled_legs),
        original_combined_quote_exact=slip.combined_quote_exact,
        original_combined_quote_display=slip.combined_quote_display,
        settled_quote_exact=settled_quote_exact,
        settled_quote_display=settled_quote_display,
        active_leg_count=active_count,
        won_leg_count=won_count,
        lost_leg_count=lost_count,
        void_leg_count=void_count,
        pending_leg_count=pending_count,
        result_versions=result_versions,
    )
