"""Revision history for one synthetic fixture schedule feed."""

import json

from courtpitch.forecast import parse_as_of


FIELDS = ("fixture_id", "revision", "first_seen_at", "status", "kickoff")


def _instant(value):
    # Fixed precision makes SQLite text comparisons chronological.
    return parse_as_of(value).isoformat(timespec="microseconds")


def _row(record):
    if set(record) != set(FIELDS):
        raise ValueError(f"expected schedule fields: {', '.join(FIELDS)}")
    fixture, revision, seen, status, kickoff = (record[key] for key in FIELDS)
    if not isinstance(fixture, str) or not fixture.strip():
        raise ValueError("fixture_id must be a nonempty string")
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be a positive integer")
    if status not in ("scheduled", "postponed"):
        raise ValueError("unknown schedule status")
    if kickoff is None and status == "scheduled":
        raise ValueError("a scheduled fixture needs a kickoff")
    return fixture, revision, _instant(seen), status, None if kickoff is None else _instant(kickoff)


def import_schedule(db, records):
    """Import a synthetic batch atomically. Return the number of new revisions."""
    db.execute("SAVEPOINT schedule_import")
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS synthetic_schedule (
            fixture_id TEXT NOT NULL, revision INTEGER NOT NULL,
            first_seen_at TEXT NOT NULL, status TEXT NOT NULL, kickoff TEXT,
            PRIMARY KEY (fixture_id, revision))""")
        inserted = 0
        for record in records:
            row = _row(record)
            cursor = db.execute("""INSERT INTO synthetic_schedule VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(fixture_id, revision) DO NOTHING""", row)
            if cursor.rowcount:
                inserted += 1
            else:
                stored = db.execute("""SELECT first_seen_at, status, kickoff FROM synthetic_schedule
                    WHERE fixture_id = ? AND revision = ?""", row[:2]).fetchone()
                if tuple(stored) != row[2:]:
                    raise ValueError(f"conflicting schedule for {row[0]} revision {row[1]}")
    except BaseException:
        db.execute("ROLLBACK TO schedule_import")
        raise
    finally:
        db.execute("RELEASE schedule_import")
    return inserted


def schedule_at(db, fixture_id, cutoff):
    """Return the highest revision seen by the cutoff, or None if not yet seen."""
    row = db.execute("""SELECT fixture_id, revision, first_seen_at, status, kickoff
        FROM synthetic_schedule WHERE fixture_id = ? AND first_seen_at <= ?
        ORDER BY revision DESC LIMIT 1""", (fixture_id, _instant(cutoff))).fetchone()
    return dict(zip(FIELDS, row)) if row is not None else None


def load_schedule(path):
    """Read and validate a schedule feed file without opening a database.

    Validation happens here so a malformed feed fails before any forecast is
    frozen. The returned records are unchanged and can go straight into
    :func:`import_schedule`.
    """

    with open(path, encoding="utf-8") as handle:
        try:
            data = json.load(handle)
        except json.JSONDecodeError as error:
            raise ValueError(f"{path}: not valid JSON: {error}") from error

    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list of schedule revisions")
    for index, record in enumerate(data):
        if not isinstance(record, dict):
            raise ValueError(f"{path}: item {index} is not an object")
        try:
            _row(record)
        except ValueError as error:
            raise ValueError(f"{path}: item {index}: {error}") from error
    return data
