"""In memory draft baskets for the web surface.

The screen lets a person click a few 1X2 picks and see the draft review, but
the basket lives in a Python dict keyed by an opaque cookie, never in SQLite.
Freezing a slip is still a CLI step (``run_slip.py freeze``), so a browser
cannot quietly write something that looks official.

Reads refresh quotes until a change needs acknowledgement. Keep the change
visible and block edits until the user acknowledges it, then refresh again.
"""

from __future__ import annotations

import copy
import secrets
import threading
from typing import Any, Dict, List, Mapping, Optional, Tuple

from courtpitch import parlay
from courtpitch.parlay import FixtureOption, ParlaySlip, SlipReview

MAX_SESSIONS = 256


class BasketError(Exception):
    """A rejected basket mutation. The web layer turns this into a 400."""


class Basket:
    """One browser session's draft slip."""

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self._slip = ParlaySlip()

    def _require_reviewed_quotes(self) -> None:
        if self._slip.pending_quote_changes:
            raise BasketError("Review and acknowledge quote changes before editing the basket")

    def acknowledge(self) -> None:
        with self._lock:
            if not self._slip.pending_quote_changes:
                raise BasketError("No quote changes to acknowledge")
            self._slip.acknowledge_quote_changes()

    def select(
        self, options: Mapping[str, FixtureOption], fixture_id: str, outcome: str
    ) -> str:
        """Add or replace the pick for one fixture, returning what changed."""

        fixture_id = (fixture_id or "").strip()
        outcome = (outcome or "").strip().upper()
        if outcome not in parlay.OUTCOMES:
            raise BasketError(
                "outcome must be one of " + ", ".join(parlay.OUTCOMES)
            )
        with self._lock:
            self._require_reviewed_quotes()
            option = options.get(fixture_id)
            if option is None:
                raise BasketError(
                    f"no fixture {fixture_id!r} in the latest frozen run"
                )
            return self._slip.select(option, outcome)

    def remove(self, fixture_id: str) -> bool:
        with self._lock:
            self._require_reviewed_quotes()
            return self._slip.remove((fixture_id or "").strip())

    def clear(self) -> None:
        with self._lock:
            self._require_reviewed_quotes()
            self._slip.clear()

    def review(self, options: Mapping[str, FixtureOption]) -> Tuple[SlipReview, List[Dict[str, Any]]]:
        """Refresh quotes against the latest run and return the draft review."""

        with self._lock:
            if not self._slip.pending_quote_changes:
                self._slip.refresh_quotes(options)
            changes = self._slip.pending_quote_changes
            review = self._slip.review()
        drift = [
            {
                "fixture_id": change.fixture_id,
                "outcome": change.outcome,
                "old_quote": change.old_quote,
                "new_quote": change.new_quote,
                "old_quote_version": change.old_quote_version,
                "new_quote_version": change.new_quote_version,
            }
            for change in changes
        ]
        return review, drift

    def freeze_snapshot(
        self, options: Mapping[str, FixtureOption]
    ) -> ParlaySlip:
        """Return a reviewed copy of the draft, refusing drifted quotes."""

        with self._lock:
            if not self._slip.pending_quote_changes:
                self._slip.refresh_quotes(options)
            if self._slip.pending_quote_changes:
                raise parlay.DraftQuoteDriftError(self._slip.pending_quote_changes)
            if self._slip.leg_count == 0:
                raise BasketError("cannot freeze an empty basket")
            self._slip.mark_reviewed()
            return copy.deepcopy(self._slip)


class Baskets:
    """Cookie token to basket map, bounded so a long lived server stays small."""

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self._max = max(1, int(max_sessions))
        self._lock = threading.Lock()
        self._items: Dict[str, Basket] = {}

    def resolve(self, token: Optional[str]) -> Tuple[Basket, Optional[str]]:
        """Return the basket for a token, minting a token when needed.

        An unknown token (server restarted, or a stale cookie) gets a fresh
        empty basket rather than an error: the draft was never persisted, and
        silently starting over is less surprising than a 400 on a page load.
        """

        with self._lock:
            if token and token in self._items:
                return self._items[token], None
            token = secrets.token_urlsafe(16)
            basket = Basket(self._lock)
            self._items[token] = basket
            while len(self._items) > self._max:
                self._items.pop(next(iter(self._items)))
            return basket, token

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
