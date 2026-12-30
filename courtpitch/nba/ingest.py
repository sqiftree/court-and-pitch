"""Offline ingest of raw availability dumps into the journal.

A source is not the journal. A source is a pile of files that may repeat
itself, re-send a record with new content under an old revision, or carry a
report whose publication time nobody can trust. This module is the step
between the two: it reads raw dumps, gives every record a stable identity,
and either appends it to the journal with the instant it was first seen or
sets it aside with a reason. Nothing is corrected in place, because
docs/PRD.md requires that old rows are never rewritten to fix a source.

Rules encoded here follow the observation contract in docs/PRD.md:

- identity is (source, source_record_id, revision), not a display name
- a repeat of a version already recorded with the same content is a no-op,
  counted as a duplicate and not appended twice
- two different payloads under one version identity are a quarantine, not a
  silent last-writer-wins
- a report with no verifiable publication time, an unknown status label, a
  blank required field, or a publication time after the ingest clock is
  quarantined instead of guessed at
- ``first_seen_at`` is the ingest clock the caller supplies, never the file
  modification time; a file copied around keeps the moment the pipeline
  recorded it
"""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence, Union

from courtpitch.nba.journal import (
    JOURNAL_COLUMNS,
    AvailabilityEvent,
    JournalError,
    _ordered,
    _validated,
)
from courtpitch.nba.rotation import ROTATION_STATUSES

RAW_COLUMNS = (
    "source",
    "source_record_id",
    "revision",
    "team",
    "player_id",
    "status",
    "published_at",
)

REQUIRED_TEXT = (
    "source",
    "source_record_id",
    "revision",
    "team",
    "player_id",
    "status",
)


class IngestError(ValueError):
    """Raised when a dump cannot be read at all, or the clock is unusable."""


def _utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class RawReport:
    """One row from a raw dump, before it is trusted."""

    source: str
    source_record_id: str
    revision: str
    team: str
    player_id: str
    status: str
    published_at: datetime
    path: str = ""
    line: int = 0

    @property
    def version_key(self) -> tuple[str, str, str]:
        return (self.source, self.source_record_id, self.revision)

    @property
    def event_id(self) -> str:
        return f"{self.source}:{self.source_record_id}:r{self.revision}"

    def content(self) -> tuple[str, str, str, str]:
        """What must stay identical for two rows to be the same version."""
        return (self.team, self.player_id, self.status, _utc(self.published_at))

    @property
    def checksum(self) -> str:
        text = "|".join(self.content()).encode("utf-8")
        return hashlib.sha256(text).hexdigest()


@dataclass(frozen=True)
class Quarantined:
    """A row that was read but deliberately kept out of the journal."""

    identity: str
    reason: str
    path: str = ""
    line: int = 0

    def describe(self) -> str:
        where = f"{self.path}:{self.line}" if self.path else self.identity
        if where == self.identity:
            return f"{where}: {self.reason}"
        return f"{where}: {self.identity}: {self.reason}"



@dataclass(frozen=True)
class IngestResult:
    clock: datetime
    accepted: tuple[AvailabilityEvent, ...]
    duplicates: tuple[str, ...]
    quarantined: tuple[Quarantined, ...]
    existing: tuple[AvailabilityEvent, ...]

    @property
    def journal(self) -> list[AvailabilityEvent]:
        """Existing rows plus the accepted ones, in replay order."""
        return _ordered(list(self.existing) + list(self.accepted))

    @property
    def new_rows(self) -> int:
        return len(self.accepted)

    def write_journal(self, path: Union[str, Path]) -> Path:
        """Write the full journal, old rows unchanged and new rows appended."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(JOURNAL_COLUMNS))
            writer.writeheader()
            for event in self.journal:
                writer.writerow(_row(event))
        return target


def _row(event: AvailabilityEvent) -> dict[str, str]:
    return {
        "event_id": event.event_id,
        "team": event.team,
        "player_id": event.player_id,
        "status": event.status,
        "published_at": event.published_at.isoformat(),
        "first_seen_at": "" if event.first_seen_at is None else event.first_seen_at.isoformat(),
        "supersedes": event.supersedes or "",
        "source": event.source,
    }


def _read_rows(path: Union[str, Path]) -> tuple[str, list[tuple[int, dict[str, str]]]]:
    source = Path(path)
    with open(source, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in RAW_COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise IngestError(f"{source.name}: missing column(s): {', '.join(missing)}")
        return source.name, list(enumerate(reader, start=2))


def _report_from_row(row: dict[str, str], path: str, line: int) -> RawReport:
    fields = {}
    for name in REQUIRED_TEXT:
        value = (row.get(name) or "").strip()
        if not value:
            raise IngestError(f"blank {name}")
        if ":" in value:
            # A colon in an identity component would let two different
            # records share one event id.
            raise IngestError(f"{name} contains a colon: {value!r}")
        fields[name] = value
    published_text = (row.get("published_at") or "").strip()
    if not published_text:
        raise IngestError("blank published_at")
    try:
        published_at = datetime.fromisoformat(published_text)
    except ValueError:
        raise IngestError(f"published_at is not ISO 8601: {published_text!r}")
    if published_at.tzinfo is None or published_at.utcoffset() is None:
        raise IngestError(f"published_at has no UTC offset: {published_text!r}")
    if fields["status"] not in ROTATION_STATUSES:
        raise IngestError(f"unknown player status: {fields['status']!r}")
    return RawReport(published_at=published_at, path=path, line=line, **fields)


def read_raw(path: Union[str, Path]) -> list[RawReport]:
    """Strictly read one dump: the first untrustworthy row ends the read."""
    name, rows = _read_rows(path)
    return [_report_from_row(row, name, line) for line, row in rows]


def _existing_versions(events: Sequence[AvailabilityEvent]) -> dict[str, tuple[str, str, str, str]]:
    """Content of rows already in the journal, keyed by event id."""
    return {
        event.event_id: (event.team, event.player_id, event.status, _utc(event.published_at))
        for event in events
    }


def _quarantine(report: RawReport | None, identity: str, reason: str, *, path: str = "", line: int = 0) -> Quarantined:
    return Quarantined(
        identity=identity,
        reason=reason,
        path=report.path if report is not None else path,
        line=report.line if report is not None else line,
    )


def ingest_sources(
    paths: Iterable[Union[str, Path]],
    *,
    clock: datetime,
    existing: Sequence[AvailabilityEvent] = (),
) -> IngestResult:
    """Turn raw dumps into journal rows as of ``clock``.

    Rows that cannot be trusted are quarantined with a reason; the ones that
    can are appended with ``first_seen_at`` equal to the ingest clock. A row
    that repeats a version already recorded leaves the recorded sighting
    alone, so history is not rewritten.
    """
    if clock.tzinfo is None or clock.utcoffset() is None:
        raise IngestError(f"clock must carry a UTC offset, got {clock.isoformat()}")

    known = _existing_versions(existing)
    batch: dict[str, str] = {}
    accepted: list[AvailabilityEvent] = []
    duplicates: list[str] = []
    quarantined: list[Quarantined] = []

    for raw_path in paths:
        name, rows = _read_rows(raw_path)
        for line, row in rows:
            try:
                report = _report_from_row(row, name, line)
            except IngestError as exc:
                quarantined.append(_quarantine(None, f"{name}:{line}", str(exc), path=name, line=line))
                continue

            identity = report.event_id
            if report.published_at > clock:
                quarantined.append(
                    _quarantine(
                        report,
                        identity,
                        f"published_at {_utc(report.published_at)} is after the ingest clock {_utc(clock)}",
                    )
                )
                continue

            content = report.content()
            if identity in known:
                if known[identity] == content:
                    duplicates.append(identity)
                else:
                    quarantined.append(
                        _quarantine(
                            report,
                            identity,
                            "revision already recorded with different content: "
                            f"{known[identity][2]} at {known[identity][3]}",
                        )
                    )
                continue

            if identity in batch:
                if batch[identity] == report.checksum:
                    duplicates.append(identity)
                else:
                    quarantined.append(
                        _quarantine(
                            report,
                            identity,
                            "the same revision appears twice in this batch with different content",
                        )
                    )
                continue

            batch[identity] = report.checksum
            event = AvailabilityEvent(
                event_id=identity,
                team=report.team,
                player_id=report.player_id,
                status=report.status,
                published_at=report.published_at,
                first_seen_at=clock,
                supersedes=None,
                source=report.source,
            )
            try:
                accepted.append(_validated(event))
            except JournalError as exc:
                quarantined.append(_quarantine(report, identity, str(exc)))

    return IngestResult(
        clock=clock,
        accepted=tuple(accepted),
        duplicates=tuple(duplicates),
        quarantined=tuple(quarantined),
        existing=tuple(existing),
    )


def reingest_is_noop(result: IngestResult, paths: Iterable[Union[str, Path]]) -> bool:
    """Re-running the same dumps must add nothing and quarantine nothing."""
    again = ingest_sources(paths, clock=result.clock, existing=result.journal)
    return again.new_rows == 0 and not again.quarantined


def run_negative_controls() -> list[dict[str, Any]]:
    """Every quarantine path must fire, and a clean dump must still ingest."""
    import tempfile

    clock = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)
    clean = {
        "source": "syn",
        "source_record_id": "r-1",
        "revision": "1",
        "team": "HOM",
        "player_id": "s1",
        "status": "confirmed_out",
        "published_at": "2026-01-10T16:00:00+00:00",
    }

    def runner(rows: list[dict[str, str]]):
        def run() -> IngestResult:
            directory = tempfile.mkdtemp(prefix="nba-ingest-")
            dump = Path(directory) / "dump.csv"
            with open(dump, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(RAW_COLUMNS))
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
            return ingest_sources([dump], clock=clock)

        return run

    checks: list[dict[str, Any]] = []
    baseline = runner([clean])()
    if baseline.new_rows != 1 or baseline.quarantined:
        raise IngestError("negative-control baseline does not ingest cleanly")

    def record(name: str, run) -> None:
        try:
            result = run()
        except IngestError as exc:
            checks.append({"control": name, "rejected": True, "reason": str(exc)})
            return
        reason = result.quarantined[0].reason if result.quarantined else ""
        checks.append(
            {
                "control": name,
                "rejected": bool(reason),
                "reason": reason or "the malformed row reached the journal",
            }
        )

    record("unknown status label", runner([{**clean, "status": "doubtful"}]))
    record("blank player id", runner([{**clean, "player_id": "  "}]))
    record("naive published_at", runner([{**clean, "published_at": "2026-01-10T16:00:00"}]))
    record("report published after the ingest clock", runner([{**clean, "published_at": "2026-01-10T19:30:00+00:00"}]))
    record(
        "one revision with two different payloads",
        runner([clean, {**clean, "status": "available", "published_at": "2026-01-10T16:30:00+00:00"}]),
    )
    record("colon inside an identity field", runner([{**clean, "source": "syn:two"}]))
    return checks


__all__ = [
    "RAW_COLUMNS",
    "REQUIRED_TEXT",
    "IngestError",
    "IngestResult",
    "Quarantined",
    "RawReport",
    "ingest_sources",
    "read_raw",
    "reingest_is_noop",
    "run_negative_controls",
]
