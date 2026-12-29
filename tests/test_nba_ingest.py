"""Tests for the raw-dump ingest: stable identity, no-rewrite history, quarantine."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from courtpitch.nba.ingest import (
    RAW_COLUMNS,
    IngestError,
    ingest_sources,
    read_raw,
    reingest_is_noop,
    run_negative_controls,
)
from courtpitch.nba.journal import (
    AvailabilityEvent,
    JournalError,
    availability_at,
    load_journal,
)

UTC = timezone.utc
CLOCK = datetime(2026, 1, 10, 18, 0, tzinfo=UTC)


def _row(**overrides: str) -> dict[str, str]:
    row = {
        "source": "syn",
        "source_record_id": "r-1",
        "revision": "1",
        "team": "HOM",
        "player_id": "s1",
        "status": "confirmed_out",
        "published_at": "2026-01-10T16:00:00+00:00",
    }
    row.update(overrides)
    return row


class IngestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.dir = Path(self._dir.name)

    def dump(self, rows: list[dict[str, str]], name: str = "dump.csv") -> Path:
        path = self.dir / name
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(RAW_COLUMNS))
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return path

    def ingest(self, rows: list[dict[str, str]], *, clock: datetime = CLOCK, existing=()):
        return ingest_sources([self.dump(rows)], clock=clock, existing=list(existing))


class AcceptedRowTest(IngestCase):
    def test_clean_row_enters_with_the_ingest_clock(self) -> None:
        result = self.ingest([_row()])
        self.assertEqual(result.new_rows, 1)
        self.assertEqual(result.quarantined, ())
        self.assertEqual(result.duplicates, ())
        event = result.accepted[0]
        self.assertEqual(event.event_id, "syn:r-1:r1")
        self.assertEqual(event.first_seen_at, CLOCK)
        self.assertEqual(event.published_at, datetime(2026, 1, 10, 16, 0, tzinfo=UTC))
        self.assertIsNone(event.supersedes)
        self.assertEqual(event.source, "syn")

    def test_event_id_uses_identity_not_a_name(self) -> None:
        one = self.ingest([_row(player_id="s1")]).accepted[0]
        two = self.ingest([_row(player_id="s2")]).accepted[0]
        self.assertEqual(one.event_id, two.event_id)
        self.assertNotEqual(one.player_id, two.player_id)

    def test_revision_changes_the_event_id(self) -> None:
        first = self.ingest([_row()]).accepted[0]
        second = self.ingest([_row(revision="2", status="available")]).accepted[0]
        self.assertNotEqual(first.event_id, second.event_id)
        self.assertTrue(second.event_id.endswith(":r2"))

    def test_checksum_ignores_the_written_offset(self) -> None:
        east = self.ingest([_row(published_at="2026-01-10T16:00:00+00:00")]).accepted[0]
        west = self.ingest([_row(published_at="2026-01-10T11:00:00-05:00")]).accepted[0]
        self.assertEqual(east.event_id, west.event_id)
        self.assertEqual(east.first_seen_at, west.first_seen_at)

    def test_empty_dump_accepts_nothing(self) -> None:
        result = self.ingest([])
        self.assertEqual(result.journal, [])
        self.assertEqual(result.quarantined, ())


class QuarantineTest(IngestCase):
    def _only_reason(self, **overrides: str) -> str:
        result = self.ingest([_row(**overrides)])
        self.assertEqual(result.new_rows, 0)
        self.assertEqual(len(result.quarantined), 1)
        return result.quarantined[0].reason

    def test_blank_field_is_quarantined(self) -> None:
        self.assertIn("blank player_id", self._only_reason(player_id="   "))

    def test_colon_in_identity_is_quarantined(self) -> None:
        self.assertIn("colon", self._only_reason(source="syn:two"))

    def test_unknown_status_is_quarantined(self) -> None:
        self.assertIn("unknown player status", self._only_reason(status="doubtful"))

    def test_naive_timestamp_is_quarantined(self) -> None:
        self.assertIn("no UTC offset", self._only_reason(published_at="2026-01-10T16:00:00"))

    def test_unparseable_timestamp_is_quarantined(self) -> None:
        self.assertIn("not ISO 8601", self._only_reason(published_at="yesterday"))

    def test_report_published_after_the_clock_is_quarantined(self) -> None:
        reason = self._only_reason(published_at="2026-01-10T19:30:00+00:00")
        self.assertIn("after the ingest clock", reason)

    def test_quarantined_rows_never_reach_the_journal(self) -> None:
        result = self.ingest([_row(), _row(status="doubtful", source_record_id="r-2")])
        self.assertEqual(result.new_rows, 1)
        self.assertEqual([event.event_id for event in result.journal], ["syn:r-1:r1"])

    def test_quarantine_records_where_the_row_came_from(self) -> None:
        result = self.ingest([_row(status="doubtful")])
        entry = result.quarantined[0]
        self.assertEqual(entry.path, "dump.csv")
        self.assertEqual(entry.line, 2)
        self.assertIn("dump.csv:2", entry.describe())


class DuplicateTest(IngestCase):
    def test_identical_row_twice_in_one_dump_is_counted_once(self) -> None:
        result = self.ingest([_row(), _row()])
        self.assertEqual(result.new_rows, 1)
        self.assertEqual(result.duplicates, ("syn:r-1:r1",))
        self.assertEqual(result.quarantined, ())

    def test_two_payloads_under_one_revision_quarantine_the_second(self) -> None:
        result = self.ingest(
            [_row(), _row(status="available", published_at="2026-01-10T16:30:00+00:00")]
        )
        self.assertEqual(result.new_rows, 1)
        self.assertEqual(len(result.quarantined), 1)
        self.assertIn("twice in this batch", result.quarantined[0].reason)

    def test_reingest_adds_nothing_and_keeps_the_first_sighting(self) -> None:
        first = self.ingest([_row()], clock=CLOCK - timedelta(hours=2))
        dump = self.dump([_row()])
        again = ingest_sources([dump], clock=CLOCK, existing=first.journal)
        self.assertEqual(again.new_rows, 0)
        self.assertEqual(again.duplicates, ("syn:r-1:r1",))
        self.assertEqual(again.journal[0].first_seen_at, CLOCK - timedelta(hours=2))

    def test_same_instant_written_two_ways_is_a_duplicate(self) -> None:
        first = self.ingest([_row(published_at="2026-01-10T16:00:00+00:00")])
        again = ingest_sources(
            [self.dump([_row(published_at="2026-01-10T11:00:00-05:00")], name="again.csv")],
            clock=CLOCK,
            existing=first.journal,
        )
        self.assertEqual(again.new_rows, 0)
        self.assertEqual(len(again.duplicates), 1)

    def test_reused_revision_with_new_content_is_quarantined_not_merged(self) -> None:
        first = self.ingest([_row()])
        again = ingest_sources(
            [self.dump([_row(status="available")], name="again.csv")],
            clock=CLOCK,
            existing=first.journal,
        )
        self.assertEqual(again.new_rows, 0)
        self.assertEqual(len(again.quarantined), 1)
        self.assertIn("different content", again.quarantined[0].reason)
        self.assertEqual(again.journal[0].status, "confirmed_out")

    def test_new_revision_is_an_append_not_an_edit(self) -> None:
        first = self.ingest([_row()])
        second = ingest_sources(
            [
                self.dump(
                    [_row(revision="2", status="available", published_at="2026-01-10T17:00:00+00:00")],
                    name="correction.csv",
                )
            ],
            clock=CLOCK,
            existing=first.journal,
        )
        self.assertEqual(second.new_rows, 1)
        self.assertEqual(len(second.journal), 2)
        self.assertEqual(second.journal[0].status, "confirmed_out")
        self.assertEqual(second.journal[1].status, "available")


class JournalFileTest(IngestCase):
    def test_written_journal_loads_again(self) -> None:
        result = self.ingest([_row()])
        path = result.write_journal(self.dir / "journal.csv")
        loaded = load_journal(path)
        self.assertEqual(loaded, list(result.accepted))

    def test_written_journal_replays_through_the_cutoff_gate(self) -> None:
        result = self.ingest(
            [
                _row(),
                _row(source_record_id="r-2", player_id="s2", status="available", published_at="2026-01-10T17:00:00+00:00"),
            ]
        )
        snapshot = availability_at(result.journal, cutoff=CLOCK)
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.status("HOM", "s2"), "available")

    def test_written_journal_keeps_old_rows_byte_for_byte(self) -> None:
        first = self.ingest([_row()])
        second = ingest_sources(
            [self.dump([_row(source_record_id="r-2", player_id="s2")], name="more.csv")],
            clock=CLOCK,
            existing=first.journal,
        )
        path = second.write_journal(self.dir / "journal.csv")
        with open(path, newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["published_at"], "2026-01-10T16:00:00+00:00")
        self.assertEqual(rows[0]["first_seen_at"], CLOCK.isoformat())

    def test_existing_events_are_not_mutated(self) -> None:
        first = self.ingest([_row()])
        before = list(first.journal)
        ingest_sources(
            [self.dump([_row(source_record_id="r-9")], name="more.csv")],
            clock=CLOCK,
            existing=first.journal,
        )
        self.assertEqual(list(first.journal), before)

    def test_multiple_dumps_are_ingested_together(self) -> None:
        one = self.dump([_row()], name="one.csv")
        two = self.dump(
            [_row(source_record_id="r-2", player_id="s2", published_at="2026-01-10T17:00:00+00:00")],
            name="two.csv",
        )
        forward = ingest_sources([one, two], clock=CLOCK)
        backward = ingest_sources([two, one], clock=CLOCK)
        self.assertEqual(
            {event.event_id for event in forward.accepted},
            {event.event_id for event in backward.accepted},
        )
        self.assertEqual(forward.quarantined, ())
        self.assertEqual(len(forward.journal), 2)


class ContractTest(IngestCase):
    def test_naive_clock_is_refused(self) -> None:
        with self.assertRaises(IngestError):
            ingest_sources([self.dump([_row()])], clock=datetime(2026, 1, 10, 18, 0))

    def test_missing_column_is_refused_for_the_whole_file(self) -> None:
        path = self.dir / "short.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["source", "team"])
            writer.writeheader()
            writer.writerow({"source": "syn", "team": "HOM"})
        with self.assertRaises(IngestError) as caught:
            ingest_sources([path], clock=CLOCK)
        self.assertIn("missing column", str(caught.exception))

    def test_read_raw_is_strict(self) -> None:
        path = self.dump([_row(), _row(status="doubtful", source_record_id="r-2")])
        with self.assertRaises(IngestError):
            read_raw(path)

    def test_read_raw_parses_a_clean_dump(self) -> None:
        reports = read_raw(self.dump([_row()]))
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0].version_key, ("syn", "r-1", "1"))
        self.assertEqual(len(reports[0].checksum), 64)

    def test_reingest_is_noop_detects_a_new_row(self) -> None:
        result = self.ingest([_row()])
        same = self.dump([_row()], name="same.csv")
        more = self.dump([_row(source_record_id="r-2")], name="more.csv")
        self.assertTrue(reingest_is_noop(result, [same]))
        self.assertFalse(reingest_is_noop(result, [more]))

    def test_negative_controls_all_reject(self) -> None:
        checks = run_negative_controls()
        self.assertGreaterEqual(len(checks), 6)
        failed = [check for check in checks if not check["rejected"]]
        self.assertEqual(failed, [], msg=f"controls that accepted malformed input: {failed}")


if __name__ == "__main__":
    unittest.main()
