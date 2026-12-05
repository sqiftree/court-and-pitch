"""Synthetic 1X2 parlay slip builder and review logic.

Implements the Build and Review stages of the M4 first release for distinct
pre-match football 1X2 fixtures:

- Selections carry forecast model probabilities separately from synthetic
  decimal quotes.
- Selecting the same fixture outcome twice is idempotent and never creates a
  duplicate leg.
- Selecting a different 1X2 outcome on the same fixture replaces the existing
  leg in place rather than adding a second leg.
- For two or more distinct fixtures, the combined decimal quote is the exact
  product of the synthetic decimal quotes when every leg has a quote. If any
  leg is missing a quote, the combined quote is omitted while keeping the
  selection visible. Quote payloads therefore carry ``decimal_quote`` (the
  value rounded half-up to two decimals for display) next to
  ``decimal_quote_exact`` (the stored value used for arithmetic), so display
  rounding never feeds back into the combined quote.
- Combined win probability is never inferred by multiplying marginal
  probabilities without a dependence model; it is reported as ``not_estimable``
  together with Frechet bounds.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

from courtpitch.forecast import Forecast

OUTCOMES: Tuple[str, ...] = ("H", "D", "A")
DEFAULT_MARKET = "1X2"
DEFAULT_RULE_VERSION = "m4-sandbox-1x2-v1"
DEFAULT_QUOTE_VERSION = "v1"
PROB_TOLERANCE = 1e-9


class ParlayError(ValueError):
    """Raised when a quote, fixture option, or selection violates slip rules."""


@dataclass(frozen=True)
class QuoteChange:
    """Old and new synthetic quote values surfaced when a draft quote drifts."""

    fixture_id: str
    outcome: str
    old_quote: Optional[str]
    new_quote: Optional[str]
    old_quote_version: Optional[str]
    new_quote_version: Optional[str]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "outcome": self.outcome,
            "old_quote": self.old_quote,
            "new_quote": self.new_quote,
            "old_quote_version": self.old_quote_version,
            "new_quote_version": self.new_quote_version,
        }


class DraftQuoteDriftError(ParlayError):
    """Raised when freezing a draft whose quotes changed without acknowledgement."""

    def __init__(self, changes: Tuple[QuoteChange, ...], message: Optional[str] = None) -> None:
        self.changes = tuple(changes)
        summary = ", ".join(
            f"{c.fixture_id}.{c.outcome}: {c.old_quote or 'missing'} -> {c.new_quote or 'missing'}"
            for c in self.changes
        )
        super().__init__(
            message
            or f"draft quotes changed since review and require explicit acknowledgement ({summary})"
        )


def _parse_utc_iso(value: Any, field: str) -> str:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as error:
            raise ParlayError(f"{field} is not valid ISO 8601: {value!r}") from error
    else:
        raise ParlayError(f"{field} must be a non-empty ISO 8601 timestamp with offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ParlayError(f"{field} must include an explicit UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc).isoformat()


def _parse_decimal_quote(raw: Any, field: str = "decimal_quote") -> Optional[Decimal]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ParlayError(f"{field} cannot be a boolean")
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, (str, int, float)):
        text = str(raw).strip()
        if not text:
            raise ParlayError(f"{field} cannot be empty")
        try:
            value = Decimal(text)
        except InvalidOperation as error:
            raise ParlayError(f"{field} is not a valid decimal number: {raw!r}") from error
    else:
        raise ParlayError(f"{field} must be a decimal number or null")

    if not value.is_finite():
        raise ParlayError(f"{field} must be finite")
    if value <= Decimal("1"):
        raise ParlayError(f"{field} must be greater than 1.00, got {value}")
    return value


def format_decimal_quote(value: Decimal) -> str:
    """Format a decimal quote to two decimal places for display."""

    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def exact_decimal_quote(value: Decimal) -> str:
    """Return the stored quote exactly as a plain decimal string (no exponent).

    Display uses :func:`format_decimal_quote`, but combined-quote arithmetic
    must start from the stored value. Rounding each leg to two decimals before
    multiplying changes the result (``1.235 * 1.235`` becomes ``1.54`` instead
    of ``1.53``), so payloads carry both strings.
    """

    return format(value, "f")


def _validate_probs(probs: Mapping[str, float]) -> Dict[str, float]:
    if not isinstance(probs, Mapping):
        raise ParlayError("probs must be a mapping")
    if set(probs.keys()) != set(OUTCOMES):
        raise ParlayError("probs must contain exactly keys H, D, and A")
    validated: Dict[str, float] = {}
    total = 0.0
    for code in OUTCOMES:
        raw = probs[code]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ParlayError(f"probability for {code} must be numeric")
        value = float(raw)
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise ParlayError(f"probability for {code} must be in [0, 1], got {raw!r}")
        validated[code] = value
        total += value
    if abs(total - 1.0) > PROB_TOLERANCE:
        raise ParlayError(f"probabilities must sum to 1.0, got {total}")
    return validated


@dataclass(frozen=True)
class SyntheticQuote:
    """One synthetic decimal quote for a single fixture and 1X2 outcome."""

    fixture_id: str
    outcome: str
    decimal_quote: Optional[Decimal]
    source: str
    observed_at: str
    market_rule: str
    synthetic: bool = True
    market: str = DEFAULT_MARKET
    quote_version: str = DEFAULT_QUOTE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.fixture_id, str) or not self.fixture_id.strip():
            raise ParlayError("fixture_id must be a non-empty string")
        if self.outcome not in OUTCOMES:
            raise ParlayError(f"outcome must be one of {OUTCOMES}, got {self.outcome!r}")
        if self.synthetic is not True:
            raise ParlayError("only synthetic quotes are allowed in this simulator")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ParlayError("quote source must be a non-empty string")
        if not isinstance(self.market_rule, str) or not self.market_rule.strip():
            raise ParlayError("quote market_rule must be a non-empty string")
        if self.market != DEFAULT_MARKET:
            raise ParlayError(f"only {DEFAULT_MARKET} market is supported, got {self.market!r}")
        if not isinstance(self.quote_version, str) or not self.quote_version.strip():
            raise ParlayError("quote_version must be a non-empty string")
        normalized_observed = _parse_utc_iso(self.observed_at, "observed_at")
        parsed_quote = _parse_decimal_quote(self.decimal_quote, "decimal_quote")
        object.__setattr__(self, "observed_at", normalized_observed)
        object.__setattr__(self, "decimal_quote", parsed_quote)

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "market": self.market,
            "outcome": self.outcome,
            "decimal_quote": (
                format_decimal_quote(self.decimal_quote)
                if self.decimal_quote is not None
                else None
            ),
            "decimal_quote_exact": (
                exact_decimal_quote(self.decimal_quote)
                if self.decimal_quote is not None
                else None
            ),
            "quote_version": self.quote_version,
            "source": self.source,
            "observed_at": self.observed_at,
            "market_rule": self.market_rule,
            "synthetic": self.synthetic,
        }


@dataclass(frozen=True)
class FixtureOption:
    """A pre-match 1X2 fixture backed by a forecast and optional synthetic quotes."""

    fixture_id: str
    kickoff: str
    home: str
    away: str
    prediction_id: str
    probs: Mapping[str, float]
    quotes: Mapping[str, SyntheticQuote]
    mode: str
    as_of: str
    snapshot_hash: str
    schedule_revision: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.fixture_id or not self.home or not self.away:
            raise ParlayError("fixture_id, home, and away must be non-empty")
        if self.home == self.away:
            raise ParlayError("home and away teams must differ")
        if not self.prediction_id:
            raise ParlayError("prediction_id must be non-empty")
        normalized_kickoff = _parse_utc_iso(self.kickoff, "kickoff")
        normalized_as_of = _parse_utc_iso(self.as_of, "as_of")
        validated_probs = _validate_probs(self.probs)

        validated_quotes: Dict[str, SyntheticQuote] = {}
        for outcome, quote in self.quotes.items():
            if outcome not in OUTCOMES:
                raise ParlayError(f"unknown quote outcome {outcome!r}")
            if not isinstance(quote, SyntheticQuote):
                raise ParlayError("quotes values must be SyntheticQuote instances")
            if quote.fixture_id != self.fixture_id or quote.outcome != outcome:
                raise ParlayError(
                    f"quote mismatch for fixture {self.fixture_id} outcome {outcome}"
                )
            validated_quotes[outcome] = quote

        object.__setattr__(self, "kickoff", normalized_kickoff)
        object.__setattr__(self, "as_of", normalized_as_of)
        object.__setattr__(self, "probs", validated_probs)
        object.__setattr__(self, "quotes", validated_quotes)

    def pick_label(self, outcome: str) -> str:
        if outcome == "H":
            return f"{self.home} win"
        if outcome == "D":
            return "Draw"
        if outcome == "A":
            return f"{self.away} win"
        raise ParlayError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")


@dataclass(frozen=True)
class SlipLeg:
    """One selected outcome on the draft parlay slip."""

    fixture_id: str
    home: str
    away: str
    kickoff: str
    market: str
    outcome: str
    pick_label: str
    prediction_id: str
    model_probability: float
    quote: Optional[SyntheticQuote]
    schedule_revision: Optional[int] = None
    as_of: Optional[str] = None
    snapshot_hash: Optional[str] = None
    mode: str = "synthetic"

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "home": self.home,
            "away": self.away,
            "kickoff": self.kickoff,
            "market": self.market,
            "outcome": self.outcome,
            "pick_label": self.pick_label,
            "prediction_id": self.prediction_id,
            "fixture_revision": self.schedule_revision,
            "model_probability": self.model_probability,
            "quote": self.quote.to_payload() if self.quote is not None else None,
        }


@dataclass(frozen=True)
class FrozenSlipLeg:
    """Immutable snapshot of one frozen slip leg."""

    fixture_id: str
    home: str
    away: str
    kickoff: str
    market: str
    outcome: str
    pick_label: str
    prediction_id: str
    fixture_revision: Optional[int]
    model_probability: float
    quote_exact: Optional[str]
    quote_display: Optional[str]
    quote_version: Optional[str]
    quote_source: Optional[str]
    quote_observed_at: Optional[str]
    market_rule: Optional[str]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "home": self.home,
            "away": self.away,
            "kickoff": self.kickoff,
            "market": self.market,
            "outcome": self.outcome,
            "pick_label": self.pick_label,
            "prediction_id": self.prediction_id,
            "fixture_revision": self.fixture_revision,
            "model_probability": self.model_probability,
            "quote_exact": self.quote_exact,
            "quote_display": self.quote_display,
            "quote_version": self.quote_version,
            "quote_source": self.quote_source,
            "quote_observed_at": self.quote_observed_at,
            "market_rule": self.market_rule,
        }


@dataclass(frozen=True)
class FrozenSlip:
    """Immutable frozen slip persisted in SQLite and retrieved by ID."""

    slip_id: str
    cutoff: str
    frozen_at: str
    replay: bool
    mode: str
    rule_version: str
    snapshot_hash: str
    legs: Tuple[FrozenSlipLeg, ...]
    combined_quote_exact: Optional[str]
    combined_quote_display: Optional[str]
    joint_probability: Optional[float]
    joint_probability_status: str
    joint_probability_bounds: Optional[Tuple[float, float]]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "slip_id": self.slip_id,
            "cutoff": self.cutoff,
            "frozen_at": self.frozen_at,
            "replay": self.replay,
            "mode": self.mode,
            "rule_version": self.rule_version,
            "snapshot_hash": self.snapshot_hash,
            "leg_count": len(self.legs),
            "slip_type": "single" if len(self.legs) == 1 else "accumulator",
            "combined_quote_exact": self.combined_quote_exact,
            "combined_quote_display": self.combined_quote_display,
            "joint_probability": self.joint_probability,
            "joint_probability_status": self.joint_probability_status,
            "joint_probability_bounds": (
                list(self.joint_probability_bounds)
                if self.joint_probability_bounds is not None
                else None
            ),
            "legs": [leg.to_payload() for leg in self.legs],
        }


def compute_slip_id(
    *,
    cutoff: str,
    mode: str,
    rule_version: str,
    snapshot_hash: str,
    legs: Iterable[FrozenSlipLeg],
) -> str:
    """Compute a stable SHA-256 identity matching Court and Pitch conventions."""

    canonical_legs = [
        {
            "fixture_id": leg.fixture_id,
            "market": leg.market,
            "outcome": leg.outcome,
            "prediction_id": leg.prediction_id,
            "fixture_revision": leg.fixture_revision,
            "quote_exact": leg.quote_exact,
            "quote_version": leg.quote_version,
        }
        for leg in sorted(legs, key=lambda item: (item.fixture_id, item.market, item.outcome))
    ]
    identity = {
        "cutoff": cutoff,
        "mode": mode,
        "rule_version": rule_version,
        "snapshot_hash": snapshot_hash,
        "legs": canonical_legs,
    }
    encoded = json.dumps(
        identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class SlipReview:
    """Review summary for a draft synthetic slip."""

    legs: Tuple[SlipLeg, ...]
    leg_count: int
    slip_type: str
    combined_decimal_quote: Optional[Decimal]
    missing_quote_fixtures: Tuple[str, ...]
    joint_probability: Optional[float]
    joint_probability_status: str
    joint_probability_bounds: Optional[Tuple[float, float]]
    synthetic_only: bool = True

    def to_payload(self) -> Dict[str, Any]:
        return {
            "synthetic_only": self.synthetic_only,
            "leg_count": self.leg_count,
            "slip_type": self.slip_type,
            "combined_decimal_quote": (
                format_decimal_quote(self.combined_decimal_quote)
                if self.combined_decimal_quote is not None
                else None
            ),
            "missing_quote_fixtures": list(self.missing_quote_fixtures),
            "joint_probability": self.joint_probability,
            "joint_probability_status": self.joint_probability_status,
            "joint_probability_bounds": (
                list(self.joint_probability_bounds)
                if self.joint_probability_bounds is not None
                else None
            ),
            "legs": [leg.to_payload() for leg in self.legs],
        }


class ParlaySlip:
    """Mutable draft slip for selecting, replacing, reviewing, and removing 1X2 legs."""

    def __init__(self) -> None:
        self._legs: List[SlipLeg] = []
        self._reviewed: bool = False
        self._pending_quote_changes: Tuple[QuoteChange, ...] = ()

    @property
    def legs(self) -> Tuple[SlipLeg, ...]:
        return tuple(self._legs)

    @property
    def leg_count(self) -> int:
        return len(self._legs)

    @property
    def slip_type(self) -> str:
        count = len(self._legs)
        if count == 0:
            return "empty"
        if count == 1:
            return "single"
        return "accumulator"

    @property
    def is_reviewed(self) -> bool:
        return self._reviewed and not self._pending_quote_changes and bool(self._legs)

    @property
    def requires_review(self) -> bool:
        return bool(self._pending_quote_changes)

    @property
    def pending_quote_changes(self) -> Tuple[QuoteChange, ...]:
        return self._pending_quote_changes

    def mark_reviewed(self) -> SlipReview:
        """Mark the current draft slip as reviewed for freezing."""

        if not self._legs:
            raise ParlayError("cannot review an empty slip")
        if self._pending_quote_changes:
            raise DraftQuoteDriftError(self._pending_quote_changes)
        self._reviewed = True
        return self.review()

    def refresh_quotes(
        self,
        updated_options: Union[Mapping[str, FixtureOption], Iterable[FixtureOption]],
    ) -> Tuple[QuoteChange, ...]:
        """Refresh draft quotes against updated fixture options.

        Any quote change invalidates prior review, records old and new values,
        and requires explicit acknowledgement before freezing.
        """

        if isinstance(updated_options, Mapping):
            options_by_id = dict(updated_options)
        else:
            options_by_id = {option.fixture_id: option for option in updated_options}

        changes: List[QuoteChange] = []
        updated_legs: List[SlipLeg] = []
        for leg in self._legs:
            option = options_by_id.get(leg.fixture_id)
            if option is None:
                updated_legs.append(leg)
                continue
            new_quote = option.quotes.get(leg.outcome)
            old_exact = (
                exact_decimal_quote(leg.quote.decimal_quote)
                if leg.quote is not None and leg.quote.decimal_quote is not None
                else None
            )
            new_exact = (
                exact_decimal_quote(new_quote.decimal_quote)
                if new_quote is not None and new_quote.decimal_quote is not None
                else None
            )
            old_version = leg.quote.quote_version if leg.quote is not None else None
            new_version = new_quote.quote_version if new_quote is not None else None

            if old_exact != new_exact or old_version != new_version:
                changes.append(
                    QuoteChange(
                        fixture_id=leg.fixture_id,
                        outcome=leg.outcome,
                        old_quote=old_exact,
                        new_quote=new_exact,
                        old_quote_version=old_version,
                        new_quote_version=new_version,
                    )
                )
            updated_legs.append(
                SlipLeg(
                    fixture_id=leg.fixture_id,
                    home=leg.home,
                    away=leg.away,
                    kickoff=leg.kickoff,
                    market=leg.market,
                    outcome=leg.outcome,
                    pick_label=leg.pick_label,
                    prediction_id=leg.prediction_id,
                    model_probability=leg.model_probability,
                    quote=new_quote,
                    schedule_revision=leg.schedule_revision,
                    as_of=leg.as_of,
                    snapshot_hash=leg.snapshot_hash,
                    mode=leg.mode,
                )
            )

        self._legs = updated_legs
        if changes:
            self._reviewed = False
            self._pending_quote_changes = tuple(changes)
        return tuple(changes)

    def acknowledge_quote_changes(self) -> SlipReview:
        """Explicitly acknowledge surfaced draft quote changes and re-approve review."""

        if not self._legs:
            raise ParlayError("cannot acknowledge changes on an empty slip")
        self._pending_quote_changes = ()
        self._reviewed = True
        return self.review()

    def select(self, fixture: FixtureOption, outcome: str) -> str:
        """Select a 1X2 outcome for ``fixture``.

        Returns:
            ``"added"`` when a new fixture leg is added,
            ``"unchanged"`` when the same fixture and outcome are already selected,
            ``"replaced"`` when a different outcome on the same fixture replaces the leg.
        """

        if not isinstance(fixture, FixtureOption):
            raise ParlayError("fixture must be a FixtureOption")
        if outcome not in OUTCOMES:
            raise ParlayError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")

        new_leg = SlipLeg(
            fixture_id=fixture.fixture_id,
            home=fixture.home,
            away=fixture.away,
            kickoff=fixture.kickoff,
            market=DEFAULT_MARKET,
            outcome=outcome,
            pick_label=fixture.pick_label(outcome),
            prediction_id=fixture.prediction_id,
            model_probability=fixture.probs[outcome],
            quote=fixture.quotes.get(outcome),
            schedule_revision=fixture.schedule_revision,
            as_of=fixture.as_of,
            snapshot_hash=fixture.snapshot_hash,
            mode=fixture.mode,
        )

        for index, existing in enumerate(self._legs):
            if existing.fixture_id == fixture.fixture_id:
                if existing.outcome == outcome:
                    return "unchanged"
                self._legs[index] = new_leg
                self._reviewed = False
                self._pending_quote_changes = ()
                return "replaced"

        self._legs.append(new_leg)
        self._reviewed = False
        self._pending_quote_changes = ()
        return "added"

    def remove(self, fixture_id: str) -> bool:
        """Remove the leg for ``fixture_id``. Returns True if a leg was removed."""

        for index, existing in enumerate(self._legs):
            if existing.fixture_id == fixture_id:
                del self._legs[index]
                self._reviewed = False
                self._pending_quote_changes = ()
                return True
        return False

    def clear(self) -> None:
        """Remove all selections from the draft slip."""

        self._legs.clear()
        self._reviewed = False
        self._pending_quote_changes = ()

    def review(self) -> SlipReview:
        """Compute the review summary without inventing a joint model probability."""

        legs = tuple(self._legs)
        count = len(legs)
        if count == 0:
            return SlipReview(
                legs=legs,
                leg_count=0,
                slip_type="empty",
                combined_decimal_quote=None,
                missing_quote_fixtures=(),
                joint_probability=None,
                joint_probability_status="empty",
                joint_probability_bounds=None,
            )

        missing: List[str] = []
        product = Decimal("1")
        for leg in legs:
            if leg.quote is None or leg.quote.decimal_quote is None:
                missing.append(leg.fixture_id)
            else:
                product *= leg.quote.decimal_quote

        combined_quote: Optional[Decimal] = None if missing else product.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        if count == 1:
            return SlipReview(
                legs=legs,
                leg_count=1,
                slip_type="single",
                combined_decimal_quote=combined_quote,
                missing_quote_fixtures=tuple(missing),
                joint_probability=legs[0].model_probability,
                joint_probability_status="single_marginal",
                joint_probability_bounds=None,
            )

        probs = [leg.model_probability for leg in legs]
        lower_bound = max(0.0, sum(probs) - (count - 1))
        upper_bound = min(probs)
        return SlipReview(
            legs=legs,
            leg_count=count,
            slip_type="accumulator",
            combined_decimal_quote=combined_quote,
            missing_quote_fixtures=tuple(missing),
            joint_probability=None,
            joint_probability_status="not_estimable",
            joint_probability_bounds=(lower_bound, upper_bound),
        )


def load_synthetic_quotes(path: Path | str) -> Dict[str, Dict[str, SyntheticQuote]]:
    """Load and validate synthetic 1X2 decimal quotes from a JSON file."""

    file_path = Path(path)
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ParlayError(f"cannot load synthetic quotes from {file_path}: {error}") from error

    if not isinstance(payload, Mapping):
        raise ParlayError("synthetic quotes file must contain a JSON object")

    source = payload.get("source")
    quote_version = payload.get("quote_version", DEFAULT_QUOTE_VERSION)
    observed_at = payload.get("observed_at")
    market = payload.get("market", DEFAULT_MARKET)
    market_rule = payload.get("market_rule")
    synthetic = payload.get("synthetic")
    if synthetic is not True:
        raise ParlayError("synthetic quotes file must declare synthetic: true")

    fixtures = payload.get("fixtures")
    if not isinstance(fixtures, list) or not fixtures:
        raise ParlayError("synthetic quotes file must contain a non-empty fixtures list")

    result: Dict[str, Dict[str, SyntheticQuote]] = {}
    for entry in fixtures:
        if not isinstance(entry, Mapping):
            raise ParlayError("each fixture entry in quotes file must be an object")
        fixture_id = entry.get("fixture_id")
        if not isinstance(fixture_id, str) or not fixture_id.strip():
            raise ParlayError("fixture_id must be a non-empty string")
        if fixture_id in result:
            raise ParlayError(f"duplicate fixture_id in quotes file: {fixture_id}")

        raw_quotes = entry.get("quotes")
        if not isinstance(raw_quotes, Mapping):
            raise ParlayError(f"quotes for {fixture_id} must be an object")

        entry_source = entry.get("source", source)
        entry_version = entry.get("quote_version", quote_version)
        entry_observed = entry.get("observed_at", observed_at)
        entry_market = entry.get("market", market)
        entry_rule = entry.get("market_rule", market_rule)

        fixture_quotes: Dict[str, SyntheticQuote] = {}
        for outcome, raw_value in raw_quotes.items():
            if outcome not in OUTCOMES:
                raise ParlayError(
                    f"unknown outcome {outcome!r} for fixture {fixture_id}; expected H, D, or A"
                )
            fixture_quotes[outcome] = SyntheticQuote(
                fixture_id=fixture_id,
                outcome=outcome,
                decimal_quote=_parse_decimal_quote(raw_value, f"{fixture_id}.{outcome}"),
                source=entry_source,
                observed_at=entry_observed,
                market_rule=entry_rule,
                synthetic=True,
                market=entry_market,
                quote_version=entry_version,
            )
        result[fixture_id] = fixture_quotes

    return result


def build_fixture_options(
    forecast: Forecast,
    quotes_by_fixture: Mapping[str, Mapping[str, SyntheticQuote]],
    schedule_revisions: Optional[Mapping[str, int]] = None,
) -> List[FixtureOption]:
    """Combine forecast outputs with optional synthetic quotes into fixture options."""

    options: List[FixtureOption] = []
    for item in forecast.items:
        quotes = dict(quotes_by_fixture.get(item.fixture_id, {}))
        revision = (
            schedule_revisions.get(item.fixture_id)
            if schedule_revisions is not None
            else None
        )
        options.append(
            FixtureOption(
                fixture_id=item.fixture_id,
                kickoff=item.kickoff,
                home=item.home,
                away=item.away,
                prediction_id=item.prediction_id,
                probs=item.probs,
                quotes=quotes,
                mode=forecast.mode,
                as_of=forecast.as_of,
                snapshot_hash=forecast.snapshot_hash,
                schedule_revision=revision,
            )
        )
    return options
