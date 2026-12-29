"""Tests for the NBA availability journal: replay at a cutoff, withholding,
corrections, and the hand-off into the rotation gate."""

from __future__ import annotations

import csv
import random
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from courtpitch.nba.journal import (
    JOURNAL_COLUMNS,
    WITHHELD_SEEN_LATE,
    WITHHELD_SUPERSEDES_UNSEEN,
    AvailabilityEvent,
    JournalError,
    availability_at,
    load_journal,
    run_negative_controls,
    with_availability,
)
from courtpitch.nba.rotation import MINUTES_PER_TEAM, RotationPlayer, allocate_regulation

_TZ = timezone(timedelta(hours=-5))


def _tz(minutes: int) -> datetime:
    return datetime(2026, 1, 10, 18, 0, tzinfo=_TZ) + timedelta(minutes=minutes)


def _event(
    event_id: str,
    *,
    player: str = "s1",
    team: str = "HOM",
    status: str = "confirmed_out",
    minutes: int = -120,
    first_seen_minutes: int | None = None,
    supersedes: str | None = None,
) -> AvailabilityEvent:
    return AvailabilityEvent(
        event_id=event_id,
        team=team,
        player_id=player,
        status=status,
        published_at=_tz(minutes),
        first_seen_at=None if first_seen_minutes is None else _tz(first_seen_minutes),
        supersedes=supersedes,
        source="synthetic",
    )


def _roster() -> list[RotationPlayer]:
    return [
        RotationPlayer("s1", "HOM", "starter"),
        RotationPlayer("s2", "HOM", "starter"),
        RotationPlayer("s3", "HOM", "starter"),
        RotationPlayer("s4", "HOM", "starter"),
        RotationPlayer("s5", "HOM", "starter"),
        RotationPlayer("r1", "HOM", "rotation"),
        RotationPlayer("r2", "HOM", "rotation"),
        RotationPlayer("r3", "HOM", "rotation"),
        RotationPlayer("b1", "HOM", "bench"),
        RotationPlayer("b2", "HOM", "bench"),
        RotationPlayer("b3", "HOM", "bench"),
    ]


class LoadJournalTest(unittest.TestCase):
    def _write(self, rows: list[dict[str, str]]) -> Path:
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, newline="", encoding="utf-8"
        )
        writer = csv.DictWriter(handle, fieldnames=list(JOURNAL_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        handle.close()
        self.addCleanup(Path(handle.name).unlink)
        return Path(handle.name)

    def _row(self, **overrides: str) -> dict[str, str]:
        row = {
            "event_id": "e1",
            "team": "HOM",
            "player_id": "s1",
            "status": "confirmed_out",
            "published_at": "2026-01-10T16:00:00-05:00",
            "first_seen_at": "",
            "supersedes": "",
            "source": "synthetic",
        }
        row.update(overrides)
        return row

    def test_reads_one_row_and_leaves_supersedes_empty(self):
        events = load_journal(self._write([self._row()]))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_id, "e1")
        self.assertIsNone(events[0].supersedes)
        self.assertEqual(events[0].status, "confirmed_out")

    def test_rejects_missing_column(self):
        path = self._write([self._row()])
        text = path.read_text(encoding="utf-8").replace(",source", "")
        path.write_text(text, encoding="utf-8")
        with self.assertRaises(JournalError):
            load_journal(path)

    def test_reads_first_seen_at_when_present(self):
        row = self._row(first_seen_at="2026-01-10T18:30:00-05:00")
        events = load_journal(self._write([row]))
        self.assertEqual(events[0].first_seen_at, _tz(30))
        self.assertEqual(events[0].visible_at, _tz(30))

    def test_blank_first_seen_at_means_seen_on_publication(self):
        events = load_journal(self._write([self._row()]))
        self.assertIsNone(events[0].first_seen_at)
        self.assertEqual(events[0].visible_at, events[0].published_at)

    def test_rejects_missing_first_seen_column(self):
        path = self._write([self._row()])
        text = path.read_text(encoding="utf-8").replace(",first_seen_at", "")
        path.write_text(text, encoding="utf-8")
        with self.assertRaises(JournalError):
            load_journal(path)

    def test_rejects_naive_first_seen_at(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(first_seen_at="2026-01-10T17:30:00")]))

    def test_rejects_a_report_seen_before_it_was_published(self):
        row = self._row(first_seen_at="2026-01-10T15:00:00-05:00")
        with self.assertRaises(JournalError):
            load_journal(self._write([row]))

    def test_rejects_naive_published_at(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(published_at="2026-01-10T16:00:00")]))

    def test_rejects_duplicate_event_id(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(), self._row()]))

    def test_rejects_unknown_status(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(status="doubtful")]))

    def test_rejects_blank_source(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(source="   ")]))

    def test_rejects_blank_team(self):
        with self.assertRaises(JournalError):
            load_journal(self._write([self._row(team="")]))


class ReplayTest(unittest.TestCase):
    def test_reports_after_the_cutoff_are_withheld(self):
        snapshot = availability_at(
            [_event("e1"), _event("e2", status="available", minutes=5)],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.withheld, ("e2",))
        self.assertEqual([e.event_id for e in snapshot.applied], ["e1"])

    def test_a_report_published_early_but_seen_after_the_cutoff_is_withheld(self):
        snapshot = availability_at(
            [_event("e1", minutes=-30, first_seen_minutes=90)],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "unknown")
        self.assertEqual(snapshot.withheld, ("e1",))
        self.assertEqual(
            snapshot.withheld_reasons["e1"], WITHHELD_SEEN_LATE
        )

    def test_a_report_seen_before_the_cutoff_is_applied(self):
        snapshot = availability_at(
            [_event("e1", minutes=-30, first_seen_minutes=-5)],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.withheld, ())

    def test_a_correction_of_a_report_nobody_had_seen_is_withheld(self):
        snapshot = availability_at(
            [
                _event("e1", minutes=-200),
                _event("e2", minutes=-30, first_seen_minutes=90),
                _event("e3", status="available", minutes=-10, supersedes="e2"),
            ],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.withheld, ("e2", "e3"))
        self.assertEqual(
            snapshot.withheld_reasons["e3"], WITHHELD_SUPERSEDES_UNSEEN
        )

    def test_a_later_report_never_rewrites_an_older_snapshot(self):
        base = [_event("e1")]
        before = availability_at(base, cutoff=_tz(0))
        after = availability_at(base + [_event("e2", status="available", minutes=5)], cutoff=_tz(0))
        self.assertEqual(before.statuses, after.statuses)
        self.assertEqual(before.applied, after.applied)

    def test_newest_visible_report_wins(self):
        snapshot = availability_at(
            [_event("e1"), _event("e2", status="uncertain", minutes=-60)],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "uncertain")
        self.assertEqual(snapshot.superseded, ("e1",))

    def test_explicit_correction_supersedes_the_report_it_names(self):
        snapshot = availability_at(
            [
                _event("e1"),
                _event("e2", status="uncertain", minutes=-60),
                _event("e3", status="available", minutes=-30, supersedes="e2"),
            ],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "available")
        self.assertEqual(snapshot.superseded, ("e1", "e2"))

    def test_correction_cannot_supersede_a_report_published_later(self):
        with self.assertRaises(JournalError):
            availability_at(
                [
                    _event("e1"),
                    _event("e2", status="available", minutes=5),
                    _event("e3", status="available", minutes=-60, supersedes="e2"),
                ],
                cutoff=_tz(60),
            )

    def test_correction_cannot_name_an_unknown_event(self):
        with self.assertRaises(JournalError):
            availability_at(
                [_event("e1"), _event("e2", status="available", supersedes="e9")],
                cutoff=_tz(0),
            )

    def test_two_visible_reports_at_one_instant_must_agree(self):
        with self.assertRaises(JournalError):
            availability_at(
                [_event("e1"), _event("e2", status="available", minutes=-120)],
                cutoff=_tz(0),
            )

    def test_agreeing_reports_at_one_instant_stay_deterministic(self):
        snapshot = availability_at(
            [_event("e2", minutes=-120), _event("e1", minutes=-120)],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.applied_events[("HOM", "s1")].event_id, "e2")
        self.assertEqual(snapshot.superseded, ("e1",))

    def test_input_order_does_not_matter(self):
        events = [_event("e1"), _event("e2", status="uncertain", minutes=-60)]
        first = availability_at(events, cutoff=_tz(0))
        shuffled = list(events)
        random.Random(7).shuffle(shuffled)
        second = availability_at(shuffled, cutoff=_tz(0))
        self.assertEqual(first.statuses, second.statuses)
        self.assertEqual(first.applied, second.applied)

    def test_same_player_id_on_two_teams_stays_separate(self):
        snapshot = availability_at(
            [
                _event("e1", team="HOM"),
                _event("e2", team="AWY", status="available", minutes=-60),
            ],
            cutoff=_tz(0),
        )
        self.assertEqual(snapshot.status("HOM", "s1"), "confirmed_out")
        self.assertEqual(snapshot.status("AWY", "s1"), "available")

    def test_unreported_player_is_unknown_not_out(self):
        snapshot = availability_at([_event("e1")], cutoff=_tz(0))
        self.assertEqual(snapshot.status("HOM", "b9"), "unknown")

    def test_naive_cutoff_is_rejected(self):
        with self.assertRaises(JournalError):
            availability_at([_event("e1")], cutoff=datetime(2026, 1, 10, 18, 0))

    def test_duplicate_event_id_is_rejected(self):
        with self.assertRaises(JournalError):
            availability_at([_event("e1"), _event("e1")], cutoff=_tz(0))

    def test_unknown_status_label_is_rejected(self):
        with self.assertRaises(JournalError):
            availability_at([_event("e1", status="game_time_decision")], cutoff=_tz(0))


class HandOffTest(unittest.TestCase):
    def test_snapshot_carries_status_and_publication_time(self):
        snapshot = availability_at([_event("e1")], cutoff=_tz(0))
        rows = with_availability(_roster(), snapshot)
        out = {player.player_id: player for player in rows}
        self.assertEqual(out["s1"].status, "confirmed_out")
        self.assertEqual(out["s1"].published_at, _tz(-120))
        self.assertEqual(out["s2"].status, "unknown")
        self.assertIsNone(out["s2"].published_at)

    def test_rotation_accepts_the_journal_output_at_the_same_cutoff(self):
        snapshot = availability_at([_event("e1")], cutoff=_tz(0))
        result = allocate_regulation(with_availability(_roster(), snapshot), cutoff=_tz(0))
        self.assertEqual(result.total, MINUTES_PER_TEAM)
        self.assertEqual(result.minutes["s1"], 0)
        self.assertIn("s1", result.unavailable)
        self.assertEqual(result.replacements["s1"], "r1")

    def test_unknown_minutes_are_shared_but_out_minutes_are_not(self):
        snapshot = availability_at([_event("e1")], cutoff=_tz(0))
        result = allocate_regulation(with_availability(_roster(), snapshot), cutoff=_tz(0))
        self.assertGreater(result.minutes["s2"], 0)
        self.assertEqual(result.minutes["s1"], 0)

    def test_missing_label_must_be_a_known_status(self):
        snapshot = availability_at([_event("e1")], cutoff=_tz(0))
        with self.assertRaises(JournalError):
            with_availability(_roster(), snapshot, missing="probably_fine")


class NegativeControlsTest(unittest.TestCase):
    def test_every_gate_rejects_or_withholds_its_input(self):
        checks = run_negative_controls()
        self.assertEqual(len(checks), 12)
        for check in checks:
            with self.subTest(control=check["control"]):
                self.assertTrue(check["rejected"], check["control"])
                self.assertTrue(check["reason"])


if __name__ == "__main__":
    unittest.main()
