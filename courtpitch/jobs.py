"""M5 deterministic job pipeline: ingest, snapshot, predict, settle, report.

The pipeline is a thin, auditable orchestrator. It does not model anything
itself. Every stage reuses the module that owns the rule:

- ``ingest`` reads the configured sources with bounded exponential backoff and
  records one row per attempt in the source ledger.
- ``snapshot`` freezes the forecast through :class:`courtpitch.store.ForecastStore`
  so the probabilities, cutoff and schedule links are immutable.
- ``predict`` freezes the reviewed 1X2 slip (slip reports only) through
  :class:`courtpitch.slip_store.SlipStore`.
- ``settle`` applies only result revisions observed at or before the evaluation
  instant and appends settlement versions instead of overwriting them.
- ``report`` calls the existing single-file HTML builders.

Guarantees:

- A disabled job raises :class:`JobDisabledError` before any source is loaded
  and before the output directory is created.
- A muted job runs every ledger stage but never publishes the report.
- If a required source fails after its retries, the run is quarantined: no
  forecast run, prediction or frozen slip is written, the report is never
  built, and the quarantined snapshot row cannot be promoted to complete.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from courtpitch.forecast import (
    ForecastError,
    forecast_upcoming,
    load_forecast_request,
    parse_as_of,
)
from courtpitch.parlay import (
    OUTCOMES,
    ParlayError,
    ParlaySlip,
    build_fixture_options,
    load_synthetic_quotes,
)
from courtpitch.settlement import MatchResultRevision, SettlementError
from courtpitch.slip_store import SlipStore, SlipStoreError
from courtpitch.store import ForecastStore, StoreError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "data" / "synthetic_upcoming.json"
DEFAULT_SCHEDULE = ROOT / "data" / "synthetic_schedule.json"
DEFAULT_QUOTES = ROOT / "data" / "synthetic_quotes.json"
DEFAULT_AS_OF = "2025-09-01T12:00:00+07:00"

PIPELINE_STAGES: Tuple[str, ...] = ("ingest", "snapshot", "predict", "settle", "report")
JOB_STATES: Tuple[str, ...] = ("enabled", "muted", "disabled")
REPORT_KINDS: Tuple[str, ...] = ("match", "slip")
SNAPSHOT_STATUSES: Tuple[str, ...] = ("complete", "quarantined")
RUN_STATUSES: Tuple[str, ...] = ("completed", "completed_muted", "quarantined")


class JobError(RuntimeError):
    """Base error for the job pipeline."""


class JobDisabledError(JobError):
    """Raised when a disabled job is asked to run."""


class JobSourceError(JobError):
    """Raised by a source loader.

    ``retryable = True`` means a transient failure worth another attempt with
    backoff. ``retryable = False`` means the payload is malformed and retrying
    would only repeat the same failure.
    """

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff.

    Attempt ``n`` (1-based) waits ``min(base * multiplier ** (n - 1), max)``
    before attempt ``n + 1``. The delay after the final failed attempt is
    never slept.
    """

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 8.0
    multiplier: float = 2.0

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if self.base_delay_seconds < 0:
            raise ValueError("base_delay_seconds must be >= 0")
        if self.max_delay_seconds < 0:
            raise ValueError("max_delay_seconds must be >= 0")
        if self.base_delay_seconds > self.max_delay_seconds:
            raise ValueError("base_delay_seconds must not exceed max_delay_seconds")
        if self.multiplier < 1:
            raise ValueError("multiplier must be >= 1")

    def delay_for_retry(self, attempt: int) -> float:
        """Delay to sleep after failed ``attempt`` (1-based, clamped to cap)."""

        if type(attempt) is not int or attempt < 1:
            return float(self.base_delay_seconds)
        delay = float(self.base_delay_seconds) * (float(self.multiplier) ** (attempt - 1))
        return min(delay, float(self.max_delay_seconds))

    def to_payload(self) -> Dict[str, Any]:
        return {
            "max_attempts": self.max_attempts,
            "base_delay_seconds": self.base_delay_seconds,
            "max_delay_seconds": self.max_delay_seconds,
            "multiplier": self.multiplier,
        }

    @classmethod
    def from_payload(cls, payload: Optional[Mapping[str, Any]]) -> "RetryPolicy":
        if not payload:
            return cls()
        return cls(
            max_attempts=int(payload.get("max_attempts", 3)),
            base_delay_seconds=float(payload.get("base_delay_seconds", 0.5)),
            max_delay_seconds=float(payload.get("max_delay_seconds", 8.0)),
            multiplier=float(payload.get("multiplier", 2.0)),
        )


@dataclass(frozen=True)
class JobConfig:
    """Everything a job needs to replay deterministically."""

    job_id: str
    report_kind: str = "match"
    as_of: str = ""
    fixture_id: Optional[str] = None
    input_path: Optional[str] = None
    schedule_path: Optional[str] = None
    quotes_path: Optional[str] = None
    results_path: Optional[str] = None
    picks: Tuple[Tuple[str, str], ...] = ()
    retry_policy: RetryPolicy = RetryPolicy()

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise JobError("job_id must be a non-empty string")
        if self.report_kind not in REPORT_KINDS:
            raise JobError(f"report_kind must be one of {REPORT_KINDS}, got {self.report_kind!r}")
        if not self.as_of:
            raise JobError("as_of must be provided explicitly")
        try:
            parse_as_of(self.as_of)
        except ForecastError as error:
            raise JobError(str(error)) from error

        object.__setattr__(self, "input_path", str(self.input_path or DEFAULT_INPUT))
        object.__setattr__(self, "schedule_path", str(self.schedule_path or DEFAULT_SCHEDULE))
        if self.report_kind == "slip":
            object.__setattr__(self, "quotes_path", str(self.quotes_path or DEFAULT_QUOTES))
        elif self.quotes_path:
            object.__setattr__(self, "quotes_path", str(self.quotes_path))
        else:
            object.__setattr__(self, "quotes_path", None)
        if self.results_path:
            object.__setattr__(self, "results_path", str(self.results_path))

        normalized: List[Tuple[str, str]] = []
        for pick in self.picks or ():
            if not isinstance(pick, (tuple, list)) or len(pick) != 2:
                raise JobError(f"pick must be a (fixture_id, outcome) pair, got {pick!r}")
            fixture, outcome = str(pick[0]).strip(), str(pick[1]).strip().upper()
            if not fixture or outcome not in OUTCOMES:
                raise JobError(f"pick must be (fixture_id, H|D|A), got {pick!r}")
            normalized.append((fixture, outcome))
        object.__setattr__(self, "picks", tuple(normalized))

        if not isinstance(self.retry_policy, RetryPolicy):
            object.__setattr__(self, "retry_policy", RetryPolicy())

    def to_payload(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "report_kind": self.report_kind,
            "as_of": self.as_of,
            "fixture_id": self.fixture_id,
            "input_path": self.input_path,
            "schedule_path": self.schedule_path,
            "quotes_path": self.quotes_path,
            "results_path": self.results_path,
            "picks": [list(pick) for pick in self.picks],
            "retry_policy": self.retry_policy.to_payload(),
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "JobConfig":
        return cls(
            job_id=payload["job_id"],
            report_kind=payload.get("report_kind", "match"),
            as_of=payload.get("as_of", ""),
            fixture_id=payload.get("fixture_id"),
            input_path=payload.get("input_path"),
            schedule_path=payload.get("schedule_path"),
            quotes_path=payload.get("quotes_path"),
            results_path=payload.get("results_path"),
            picks=tuple(tuple(item) for item in payload.get("picks") or ()),
            retry_policy=RetryPolicy.from_payload(payload.get("retry_policy")),
        )


@dataclass(frozen=True)
class SourceSpec:
    """One input the pipeline has to read before it may freeze anything."""

    id: str
    kind: str
    loader: Callable[[], Any]
    required: bool = True


JOB_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    report_kind TEXT NOT NULL,
    config TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_state_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    run_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stages TEXT NOT NULL,
    output_html TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS job_snapshots (
    run_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    snapshot_hash TEXT,
    status TEXT NOT NULL,
    is_complete INTEGER NOT NULL,
    failed_sources TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    backoff_seconds REAL NOT NULL,
    message TEXT,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prediction_settlements (
    settlement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    settlement_version INTEGER NOT NULL,
    supersedes_version INTEGER,
    status TEXT NOT NULL,
    actual_outcome TEXT,
    observed_at TEXT NOT NULL,
    evaluated_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (fixture_id, settlement_version)
);

CREATE INDEX IF NOT EXISTS job_state_events_job_idx
    ON job_state_events(job_id, event_id);

CREATE INDEX IF NOT EXISTS job_snapshots_job_idx
    ON job_snapshots(job_id);

CREATE INDEX IF NOT EXISTS source_attempts_run_idx
    ON source_attempts(run_id, source_id, attempt_id);

CREATE TRIGGER IF NOT EXISTS job_snapshots_no_delete
BEFORE DELETE ON job_snapshots
BEGIN
    SELECT RAISE(ABORT, 'job snapshots are immutable');
END;

CREATE TRIGGER IF NOT EXISTS job_snapshots_no_promotion
BEFORE UPDATE ON job_snapshots
WHEN OLD.is_complete = 0
 AND (NEW.is_complete <> 0 OR NEW.status <> OLD.status)
BEGIN
    SELECT RAISE(ABORT, 'a quarantined snapshot cannot be marked complete');
END;

CREATE TRIGGER IF NOT EXISTS prediction_settlements_no_update
BEFORE UPDATE ON prediction_settlements
BEGIN
    SELECT RAISE(ABORT, 'prediction settlements are append only');
END;

CREATE TRIGGER IF NOT EXISTS prediction_settlements_no_delete
BEFORE DELETE ON prediction_settlements
BEGIN
    SELECT RAISE(ABORT, 'prediction settlements are append only');
END;
"""


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise JobError("clock must return a timezone-aware datetime")
    return value.astimezone(timezone.utc).isoformat()


class JobStore:
    """SQLite registry for job state, runs, snapshots and the ledgers."""

    def __init__(self, path: Any) -> None:
        self.path = Path(path)
        self._connection: Optional[sqlite3.Connection] = None

    def __enter__(self) -> "JobStore":
        if self.path.parent != Path(""):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(JOB_SCHEMA)
        self._connection = connection
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        return False

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise JobError("JobStore must be used inside a with block")
        return self._connection

    # Registry -----------------------------------------------------------

    def register_job(
        self,
        config: JobConfig,
        *,
        state: str = "enabled",
        now: Optional[datetime] = None,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(config, JobConfig):
            raise JobError("register_job requires a JobConfig")
        if state not in JOB_STATES:
            raise JobError(f"state must be one of {JOB_STATES}, got {state!r}")
        stamp = _iso(now or datetime.now(timezone.utc))
        payload = json.dumps(config.to_payload(), sort_keys=True)

        connection = self.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT state FROM jobs WHERE job_id = ?", (config.job_id,)
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO jobs (job_id, report_kind, config, state, reason, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (config.job_id, config.report_kind, payload, state, reason, stamp, stamp),
                )
                connection.execute(
                    "INSERT INTO job_state_events (job_id, state, reason, recorded_at) "
                    "VALUES (?, ?, ?, ?)",
                    (config.job_id, state, reason, stamp),
                )
            else:
                connection.execute(
                    "UPDATE jobs SET report_kind = ?, config = ?, updated_at = ? "
                    "WHERE job_id = ?",
                    (config.report_kind, payload, stamp, config.job_id),
                )
                if existing["state"] != state:
                    connection.execute(
                        "UPDATE jobs SET state = ?, reason = ? WHERE job_id = ?",
                        (state, reason, config.job_id),
                    )
                    connection.execute(
                        "INSERT INTO job_state_events (job_id, state, reason, recorded_at) "
                        "VALUES (?, ?, ?, ?)",
                        (config.job_id, state, reason, stamp),
                    )
            connection.execute("COMMIT")
        except Exception:
            _rollback(connection)
            raise
        info = self.get_job(config.job_id)
        if info is None:
            raise JobError(f"{config.job_id}: job row is missing right after it was registered")
        return info

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self.connection.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "job_id": row["job_id"],
            "report_kind": row["report_kind"],
            "config": json.loads(row["config"]),
            "state": row["state"],
            "reason": row["reason"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def set_job_state(
        self,
        job_id: str,
        state: str,
        *,
        now: Optional[datetime] = None,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        if state not in JOB_STATES:
            raise JobError(f"state must be one of {JOB_STATES}, got {state!r}")
        stamp = _iso(now or datetime.now(timezone.utc))
        connection = self.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT state, reason FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if existing is None:
                raise JobError(f"job {job_id} is not registered")
            changed = existing["state"] != state or existing["reason"] != reason
            connection.execute(
                "UPDATE jobs SET state = ?, reason = ?, updated_at = ? WHERE job_id = ?",
                (state, reason, stamp, job_id),
            )
            if existing["state"] != state:
                connection.execute(
                    "INSERT INTO job_state_events (job_id, state, reason, recorded_at) "
                    "VALUES (?, ?, ?, ?)",
                    (job_id, state, reason, stamp),
                )
            connection.execute("COMMIT")
        except Exception:
            _rollback(connection)
            raise
        info = self.get_job(job_id)
        if info is None:
            raise JobError(f"{job_id}: job row is missing right after its state was updated")
        info["changed"] = changed
        return info

    def list_state_events(self, job_id: str) -> List[Dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM job_state_events WHERE job_id = ? ORDER BY event_id",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    # Runs and snapshots -------------------------------------------------

    def list_snapshots(self, job_id: str) -> List[Dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM job_snapshots WHERE job_id = ? ORDER BY created_at, run_id",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_source_attempts(
        self, run_id: str, *, source_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        if source_id is None:
            rows = self.connection.execute(
                "SELECT * FROM source_attempts WHERE run_id = ? ORDER BY attempt_id",
                (run_id,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM source_attempts WHERE run_id = ? AND source_id = ? "
                "ORDER BY attempt_id",
                (run_id, source_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_prediction_settlements(
        self, *, fixture_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        if fixture_id is None:
            rows = self.connection.execute(
                "SELECT * FROM prediction_settlements "
                "ORDER BY fixture_id, settlement_version"
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM prediction_settlements WHERE fixture_id = ? "
                "ORDER BY settlement_version",
                (fixture_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    # Writers used by the runner ----------------------------------------

    def record_attempt(
        self,
        run_id: str,
        source_id: str,
        attempt: int,
        status: str,
        backoff_seconds: float,
        message: Optional[str],
        now: datetime,
    ) -> None:
        self.connection.execute(
            "INSERT INTO source_attempts (run_id, source_id, attempt, status, "
            "backoff_seconds, message, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, source_id, attempt, status, float(backoff_seconds), message, _iso(now)),
        )

    def record_prediction_settlement(
        self,
        run_id: str,
        revision: MatchResultRevision,
        *,
        evaluated_at: str,
        supersedes_version: Optional[int],
    ) -> bool:
        payload = json.dumps(revision.to_payload(), sort_keys=True)
        connection = self.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT payload FROM prediction_settlements "
                "WHERE fixture_id = ? AND settlement_version = ?",
                (revision.fixture_id, revision.result_version),
            ).fetchone()
            if existing is not None:
                if existing["payload"] != payload:
                    raise JobError(
                        f"{revision.fixture_id} version {revision.result_version}: "
                        "conflicting settlement payload cannot overwrite history"
                    )
                connection.execute("COMMIT")
                return False
            connection.execute(
                "INSERT INTO prediction_settlements (run_id, fixture_id, "
                "settlement_version, supersedes_version, status, actual_outcome, "
                "observed_at, evaluated_at, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    revision.fixture_id,
                    revision.result_version,
                    supersedes_version,
                    revision.status,
                    revision.actual_outcome,
                    revision.observed_at,
                    evaluated_at,
                    payload,
                ),
            )
            connection.execute("COMMIT")
        except Exception:
            _rollback(connection)
            raise
        return True

    def record_run(
        self,
        run_id: str,
        job_id: str,
        status: str,
        stages: Sequence[Mapping[str, Any]],
        *,
        started_at: datetime,
        finished_at: datetime,
        output_html: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO job_runs (run_id, job_id, status, started_at, "
            "finished_at, stages, output_html, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                job_id,
                status,
                _iso(started_at),
                _iso(finished_at),
                json.dumps(list(stages), sort_keys=True),
                output_html,
                error,
            ),
        )

    def record_snapshot(
        self,
        run_id: str,
        job_id: str,
        snapshot_hash: Optional[str],
        status: str,
        is_complete: bool,
        failed_sources: Sequence[str],
        now: datetime,
    ) -> None:
        if status not in SNAPSHOT_STATUSES:
            raise JobError(f"unknown snapshot status {status!r}")
        connection = self.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT snapshot_hash, status, is_complete, failed_sources "
                "FROM job_snapshots WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            failed_json = json.dumps(list(failed_sources), sort_keys=True)
            if existing is not None:
                same = (
                    existing["snapshot_hash"] == snapshot_hash
                    and existing["status"] == status
                    and int(existing["is_complete"]) == (1 if is_complete else 0)
                    and existing["failed_sources"] == failed_json
                )
                if not same:
                    raise JobError(
                        f"run {run_id}: snapshot record already exists with different "
                        "facts and snapshots are append only"
                    )
                connection.execute("COMMIT")
                return
            connection.execute(
                "INSERT INTO job_snapshots (run_id, job_id, snapshot_hash, status, "
                "is_complete, failed_sources, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    job_id,
                    snapshot_hash,
                    status,
                    1 if is_complete else 0,
                    failed_json,
                    _iso(now),
                ),
            )
            connection.execute("COMMIT")
        except Exception:
            _rollback(connection)
            raise


def _rollback(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:
        pass


@dataclass(frozen=True)
class JobOutcome:
    """Result of one run, shaped for the CLI and for tests."""

    job_id: str
    run_id: str
    status: str
    snapshot_complete: bool
    report_published: bool
    output_html: Optional[str]
    stages: Tuple[Dict[str, Any], ...]
    settlement_summary: Dict[str, Any]
    snapshot_hash: Optional[str] = None
    failed_sources: Tuple[str, ...] = ()

    def to_payload(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "run_id": self.run_id,
            "status": self.status,
            "snapshot_complete": self.snapshot_complete,
            "report_published": self.report_published,
            "output_html": self.output_html,
            "snapshot_hash": self.snapshot_hash,
            "failed_sources": list(self.failed_sources),
            "stages": [dict(stage) for stage in self.stages],
            "settlement_summary": dict(self.settlement_summary),
        }


class _IngestFailure(JobError):
    def __init__(self, message: str, failed_sources: Sequence[str]) -> None:
        super().__init__(message)
        self.message = message
        self.failed_sources = tuple(failed_sources)


def _path_loader(path: Any, kind: str) -> Callable[[], Any]:
    def load() -> Any:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as error:
            raise JobSourceError(f"{kind} source unreadable: {error}", retryable=True) from error
        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            raise JobSourceError(
                f"{kind} source is not valid JSON: {error}", retryable=False
            ) from error

    return load


def default_sources(config: JobConfig) -> List[SourceSpec]:
    specs = [
        SourceSpec("request", "request", _path_loader(config.input_path, "request"), True),
        SourceSpec("schedule", "schedule", _path_loader(config.schedule_path, "schedule"), True),
    ]
    if config.report_kind == "slip" and config.quotes_path:
        specs.append(SourceSpec("quotes", "quotes", _path_loader(config.quotes_path, "quotes"), True))
    if config.results_path:
        specs.append(SourceSpec("results", "results", _path_loader(config.results_path, "results"), False))
    return specs


class JobRunner:
    """Runs one registered job through the five deterministic stages."""

    def __init__(
        self,
        db_path: Any,
        *,
        clock: Optional[Callable[[], datetime]] = None,
        sleeper: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleeper = sleeper or time.sleep

    def _now(self) -> datetime:
        instant = self._clock()
        if instant.tzinfo is None:
            raise JobError("clock must return a timezone-aware datetime")
        return instant.astimezone(timezone.utc)

    # Public API ---------------------------------------------------------

    def run(
        self,
        job_id: str,
        *,
        output_dir: Optional[Any] = None,
        evaluated_at: Optional[Any] = None,
        sources_override: Optional[Sequence[SourceSpec]] = None,
    ) -> JobOutcome:
        with JobStore(self.db_path) as store:
            job = store.get_job(job_id)
            if job is None:
                raise JobError(f"job {job_id} is not registered")
            if job["state"] == "disabled":
                raise JobDisabledError(
                    f"job {job_id} is disabled ({job['reason'] or 'no reason recorded'}); "
                    "refusing to load sources or publish"
                )

            muted = job["state"] == "muted"
            config = JobConfig.from_payload(job["config"])
            started = self._now()
            run_id = _compute_run_id(config, started)
            out_path = Path(output_dir) if output_dir is not None else None

            specs = (
                list(sources_override)
                if sources_override is not None
                else default_sources(config)
            )

            stages: List[Dict[str, Any]] = []
            try:
                payloads = self._ingest(store, run_id, specs, config.retry_policy)
            except _IngestFailure as failure:
                stages.append(
                    {
                        "stage": "ingest",
                        "status": "failed",
                        "error": failure.message,
                        "failed_sources": list(failure.failed_sources),
                    }
                )
                for name in PIPELINE_STAGES[1:]:
                    stages.append({"stage": name, "status": "skipped"})
                store.record_run(
                    run_id,
                    job_id,
                    "quarantined",
                    stages,
                    started_at=started,
                    finished_at=self._now(),
                    error=failure.message,
                )
                store.record_snapshot(
                    run_id,
                    job_id,
                    None,
                    "quarantined",
                    False,
                    failure.failed_sources,
                    self._now(),
                )
                return JobOutcome(
                    job_id=job_id,
                    run_id=run_id,
                    status="quarantined",
                    snapshot_complete=False,
                    report_published=False,
                    output_html=None,
                    stages=tuple(stages),
                    settlement_summary={"slip_status": None, "settled_quote": None},
                    failed_sources=failure.failed_sources,
                )

            stages.append(
                {
                    "stage": "ingest",
                    "status": "ok",
                    "sources": [spec.id for spec in specs],
                }
            )

            evaluation = self._evaluated_at(evaluated_at)

            with tempfile.TemporaryDirectory(prefix="courtpitch-jobs-") as tmp:
                tmpdir = Path(tmp)
                forecast = self._snapshot_stage(config, payloads, tmpdir, started)
                stages.append(
                    {
                        "stage": "snapshot",
                        "status": "ok",
                        "snapshot_hash": forecast.snapshot_hash,
                    }
                )

                slip_id, settlement_summary = self._predict_and_settle(
                    config, payloads, forecast, tmpdir, started, evaluation, stages
                )

                published_html: Optional[str] = None
                report_error: Optional[str] = None
                if muted:
                    stages.append(
                        {
                            "stage": "report",
                            "status": "suppressed",
                            "reason": "job is muted; ledger stages run but the report is not published",
                        }
                    )
                elif out_path is None:
                    stages.append(
                        {"stage": "report", "status": "skipped", "reason": "no output directory"}
                    )
                else:
                    try:
                        published_html = self._report_stage(
                            config, payloads, out_path, slip_id, tmpdir
                        )
                        stages.append(
                            {"stage": "report", "status": "ok", "output_html": published_html}
                        )
                    except JobError as error:
                        report_error = str(error)
                        stages.append(
                            {"stage": "report", "status": "failed", "error": report_error}
                        )

            status = "completed_muted" if muted else "completed"
            published = published_html is not None
            store.record_run(
                run_id,
                job_id,
                status,
                stages,
                started_at=started,
                finished_at=self._now(),
                output_html=published_html,
                error=report_error,
            )
            store.record_snapshot(
                run_id,
                job_id,
                forecast.snapshot_hash,
                "complete",
                True,
                [],
                self._now(),
            )

            return JobOutcome(
                job_id=job_id,
                run_id=run_id,
                status=status,
                snapshot_complete=True,
                report_published=published,
                output_html=published_html,
                stages=tuple(stages),
                settlement_summary=settlement_summary,
                snapshot_hash=forecast.snapshot_hash,
            )

    # Stages -------------------------------------------------------------

    def _ingest(
        self,
        store: JobStore,
        run_id: str,
        specs: Sequence[SourceSpec],
        policy: RetryPolicy,
    ) -> Dict[str, Any]:
        payloads: Dict[str, Any] = {}
        failed_required: List[str] = []

        for spec in specs:
            succeeded = False
            last_message = ""
            for attempt in range(1, policy.max_attempts + 1):
                try:
                    value = spec.loader()
                except JobSourceError as error:
                    last_message = str(error)
                    retryable = bool(error.retryable)
                    can_retry = retryable and attempt < policy.max_attempts
                    backoff = policy.delay_for_retry(attempt) if can_retry else 0.0
                    store.record_attempt(
                        run_id, spec.id, attempt, "failed", backoff, last_message, self._now()
                    )
                    if not can_retry:
                        break
                    self._sleeper(backoff)
                    continue
                except Exception as error:  # unexpected loader bug is not retryable
                    last_message = f"{type(error).__name__}: {error}"
                    store.record_attempt(
                        run_id, spec.id, attempt, "failed", 0.0, last_message, self._now()
                    )
                    break
                else:
                    store.record_attempt(
                        run_id, spec.id, attempt, "succeeded", 0.0, None, self._now()
                    )
                    payloads[spec.kind] = value
                    succeeded = True
                    break

            if not succeeded:
                if spec.required:
                    failed_required.append(spec.id)
                # an optional source degrades the run instead of quarantining it

        if failed_required:
            raise _IngestFailure(
                "required sources failed after retries: " + ", ".join(failed_required),
                failed_required,
            )
        return payloads

    def _snapshot_stage(
        self, config: JobConfig, payloads: Mapping[str, Any], tmpdir: Path, started: datetime
    ):
        request_payload = payloads.get("request")
        if request_payload is None:
            raise JobError("the request source produced no payload")
        request_path = _materialize(tmpdir, "request.json", request_payload)
        try:
            request = load_forecast_request(request_path, as_of=config.as_of)
            forecast = forecast_upcoming(
                request.history,
                request.upcoming,
                config.as_of,
                alpha=request.alpha,
                window=request.window,
                mode=request.mode,
            )
        except ForecastError as error:
            raise JobError(f"snapshot rejected: {error}") from error

        schedule_records = payloads.get("schedule")
        with ForecastStore(self.db_path) as fstore:
            try:
                fstore.freeze(
                    forecast,
                    frozen_at=started,
                    schedule_records=schedule_records,
                )
            except (StoreError, ValueError) as error:
                raise JobError(f"snapshot freeze failed: {error}") from error
        return forecast

    def _predict_and_settle(
        self,
        config: JobConfig,
        payloads: Mapping[str, Any],
        forecast,
        tmpdir: Path,
        started: datetime,
        evaluation: datetime,
        stages: List[Dict[str, Any]],
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        items = {item.fixture_id: item for item in forecast.items}
        slip_id: Optional[str] = None

        if config.report_kind == "slip":
            quotes_payload = payloads.get("quotes")
            if quotes_payload is None:
                raise JobError("the quotes source produced no payload")
            quotes_path = _materialize(tmpdir, "quotes.json", quotes_payload)
            try:
                quotes = load_synthetic_quotes(quotes_path)
                schedule_revisions = _linked_revisions(self.db_path, forecast)
                options = build_fixture_options(
                    forecast, quotes, schedule_revisions=schedule_revisions
                )
                options_by_id = {option.fixture_id: option for option in options}
                slip = ParlaySlip()
                for fixture_id, outcome in config.picks:
                    if fixture_id not in options_by_id:
                        raise JobError(
                            f"pick fixture {fixture_id!r} is not in the frozen forecast"
                        )
                    slip.select(options_by_id[fixture_id], outcome)
                if not config.picks:
                    raise JobError("a slip job needs at least one pick")
                slip.mark_reviewed()

                with SlipStore(self.db_path) as sstore:
                    frozen = sstore.freeze_slip(
                        slip,
                        cutoff=config.as_of,
                        frozen_at=started,
                    )
                    slip_id = frozen.slip.slip_id
            except (ParlayError, SlipStoreError, JobError) as error:
                raise JobError(f"predict stage failed: {error}") from error

        stages.append(
            {
                "stage": "predict",
                "status": "ok",
                "fixture_count": len(items),
                "slip_id": slip_id,
            }
        )

        settlement_summary = self._settle_stage(
            config, payloads, slip_id, evaluation, stages
        )
        return slip_id, settlement_summary

    def _settle_stage(
        self,
        config: JobConfig,
        payloads: Mapping[str, Any],
        slip_id: Optional[str],
        evaluation: datetime,
        stages: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        evaluated_iso = _iso(evaluation)
        raw_results = payloads.get("results")
        applicable: List[MatchResultRevision] = []
        if raw_results is not None:
            if not isinstance(raw_results, list):
                raise JobError("the results source must contain a JSON list")
            try:
                revisions = [MatchResultRevision(**_revision_fields(row)) for row in raw_results]
            except (SettlementError, TypeError) as error:
                raise JobError(f"settle stage rejected a result revision: {error}") from error
            applicable = [rev for rev in revisions if parse_as_of(rev.observed_at) <= evaluation]
            applicable.sort(key=lambda item: (item.fixture_id, item.result_version))

        recorded = 0
        appended = 0
        with SlipStore(self.db_path) as sstore:
            for revision in applicable:
                outcome = sstore.record_result(revision)
                recorded += 1 if outcome.inserted else 0

        seen: Dict[str, int] = {}
        with JobStore(self.db_path) as store:
            for revision in applicable:
                supersedes = revision.result_version - 1 if revision.result_version > 1 else None
                if store.record_prediction_settlement(
                    "settlement",
                    revision,
                    evaluated_at=evaluated_iso,
                    supersedes_version=supersedes,
                ):
                    appended += 1
                seen[revision.fixture_id] = revision.result_version

        summary: Dict[str, Any] = {
            "evaluated_at": evaluated_iso,
            "applicable_results": len(applicable),
            "recorded_results": recorded,
            "settlement_versions": dict(sorted(seen.items())),
            "slip_status": None,
            "settled_quote": None,
        }

        if slip_id is not None:
            with SlipStore(self.db_path) as sstore:
                try:
                    settled = sstore.settle_slip(slip_id, evaluated_at=evaluated_iso)
                except SlipStoreError as error:
                    raise JobError(f"settle stage failed: {error}") from error
            summary.update(
                {
                    "slip_id": slip_id,
                    "slip_status": settled.settlement.status,
                    "settled_quote": settled.settlement.settled_quote_display,
                    "settlement_version": settled.settlement_version,
                    "supersedes_version": settled.supersedes_version,
                    "settlement_appended": settled.inserted,
                }
            )

        stages.append(
            {
                "stage": "settle",
                "status": "ok",
                "evaluated_at": evaluated_iso,
                "settlement_versions": appended,
            }
        )
        return summary

    def _report_stage(
        self,
        config: JobConfig,
        payloads: Mapping[str, Any],
        out_path: Path,
        slip_id: Optional[str],
        tmpdir: Path,
    ) -> str:
        if config.report_kind == "slip":
            if slip_id is None:
                raise JobError("the slip report needs a frozen slip")
            command = [
                sys.executable,
                str(ROOT / "build_slip_demo.py"),
                "--output-dir",
                str(out_path),
                "--db",
                str(self.db_path),
                "--slip-id",
                slip_id,
                "--input",
                str(config.input_path),
                "--schedule",
                str(config.schedule_path),
                "--quotes",
                str(config.quotes_path),
                "--as-of",
                config.as_of,
            ]
        else:
            if not config.fixture_id:
                raise JobError("a match report needs fixture_id")
            command = [
                sys.executable,
                str(ROOT / "build_demo.py"),
                "--output-dir",
                str(out_path),
                "--fixture",
                config.fixture_id,
                "--input",
                str(config.input_path),
                "--schedule",
                str(config.schedule_path),
                "--as-of",
                config.as_of,
            ]

        result = subprocess.run(
            command, cwd=str(ROOT), capture_output=True, text=True
        )
        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip()
            raise JobError(f"report builder failed with exit {result.returncode}: {message}")
        target = out_path / "index.html"
        if not target.is_file():
            raise JobError(f"report builder did not write {target}")
        return str(target)

    def _evaluated_at(self, value: Optional[Any]) -> datetime:
        if value is None:
            return self._now()
        try:
            instant = parse_as_of(value)
        except ForecastError as error:
            raise JobError(f"evaluated_at is invalid: {error}") from error
        return instant


def _revision_fields(row: Any) -> Dict[str, Any]:
    if not isinstance(row, Mapping):
        raise JobError("each result revision must be a JSON object")
    return {
        "fixture_id": row.get("fixture_id"),
        "result_version": row.get("result_version"),
        "observed_at": row.get("observed_at"),
        "status": row.get("status"),
        "actual_outcome": row.get("actual_outcome"),
        "home_goals": row.get("home_goals"),
        "away_goals": row.get("away_goals"),
        "void_reason": row.get("void_reason"),
        "supersedes_version": row.get("supersedes_version"),
        "note": row.get("note"),
    }


def _linked_revisions(db_path: Path, forecast) -> Dict[str, int]:
    """Read back the schedule links that the freeze recorded, without refreezing."""

    revisions: Dict[str, int] = {}
    with ForecastStore(db_path) as fstore:
        rows = fstore.connection.execute(
            "SELECT fixture_id, fixture_revision FROM predictions "
            "WHERE snapshot_hash = ? ORDER BY fixture_id",
            (forecast.snapshot_hash,),
        ).fetchall()
        for row in rows:
            if row["fixture_revision"] is not None:
                revisions[row["fixture_id"]] = int(row["fixture_revision"])
    return revisions


def _materialize(tmpdir: Path, name: str, payload: Any) -> Path:
    path = tmpdir / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _compute_run_id(config: JobConfig, started: datetime) -> str:
    digest = hashlib.sha256(
        "|".join(
            (config.job_id, config.report_kind, config.as_of, _iso(started))
        ).encode("utf-8")
    ).hexdigest()[:12]
    return f"{config.job_id}-{digest}"
