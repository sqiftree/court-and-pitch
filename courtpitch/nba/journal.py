"""NBA availability journal: timestamped status reports replayed at a cutoff.

Pre-match availability is a log, not a mutable field. Every row is one report
with the instant it was published and the instant the forecast first saw it, so
a prediction made at a cutoff can only use reports that were public *and*
visible before the cutoff. Reports that fail either gate stay in the log and
are listed as withheld instead of being applied silently.

Rules encoded here follow docs/PRD.md (M3):

- unknown status is not confirmed out
- a status without a verified publication time cannot enter a prediction
- a report that was published before the cutoff but recorded after it cannot
  enter the prediction either: publication time is not the same as the moment
  the pipeline could have read it
- a corrected report supersedes the report it replaces, and cannot reach back
  in time to edit one that was not yet visible
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence, Union

from courtpitch.nba.rotation import ROTATION_STATUSES, RotationPlayer

JOURNAL_COLUMNS = (
    "event_id",
    "team",
    "player_id",
    "status",
    "published_at",
    "first_seen_at",
    "supersedes",
    "source",
)

STATUS_UNKNOWN = "unknown"

WITHHELD_PUBLISHED_LATE = "published after the cutoff"
WITHHELD_SEEN_LATE = "first seen after the cutoff"
WITHHELD_SUPERSEDES_UNSEEN = "supersedes a report not yet visible"


class JournalError(ValueError):
    """Raised when the journal cannot be trusted as-is."""


def _instant(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise JournalError(f"{label} must carry a UTC offset, got {value.isoformat()}")
    return value


@dataclass(frozen=True)
class AvailabilityEvent:
    event_id: str
    team: str
    player_id: str
    status: str
    published_at: datetime
    first_seen_at: datetime | None = None
    supersedes: str | None = None
    source: str = ""

    @property
    def visible_at(self) -> datetime:
        """The instant the report could first have reached a forecast.

        Publication says when the report was made public; ``first_seen_at``
        says when this pipeline actually recorded it. Replay runs on the later
        of the two, because a report nobody had read yet could not have been
        used. A report with no ``first_seen_at`` is assumed to have been seen
        the moment it was published.
        """
        return self.published_at if self.first_seen_at is None else self.first_seen_at


@dataclass(frozen=True)
class AvailabilitySnapshot:
    """What the journal said at one cutoff, plus what it was not allowed to see."""

    cutoff: datetime
    statuses: dict[tuple[str, str], str]
    applied: tuple[AvailabilityEvent, ...]
    applied_events: dict[tuple[str, str], AvailabilityEvent]
    superseded: tuple[str, ...]
    withheld: tuple[str, ...]
    withheld_reasons: dict[str, str]

    def status(self, team: str, player_id: str) -> str:
        """Status at the cutoff; a player with no visible report is ``unknown``."""
        return self.statuses.get((team, player_id), STATUS_UNKNOWN)


def _validated(event: AvailabilityEvent) -> AvailabilityEvent:
    if not isinstance(event, AvailabilityEvent):
        raise JournalError(f"not an AvailabilityEvent: {event!r}")
    for label, value in (
        ("event_id", event.event_id),
        ("team", event.team),
        ("player_id", event.player_id),
        ("source", event.source),
    ):
        if not isinstance(value, str) or not value.strip():
            raise JournalError(f"{label} must be a non-blank string, got {value!r}")
    if event.status not in ROTATION_STATUSES:
        raise JournalError(f"unknown player status: {event.status!r}")
    _instant(event.published_at, f"{event.event_id}: published_at")
    if event.first_seen_at is not None:
        _instant(event.first_seen_at, f"{event.event_id}: first_seen_at")
        if event.first_seen_at < event.published_at:
            raise JournalError(
                f"{event.event_id}: first_seen_at {event.first_seen_at.isoformat()} "
                f"is before published_at {event.published_at.isoformat()}"
            )
    if event.supersedes is not None:
        if not isinstance(event.supersedes, str) or not event.supersedes.strip():
            raise JournalError(
                f"{event.event_id}: supersedes must be a non-blank event id or empty"
            )
        if event.supersedes == event.event_id:
            raise JournalError(f"{event.event_id}: an event cannot supersede itself")
    return event


def load_journal(path: Union[str, Path]) -> list[AvailabilityEvent]:
    """Read a journal CSV, rejecting anything that cannot be replayed."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in JOURNAL_COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise JournalError(f"missing column(s): {', '.join(missing)}")

        events: list[AvailabilityEvent] = []
        seen: set[str] = set()
        for line, row in enumerate(reader, start=2):
            text = (row["published_at"] or "").strip()
            try:
                published_at = datetime.fromisoformat(text)
            except ValueError:
                raise JournalError(f"line {line}: published_at is not ISO 8601: {text!r}")
            seen_text = (row["first_seen_at"] or "").strip()
            try:
                first_seen_at = datetime.fromisoformat(seen_text) if seen_text else None
            except ValueError:
                raise JournalError(
                    f"line {line}: first_seen_at is not ISO 8601: {seen_text!r}"
                )
            event = AvailabilityEvent(
                event_id=(row["event_id"] or "").strip(),
                team=(row["team"] or "").strip(),
                player_id=(row["player_id"] or "").strip(),
                status=(row["status"] or "").strip(),
                published_at=published_at,
                first_seen_at=first_seen_at,
                supersedes=(row["supersedes"] or "").strip() or None,
                source=(row["source"] or "").strip(),
            )
            _validated(event)
            if event.event_id in seen:
                raise JournalError(f"line {line}: duplicate event_id {event.event_id!r}")
            seen.add(event.event_id)
            events.append(event)
    return events


def _ordered(events: Iterable[AvailabilityEvent]) -> list[AvailabilityEvent]:
    return sorted(events, key=lambda event: (event.published_at, event.event_id))


def availability_at(
    events: Sequence[AvailabilityEvent],
    *,
    cutoff: datetime,
) -> AvailabilitySnapshot:
    """Replay the journal as of ``cutoff``.

    A report enters the snapshot only if it was both published and first seen
    by the cutoff. Reports that fail either gate are kept out and named in
    ``withheld`` with a reason. Between the reports that do enter, the newest
    publication wins; two visible reports for one player at the same instant
    must agree unless one explicitly supersedes the other, because the log
    offers no honest way to break the tie.
    """
    _instant(cutoff, "cutoff")

    seen: set[str] = set()
    rows = []
    for event in events:
        _validated(event)
        if event.event_id in seen:
            raise JournalError(f"duplicate event_id {event.event_id!r}")
        seen.add(event.event_id)
        rows.append(event)

    ordered = _ordered(rows)
    applied_events: dict[tuple[str, str], AvailabilityEvent] = {}
    superseded: list[str] = []
    withheld: list[str] = []
    withheld_reasons: dict[str, str] = {}

    def withhold(event: AvailabilityEvent, reason: str) -> None:
        withheld.append(event.event_id)
        withheld_reasons[event.event_id] = reason

    for event in ordered:
        if event.published_at > cutoff:
            withhold(event, WITHHELD_PUBLISHED_LATE)
            continue
        if event.visible_at > cutoff:
            withhold(event, WITHHELD_SEEN_LATE)
            continue
        key = (event.team, event.player_id)
        current = applied_events.get(key)
        if event.supersedes is not None:
            if current is None or current.event_id != event.supersedes:
                if withheld_reasons.get(event.supersedes) == WITHHELD_SEEN_LATE:
                    # The report being corrected had not reached this pipeline
                    # by the cutoff, so applying the correction alone would
                    # invent a history that never existed.
                    withhold(event, WITHHELD_SUPERSEDES_UNSEEN)
                    continue
                latest = current.event_id if current is not None else "nothing"
                raise JournalError(
                    f"{event.event_id}: supersedes {event.supersedes!r}, "
                    f"but the visible report for {event.player_id} is {latest!r}"
                )
            superseded.append(current.event_id)
        elif (
            current is not None
            and current.published_at == event.published_at
            and current.status != event.status
        ):
            raise JournalError(
                f"{event.player_id}: conflicting visible reports at "
                f"{event.published_at.isoformat()} ({current.event_id} says "
                f"{current.status}, {event.event_id} says {event.status})"
            )
        elif current is not None:
            superseded.append(current.event_id)
        applied_events[key] = event

    return AvailabilitySnapshot(
        cutoff=cutoff,
        statuses={key: event.status for key, event in applied_events.items()},
        applied=tuple(sorted(applied_events.values(), key=lambda e: e.event_id)),
        applied_events=dict(applied_events),
        superseded=tuple(superseded),
        withheld=tuple(withheld),
        withheld_reasons=withheld_reasons,
    )


def with_availability(
    players: Iterable[RotationPlayer],
    snapshot: AvailabilitySnapshot,
    *,
    missing: str = STATUS_UNKNOWN,
) -> list[RotationPlayer]:
    """Carry the snapshot onto a roster.

    A player with no visible report keeps ``missing`` (unknown by default) and
    no publication time, so the rotation gate can tell "not reported" apart
    from "reported available".
    """
    if missing not in ROTATION_STATUSES:
        raise JournalError(f"unknown missing-status label: {missing!r}")
    rows = []
    for player in players:
        event = snapshot.applied_events.get((player.team, player.player_id))
        if event is None:
            rows.append(replace(player, status=missing, published_at=None))
        else:
            rows.append(replace(player, status=event.status, published_at=event.published_at))
    return rows


def run_negative_controls() -> list[dict[str, Any]]:
    """Every gate must reject (or withhold) its malformed input."""
    from datetime import timedelta, timezone

    cutoff = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)
    base = AvailabilityEvent("e1", "HOM", "s1", "confirmed_out", cutoff - timedelta(hours=2), source="synthetic")
    checks: list[dict[str, Any]] = []

    # A fixture that rejects everything proves nothing: make sure the clean
    # baseline replays first, so a broken control cannot pass for a gate.
    baseline = availability_at([base], cutoff=cutoff)
    if baseline.status("HOM", "s1") != "confirmed_out" or baseline.withheld:
        raise JournalError("negative-control baseline does not replay cleanly")

    def record(name: str, fn) -> None:
        """A control passes when it raises ``JournalError`` or returns a reason.

        Gates that withhold instead of raising have nothing to complain about,
        so they return the reason string they withheld for; returning ``None``
        means the malformed input slipped through.
        """
        try:
            reason = fn()
        except JournalError as exc:
            checks.append({"control": name, "rejected": True, "reason": str(exc)})
        else:
            checks.append({"control": name, "rejected": bool(reason), "reason": reason})

    def naive_timestamp() -> None:
        availability_at(
            [replace(base, published_at=datetime(2026, 1, 10, 12, 0))],
            cutoff=cutoff,
        )

    def unknown_status_label() -> None:
        availability_at([replace(base, status="doubtful")], cutoff=cutoff)

    def blank_source() -> None:
        availability_at([replace(base, source="   ")], cutoff=cutoff)

    def conflicting_same_instant() -> None:
        other = replace(base, event_id="e2", status="available")
        availability_at([base, other], cutoff=cutoff)

    def supersedes_report_published_later() -> None:
        later = replace(base, event_id="e2", status="available", published_at=cutoff + timedelta(minutes=5))
        correction = replace(
            base,
            event_id="e3",
            status="available",
            published_at=cutoff - timedelta(hours=1),
            supersedes="e2",
        )
        availability_at([base, later, correction], cutoff=cutoff + timedelta(hours=1))

    def supersedes_unknown_event() -> None:
        correction = replace(base, event_id="e3", published_at=cutoff - timedelta(hours=1), supersedes="e9")
        availability_at([base, correction], cutoff=cutoff)

    def duplicate_event_id() -> None:
        availability_at([base, base], cutoff=cutoff)

    def late_report_applied() -> str:
        later = replace(base, event_id="e2", status="available", published_at=cutoff + timedelta(minutes=5))
        snapshot = availability_at([base, later], cutoff=cutoff)
        if snapshot.status("HOM", "s1") != "confirmed_out":
            raise JournalError("a report published after the cutoff reached the snapshot")
        if "e2" not in snapshot.withheld:
            raise JournalError("a report published after the cutoff was dropped without a reason")
        return f"e2 withheld: {snapshot.withheld_reasons['e2']}"

    def first_seen_before_publication() -> None:
        availability_at(
            [replace(base, first_seen_at=base.published_at - timedelta(minutes=5))],
            cutoff=cutoff,
        )

    def naive_first_seen() -> None:
        availability_at(
            [replace(base, first_seen_at=datetime(2026, 1, 10, 12, 0))],
            cutoff=cutoff,
        )

    def report_first_seen_after_the_cutoff() -> str:
        late = replace(base, first_seen_at=cutoff + timedelta(minutes=30))
        snapshot = availability_at([late], cutoff=cutoff)
        if snapshot.status("HOM", "s1") != STATUS_UNKNOWN:
            raise JournalError("a report first seen after the cutoff reached the snapshot")
        if "e1" not in snapshot.withheld:
            raise JournalError("a report first seen after the cutoff was dropped without a reason")
        return f"e1 withheld: {snapshot.withheld_reasons['e1']}"

    def correction_without_the_report_it_replaces() -> str:
        original = replace(base, first_seen_at=cutoff + timedelta(hours=3))
        correction = replace(
            base,
            event_id="e2",
            status="available",
            published_at=cutoff - timedelta(minutes=30),
            supersedes="e1",
        )
        snapshot = availability_at([original, correction], cutoff=cutoff)
        if snapshot.status("HOM", "s1") != STATUS_UNKNOWN:
            raise JournalError("a correction was applied without the report it replaces")
        if "e2" not in snapshot.withheld:
            raise JournalError("a correction of an unseen report was dropped without a reason")
        return f"e2 withheld: {snapshot.withheld_reasons['e2']}"

    record("naive published_at", naive_timestamp)
    record("unknown status label", unknown_status_label)
    record("report with a blank source", blank_source)
    record("conflicting reports at one instant", conflicting_same_instant)
    record("superseding a report published later", supersedes_report_published_later)
    record("superseding an event id that does not exist", supersedes_unknown_event)
    record("duplicate event_id", duplicate_event_id)
    record("report published after the cutoff", late_report_applied)
    record("first seen before it was published", first_seen_before_publication)
    record("naive first_seen_at", naive_first_seen)
    record("report first seen after the cutoff", report_first_seen_after_the_cutoff)
    record("correction whose original was never seen", correction_without_the_report_it_replaces)
    return checks
