"""Forecast laga mendatang secara offline dari riwayat yang sudah diamati.

Modul ini menjaga tiga gerbang kebocoran data:

1. ``as_of`` wajib eksplisit dan sadar zona waktu.
2. Riwayat hanya boleh berisi laga yang sudah selesai dan punya
   ``observed_at`` (kapan hasil itu benar-benar diketahui), dengan
   ``observed_at <= as_of``.
3. Setiap laga yang diprakirakan wajib punya kickoff setelah ``as_of``.

Semua fungsi memakai standard library dan tidak melakukan akses jaringan.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from courtpitch.data import Fixture

OUTCOMES = ("H", "D", "A")
DEFAULT_ALPHA = 1.0
MODE_SYNTHETIC = "synthetic"
MODE_REAL = "real"


class ForecastError(ValueError):
    """Input prakiraan tidak dapat dipercaya apa adanya."""


def _require_aware(value: Any, label: str) -> datetime:
    if not isinstance(value, datetime):
        raise ForecastError(f"{label} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ForecastError(f"{label} must include a UTC offset")
    return value


def parse_as_of(value: Union[str, datetime]) -> datetime:
    """Parse ``as_of``, tolak nilai tanpa offset, lalu normalkan ke UTC.

    Normalisasi ke UTC penting: ``12:00+07:00`` dan ``05:00+00:00`` adalah
    instan yang sama dan harus menghasilkan cutoff, hash, serta kunci prediksi
    yang sama. Tanpa ini, snapshot yang sama bisa dibekukan dua kali dengan
    offset berbeda.
    """

    if isinstance(value, datetime):
        return _require_aware(value, "as_of").astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        raise ForecastError("as_of must be an ISO 8601 timestamp with an offset")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ForecastError(f"as_of is not ISO 8601: {value!r}")
    return _require_aware(parsed, "as_of").astimezone(timezone.utc)


def iso_utc(value: datetime) -> str:
    """Representasi kanonik satu instan, selalu dalam UTC."""

    return _require_aware(value, "timestamp").astimezone(timezone.utc).isoformat()


def _iso(value: datetime) -> str:
    return iso_utc(value)


def _observed_iso(observation: "FixtureObservation") -> str:
    if observation.observed_at is None:
        raise ForecastError(
            f"{observation.fixture.fixture_id}: history observation has no observed_at"
        )
    return iso_utc(observation.observed_at)


@dataclass(frozen=True)
class FixtureObservation:
    """Laga beserta waktu hasilnya diamati.

    ``observed_at`` bernilai ``None`` untuk laga yang belum selesai. Objek
    seperti ini tidak boleh masuk ke riwayat.
    """

    fixture: Fixture
    observed_at: Optional[datetime] = None


@dataclass(frozen=True)
class ForecastItem:
    fixture_id: str
    kickoff: datetime
    home: str
    away: str
    probs: Dict[str, float]
    history_size: int
    prediction_id: str


@dataclass(frozen=True)
class Forecast:
    as_of: datetime
    mode: str
    alpha: float
    window: Optional[int]
    history: List[FixtureObservation]
    items: List[ForecastItem]
    snapshot_hash: str

    def to_payload(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "as_of": _iso(self.as_of),
            "snapshot_hash": self.snapshot_hash,
            "alpha": self.alpha,
            "window": self.window,
            "history": [
                {
                    "fixture_id": observation.fixture.fixture_id,
                    "kickoff": _iso(observation.fixture.kickoff),
                    "home": observation.fixture.home,
                    "away": observation.fixture.away,
                    "home_goals": observation.fixture.home_goals,
                    "away_goals": observation.fixture.away_goals,
                    "observed_at": _observed_iso(observation),
                }
                for observation in self.history
            ],
            "upcoming": [
                {
                    "fixture_id": item.fixture_id,
                    "kickoff": _iso(item.kickoff),
                    "home": item.home,
                    "away": item.away,
                    "probs": dict(item.probs),
                    "history_size": item.history_size,
                    "prediction_id": item.prediction_id,
                }
                for item in self.items
            ],
        }


@dataclass(frozen=True)
class ForecastRequest:
    as_of: datetime
    history: List[FixtureObservation]
    upcoming: List[FixtureObservation]
    alpha: float = DEFAULT_ALPHA
    window: Optional[int] = None
    mode: str = "synthetic"


def observe_completed(
    observations: Iterable[FixtureObservation], *, as_of: datetime
) -> List[FixtureObservation]:
    """Saring riwayat yang sah pada ``as_of``.

    - laga selesai tanpa ``observed_at`` ditolak,
    - observasi setelah ``as_of`` dibuang,
    - observasi sebelum kickoff atau konflik hasil ditolak,
    - duplikat identik menjadi no-op,
    - keluaran diurutkan kronologis.
    """

    cutoff = _require_aware(as_of, "as_of")
    selected: Dict[str, FixtureObservation] = {}

    for observation in observations:
        if not isinstance(observation, FixtureObservation):
            raise ForecastError("history must contain FixtureObservation objects")
        fixture = observation.fixture
        if not isinstance(fixture, Fixture):
            raise ForecastError("history must contain Fixture instances")
        if not isinstance(fixture.fixture_id, str) or not fixture.fixture_id.strip():
            raise ForecastError("history fixture_id must be a non blank string")
        if not isinstance(fixture.home, str) or not fixture.home.strip():
            raise ForecastError(f"{fixture.fixture_id}: home must be a non blank string")
        if not isinstance(fixture.away, str) or not fixture.away.strip():
            raise ForecastError(f"{fixture.fixture_id}: away must be a non blank string")
        if fixture.home == fixture.away:
            raise ForecastError(f"{fixture.fixture_id}: home and away are the same team")
        for goals in (fixture.home_goals, fixture.away_goals):
            if isinstance(goals, bool) or not isinstance(goals, int) or goals < 0:
                raise ForecastError(
                    f"{fixture.fixture_id}: goals must be integers >= 0"
                )
        kickoff = _require_aware(fixture.kickoff, f"{fixture.fixture_id}: kickoff")

        if observation.observed_at is None:
            if kickoff <= cutoff:
                raise ForecastError(
                    f"{fixture.fixture_id}: completed fixture must carry observed_at"
                )
            continue

        observed_at = _require_aware(
            observation.observed_at, f"{fixture.fixture_id}: observed_at"
        )
        if observed_at <= kickoff:
            raise ForecastError(
                f"{fixture.fixture_id}: observed_at must be after kickoff"
            )
        if observed_at > cutoff:
            continue

        existing = selected.get(fixture.fixture_id)
        if existing is not None:
            same_fixture = existing.fixture == fixture
            same_observation = existing.observed_at == observed_at
            if same_fixture and same_observation:
                continue
            raise ForecastError(
                f"{fixture.fixture_id}: konflik observasi duplikat "
                f"(conflict on duplicate fixture_id)"
            )
        selected[fixture.fixture_id] = observation

    return sorted(
        selected.values(),
        key=lambda item: (item.fixture.kickoff, item.fixture.fixture_id),
    )


def _probability_table(
    history: Iterable[FixtureObservation], alpha: float, window: Optional[int]
) -> Dict[str, float]:
    ordered = sorted(
        history, key=lambda item: (item.fixture.kickoff, item.fixture.fixture_id)
    )
    if window is not None:
        ordered = ordered[-window:]

    counts = {outcome: 0 for outcome in OUTCOMES}
    for observation in ordered:
        counts[observation.fixture.result] += 1

    total = len(ordered) + alpha * len(OUTCOMES)
    return {outcome: (counts[outcome] + alpha) / total for outcome in OUTCOMES}


def _validate_parameters(alpha: float, window: Optional[int]) -> None:
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)):
        raise ForecastError("alpha must be a positive number")
    if not math.isfinite(alpha) or alpha <= 0:
        raise ForecastError("alpha must be a positive number")
    if window is not None:
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise ForecastError("window must be a positive integer or null")


def _canonical_hash(request: ForecastRequest, history: List[FixtureObservation]) -> str:
    payload = {
        "as_of": _iso(request.as_of),
        "mode": request.mode,
        "alpha": request.alpha,
        "window": request.window,
        "history": [
            {
                "fixture_id": observation.fixture.fixture_id,
                "kickoff": _iso(observation.fixture.kickoff),
                "home": observation.fixture.home,
                "away": observation.fixture.away,
                "home_goals": observation.fixture.home_goals,
                "away_goals": observation.fixture.away_goals,
                "observed_at": _observed_iso(observation),
            }
            for observation in sorted(
                history,
                key=lambda item: (item.fixture.kickoff, item.fixture.fixture_id),
            )
        ],
        "upcoming": [
            {
                "fixture_id": observation.fixture.fixture_id,
                "kickoff": _iso(observation.fixture.kickoff),
                "home": observation.fixture.home,
                "away": observation.fixture.away,
            }
            for observation in sorted(
                request.upcoming,
                key=lambda item: (item.fixture.kickoff, item.fixture.fixture_id),
            )
        ],
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _prediction_id(snapshot_hash: str, fixture_id: str) -> str:
    encoded = f"{snapshot_hash}:{fixture_id}".encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def forecast_upcoming(
    history: Iterable[FixtureObservation],
    upcoming: Iterable[FixtureObservation],
    as_of: Union[str, datetime],
    *,
    alpha: float = DEFAULT_ALPHA,
    window: Optional[int] = None,
    mode: str = "synthetic",
) -> Forecast:
    """Hitung probabilitas H/D/A untuk laga yang kickoff setelah ``as_of``."""

    cutoff = parse_as_of(as_of)
    _validate_parameters(alpha, window)
    if not isinstance(mode, str) or not mode.strip():
        raise ForecastError("mode must be a non blank string")

    frozen_history = observe_completed(history, as_of=cutoff)

    upcoming_list = list(upcoming)
    seen_ids = set()
    for observation in upcoming_list:
        if not isinstance(observation, FixtureObservation):
            raise ForecastError("upcoming must contain FixtureObservation objects")
        fixture = observation.fixture
        if not isinstance(fixture, Fixture):
            raise ForecastError("upcoming must contain Fixture instances")
        if not isinstance(fixture.fixture_id, str) or not fixture.fixture_id.strip():
            raise ForecastError("upcoming fixture_id must be a non blank string")
        kickoff = _require_aware(fixture.kickoff, f"{fixture.fixture_id}: kickoff")
        if kickoff <= cutoff:
            raise ForecastError(
                f"{fixture.fixture_id}: upcoming kickoff must be in the future "
                f"relative to as_of"
            )
        if observation.observed_at is not None:
            raise ForecastError(
                f"{fixture.fixture_id}: upcoming fixture must not have observed_at"
            )
        if not fixture.home or not fixture.away:
            raise ForecastError(f"{fixture.fixture_id}: home and away must be named")
        if fixture.home == fixture.away:
            raise ForecastError(f"{fixture.fixture_id}: home and away are the same team")
        if fixture.fixture_id in seen_ids:
            raise ForecastError(f"{fixture.fixture_id}: fixture_id duplikat")
        seen_ids.add(fixture.fixture_id)

    history_ids = {observation.fixture.fixture_id for observation in frozen_history}
    overlap = history_ids & seen_ids
    if overlap:
        raise ForecastError(
            f"fixture_id muncul di riwayat dan daftar mendatang: {sorted(overlap)[0]}"
        )

    request = ForecastRequest(
        as_of=cutoff,
        history=frozen_history,
        upcoming=upcoming_list,
        alpha=float(alpha),
        window=window,
        mode=mode.strip(),
    )
    snapshot_hash = _canonical_hash(request, frozen_history)
    probs = _probability_table(frozen_history, float(alpha), window)

    items: List[ForecastItem] = []
    for observation in sorted(
        upcoming_list, key=lambda item: (item.fixture.kickoff, item.fixture.fixture_id)
    ):
        fixture = observation.fixture
        items.append(
            ForecastItem(
                fixture_id=fixture.fixture_id,
                kickoff=fixture.kickoff,
                home=fixture.home,
                away=fixture.away,
                probs=dict(probs),
                history_size=len(frozen_history),
                prediction_id=_prediction_id(snapshot_hash, fixture.fixture_id),
            )
        )

    return Forecast(
        as_of=cutoff,
        mode=request.mode,
        alpha=request.alpha,
        window=request.window,
        history=frozen_history,
        items=items,
        snapshot_hash=snapshot_hash,
    )


def _parse_goals(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ForecastError(f"{label} must be an integer")
    if value < 0:
        raise ForecastError(f"{label} must be >= 0")
    return value


def _fixture_from_row(row: Any, label: str, *, require_observed: bool):
    if not isinstance(row, Mapping):
        raise ForecastError(f"{label} must be an object")
    for key in ("fixture_id", "kickoff", "home", "away"):
        if key not in row:
            raise ForecastError(f"{label}: missing field {key}")

    fixture_id = row["fixture_id"]
    if not isinstance(fixture_id, str) or not fixture_id.strip():
        raise ForecastError(f"{label}: fixture_id must be a non blank string")
    fixture_id = fixture_id.strip()

    kickoff = row["kickoff"]
    if not isinstance(kickoff, str):
        raise ForecastError(f"{label}: kickoff must be an ISO 8601 string")
    try:
        kickoff_dt = datetime.fromisoformat(kickoff.strip())
    except ValueError:
        raise ForecastError(f"{label}: kickoff is not ISO 8601: {kickoff!r}")
    _require_aware(kickoff_dt, f"{label}: kickoff")

    home = row["home"]
    away = row["away"]
    if not isinstance(home, str) or not isinstance(away, str) or not home.strip() or not away.strip():
        raise ForecastError(f"{label}: home and away must be non blank strings")
    home = home.strip()
    away = away.strip()
    if home == away:
        raise ForecastError(f"{label}: home and away are the same team")

    if require_observed:
        for key in ("home_goals", "away_goals"):
            if key not in row:
                raise ForecastError(
                    f"{label}: completed fixture must include {key}"
                )
    home_goals = _parse_goals(row.get("home_goals", 0), f"{label}: home_goals")
    away_goals = _parse_goals(row.get("away_goals", 0), f"{label}: away_goals")

    fixture = Fixture(
        fixture_id=fixture_id,
        kickoff=kickoff_dt,
        home=home,
        away=away,
        home_goals=home_goals,
        away_goals=away_goals,
    )

    observed_at = row.get("observed_at")
    if require_observed:
        if observed_at is None:
            raise ForecastError(f"{label}: observed_at is required for completed history")
        if not isinstance(observed_at, str):
            raise ForecastError(f"{label}: observed_at must be an ISO 8601 string")
        try:
            observed_dt = datetime.fromisoformat(observed_at.strip())
        except ValueError:
            raise ForecastError(f"{label}: observed_at is not ISO 8601: {observed_at!r}")
        _require_aware(observed_dt, f"{label}: observed_at")
    else:
        if observed_at is not None:
            raise ForecastError(f"{label}: upcoming fixture must not have observed_at")
        observed_dt = None

    return FixtureObservation(fixture=fixture, observed_at=observed_dt)


def _read_json(path: Union[str, Path]) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as error:
        raise ForecastError(f"cannot read JSON input: {error}")
    except json.JSONDecodeError as error:
        raise ForecastError(f"input is not valid JSON: {error}")


def load_forecast_request(
    path: Union[str, Path], *, as_of: Union[str, datetime, None] = None
) -> ForecastRequest:
    """Muat permintaan JSON offline dan validasi bentuknya.

    Bentuk minimal::

        {
          "as_of": "2025-09-01T12:00:00+07:00",
          "history": [{"fixture_id": ..., "kickoff": ..., "home": ...,
                       "away": ..., "home_goals": ..., "away_goals": ...,
                       "observed_at": ...}],
          "upcoming": [{"fixture_id": ..., "kickoff": ..., "home": ..., "away": ...}]
        }

    ``as_of`` boleh diberikan lewat argumen CLI. Jika keduanya ada, nilainya
    harus menunjuk waktu yang sama.
    """

    payload = _read_json(path)
    if not isinstance(payload, Mapping):
        raise ForecastError("JSON root must be an object")

    file_as_of = payload.get("as_of")
    if as_of is None and file_as_of is None:
        raise ForecastError("as_of must be provided explicitly")
    if as_of is not None:
        cutoff = parse_as_of(as_of)
        if file_as_of is not None and parse_as_of(file_as_of) != cutoff:
            raise ForecastError("as_of from CLI differs from as_of in JSON input")
    else:
        if file_as_of is None:
            raise ForecastError("as_of must be provided explicitly")
        cutoff = parse_as_of(file_as_of)

    history_rows = payload.get("history")
    if history_rows is None:
        history_rows = payload.get("completed", [])
    upcoming_rows = payload.get("upcoming")
    if upcoming_rows is None:
        upcoming_rows = payload.get("fixtures", [])
    if not isinstance(history_rows, list):
        raise ForecastError("history must be a list")
    if not isinstance(upcoming_rows, list):
        raise ForecastError("upcoming must be a list")

    history = [
        _fixture_from_row(row, f"history[{index}]", require_observed=True)
        for index, row in enumerate(history_rows)
    ]
    upcoming = [
        _fixture_from_row(row, f"upcoming[{index}]", require_observed=False)
        for index, row in enumerate(upcoming_rows)
    ]

    alpha = payload.get("alpha", DEFAULT_ALPHA)
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)):
        raise ForecastError("alpha must be a positive number")
    window = payload.get("window")
    if window is not None and (
        isinstance(window, bool) or not isinstance(window, int) or window < 1
    ):
        raise ForecastError("window must be a positive integer or null")
    mode = payload.get("mode", "synthetic")
    if not isinstance(mode, str) or not mode.strip():
        raise ForecastError("mode must be a non blank string")

    return ForecastRequest(
        as_of=cutoff,
        history=history,
        upcoming=upcoming,
        alpha=float(alpha),
        window=window,
        mode=mode.strip(),
    )


def render_text(forecast: Forecast) -> str:
    """Render ringkas untuk manusia, tanpa karakter em dash."""

    lines = [
        f"as_of: {_iso(forecast.as_of)}",
        f"snapshot: {forecast.snapshot_hash}",
        f"riwayat selesai: {len(forecast.history)} laga",
        f"mode: {forecast.mode}",
    ]
    for item in forecast.items:
        lines.append(
            "prediksi {fixture} {kickoff} {home} vs {away}: "
            "H={H:.4f} D={D:.4f} A={A:.4f} (n={n})".format(
                fixture=item.fixture_id,
                kickoff=_iso(item.kickoff),
                home=item.home,
                away=item.away,
                H=item.probs["H"],
                D=item.probs["D"],
                A=item.probs["A"],
                n=item.history_size,
            )
        )
    if not forecast.items:
        lines.append("tidak ada laga mendatang")
    return "\n".join(lines)
