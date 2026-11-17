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
        self._last_book_ts: float | None = None

    @property
    def state(self) -> WatchState:
        return self._state

    def rearm(self) -> None:
        """Back to WAITING with a fresh tracker, counter and feed health."""
        self._to_waiting()
        self._fail_since = None
        self._stale_emitted = False

    def _in_session(self, now: float) -> bool:
        t = datetime.fromtimestamp(now)
        secs = t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6
        return self._start <= secs <= self._end

    def _to_waiting(self) -> None:
        """Drop the armed queue: fresh tracker, counter and observation clock."""
        self._tracker.reset()
        self._breaches = 0
        self._last_metrics = {}
        self._last_book_ts = None
        self._state = WatchState.WAITING

    def _unhealthy(self, now: float, events: list[Event]) -> list[Event]:
        """Nothing evaluable this step: reset confirmation, run stale timer."""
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

    def _healthy(self, now: float, events: list[Event]) -> None:
        self._fail_since = None
        if self._stale_emitted:
            self._stale_emitted = False
            events.insert(0, Event("recovered", now, {}))

    def _broken_evidence(self, book: Book, limits: Limits) -> bool:
        """True only when the book positively shows the watched queue broke.

        Buy: a bid below price_max, or an ask at or below price_max. Sell is
        the mirror. An empty book or degenerate limits prove nothing.
        """
        lo, hi = limits.price_min, limits.price_max
        if lo <= 0 or hi <= 0 or hi <= lo:
            return False
        bids = [lv for lv in book.bids if lv.qty > 0 and lv.price > 0]
        asks = [lv for lv in book.asks if lv.qty > 0 and lv.price > 0]
        if self.queue_side is Side.BUY:
            return ((bool(bids) and bids[0].price < hi)
                    or any(a.price <= hi for a in asks))
        return ((bool(asks) and asks[0].price > lo)
                or any(b.price >= lo for b in bids))

    def step(self, now: float, book: Book | None,
             limits: Limits | None) -> list[Event]:
        if self._state is WatchState.FIRED:
            return []
        events: list[Event] = []

        # Feed health: no book or no limits means nothing can be evaluated.
        # Honor the session boundary even during a feed outage so an armed
        # queue does not carry across sessions (CORE-5).
        if book is None or limits is None:
            if not self._in_session(now):
                self._healthy(now, events)
                if self._state is WatchState.ARMED_ON_QUEUE:
                    self._to_waiting()
                return events
            return self._unhealthy(now, events)

        if not self._in_session(now):
            self._healthy(now, events)
            if self._state is WatchState.ARMED_ON_QUEUE:
                self._to_waiting()  # a queue does not carry across sessions
            self._breaches = 0
            return events

        code = classify_state(limits.state)
        if code == "non_trading":
            self._healthy(now, events)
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

        if (self._state is WatchState.ARMED_ON_QUEUE and queue is None
                and not self._broken_evidence(book, limits)):
            # Blank or degenerate data: ambiguous, never a trade trigger.
            return self._unhealthy(now, events)
        self._healthy(now, events)

        # Count distinct observations only: a repeated/older book is a no-op.
        if self._last_book_ts is not None and book.ts <= self._last_book_ts:
            return events
        self._last_book_ts = book.ts

        if self._state is WatchState.WAITING:
            if queue is None or queue.qty < self.signals.min_queue_shares:
                return events
            self._tracker.reset()
            self._state = WatchState.ARMED_ON_QUEUE
            if self.notify_on_form:
                events.append(Event("queue_formed", now, {
                    "side": queue.side.value, "qty": queue.qty,
                    "orders": queue.orders, "price": queue.price}))
            # The arming step only seeds the tracker; it never fires.
            self._last_metrics = self._tracker.update(queue, now).metrics
            self._breaches = 0
            return events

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
