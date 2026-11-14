"""Watch state machine: turns (book, limits) steps into events.

The engine never trades. It only emits events; the caller decides what to do
with a "fired" event (see trade_allowed / block_reason).
"""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from .models import Book, Limits, Side, classify_state, detect_queue
from .signals import SignalConfig, SignalTracker


class WatchState(str, Enum):
    WAITING = "waiting"
    ARMED_ON_QUEUE = "armed_on_queue"
    FIRED = "fired"


@dataclass
class Event:
    kind: str  # queue_formed | fired | stale | recovered | state_unknown
    ts: float
    data: dict = field(default_factory=dict)


def _parse_hms(text: str) -> float:
    """Seconds since midnight for "HH:MM:SS"; ValueError when malformed."""
    parts = text.split(":")
    if len(parts) != 3:
        raise ValueError(f"expected HH:MM:SS, got {text!r}")
    try:
        h, m, s = (int(p) for p in parts)
    except ValueError:
        raise ValueError(f"expected HH:MM:SS, got {text!r}") from None
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
        raise ValueError(f"expected HH:MM:SS, got {text!r}")
    return h * 3600 + m * 60 + s


class WatchEngine:
    def __init__(self, watch_id: str, queue_side: Side, signals: SignalConfig,
                 max_poll_age_s: float = 3.0,
                 session_start: str = "08:45:00",
                 session_end: str = "12:30:00",
                 notify_on_form: bool = False):
        self.watch_id = watch_id
        self.queue_side = queue_side
        self.signals = signals
        self.max_poll_age_s = max_poll_age_s
        self.notify_on_form = notify_on_form
        self._start = _parse_hms(session_start)
        self._end = _parse_hms(session_end)
        if self._start > self._end:
            raise ValueError("session_start is after session_end")
        self._tracker = SignalTracker(signals)
        self._state = WatchState.WAITING
        self._breaches = 0
        self._last_metrics: dict = {}
        self._seen_unknown: set[str] = set()
        self._fail_since: float | None = None
        self._stale_emitted = False

    @property
    def state(self) -> WatchState:
        return self._state

    def rearm(self) -> None:
        """Back to WAITING with a fresh tracker, counter and feed health."""
        self._tracker.reset()
        self._breaches = 0
        self._last_metrics = {}
        self._fail_since = None
        self._stale_emitted = False
        self._state = WatchState.WAITING

    def _in_session(self, now: float) -> bool:
        t = datetime.fromtimestamp(now)
        secs = t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6
        return self._start <= secs <= self._end

    def step(self, now: float, book: Book | None,
             limits: Limits | None) -> list[Event]:
        if self._state is WatchState.FIRED:
            return []
        events: list[Event] = []

        # Feed health: no book or no limits means nothing can be evaluated.
        if book is None or limits is None:
            self._breaches = 0
            if self._fail_since is None:
                self._fail_since = now
            if (not self._stale_emitted
                    and now - self._fail_since > self.max_poll_age_s):
                self._stale_emitted = True
                events.append(Event("stale", now, {
                    "since": self._fail_since,
                    "age_s": now - self._fail_since}))
            return events
        self._fail_since = None
        if self._stale_emitted:
            self._stale_emitted = False
            events.append(Event("recovered", now, {}))

        if not self._in_session(now):
            self._breaches = 0
            return events

        code = classify_state(limits.state)
        if code == "non_trading":
            self._breaches = 0
            return events
        block_reason: str | None = None
        if code == "unknown":
            block_reason = f"state:{limits.state}"
            if limits.state not in self._seen_unknown:
                self._seen_unknown.add(limits.state)
                events.append(Event("state_unknown", now,
                                    {"state": limits.state}))
        if now - book.ts > self.max_poll_age_s:
            block_reason = "stale"  # takes precedence over the state block

        queue = detect_queue(book, limits)
        if queue is not None and queue.side != self.queue_side:
            queue = None

        if self._state is WatchState.WAITING:
            if queue is None or queue.qty < self.signals.min_queue_shares:
                return events
            self._tracker.reset()
            self._breaches = 0
            self._state = WatchState.ARMED_ON_QUEUE
            if self.notify_on_form:
                events.append(Event("queue_formed", now, {
                    "side": queue.side.value, "qty": queue.qty,
                    "orders": queue.orders, "price": queue.price}))
            # fall through: this step also seeds the tracker

        if queue is None:
            events.append(self._fire(now, ["queue_broken"],
                                     dict(self._last_metrics), block_reason))
            return events

        result = self._tracker.update(queue, now)
        self._last_metrics = result.metrics
        self._breaches = self._breaches + 1 if result.breached else 0
        if self._breaches >= max(1, self.signals.confirm_polls):
            events.append(self._fire(now, list(result.reasons),
                                     dict(result.metrics), block_reason))
        return events

    def _fire(self, now: float, reasons: list[str], metrics: dict,
              block_reason: str | None) -> Event:
        self._state = WatchState.FIRED
        return Event("fired", now, {
            "reasons": reasons,
            "metrics": metrics,
            "trade_allowed": block_reason is None,
            "block_reason": block_reason,
        })
