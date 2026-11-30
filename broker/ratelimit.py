"""F6: hourly sliding-window rate limiting + 429 detection.

Broker (EasyTrader, verified in live bundle): HTTP 429 or message
"محدودیت 1000 سفارش در ساعت" -> 1000 orders per account per hour.
Batch operations count N (len(draftIds)) toward the cap.
"""
import time

ORDER_RATE_LIMIT_PER_HOUR = 1000
WINDOW_SECONDS = 3600.0

# Persian message observed in live bundle (exact string, ZWNJ included).
RATE_LIMIT_MARKERS = (
    "محدودیت 1000 سفارش در ساعت",
    "محدودیت ۱۰۰۰ سفارش در ساعت",
    "order limit",  # defensive; not confirmed live
)

RATE_LIMITED = "rate_limited"


def _message_text(data) -> str:
    if isinstance(data, dict):
        parts = [str(v) for v in data.values() if isinstance(v, (str, int, float))]
        oms = data.get("omsError")
        if isinstance(oms, list):
            for err in oms:
                if isinstance(err, dict):
                    parts.extend(str(v) for v in err.values() if isinstance(v, (str, int, float)))
        return " ".join(parts)
    return str(data) if data is not None else ""


def is_rate_limited(status, data) -> bool:
    """True on HTTP 429 or confirmed broker rate-limit message."""
    if status == 429:
        return True
    text = _message_text(data)
    return any(m in text for m in RATE_LIMIT_MARKERS)


class HourlyRateLimiter:
    """Per-account sliding-window limiter; events older than 3600s are pruned."""

    def __init__(self, max_per_hour: int = ORDER_RATE_LIMIT_PER_HOUR, clock=time.monotonic):
        self.max_per_hour = int(max_per_hour)
        self._clock = clock
        self._events: list[float] = []

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        self._events = [t for t in self._events if t > cutoff]

    def used(self) -> int:
        self._prune(self._clock())
        return len(self._events)

    def remaining(self) -> int:
        return max(0, self.max_per_hour - self.used())

    def try_acquire(self, n: int = 1) -> bool:
        """Atomically reserve n slots; returns False and reserves nothing on failure."""
        n = int(n)
        if n < 0:
            raise ValueError("n must be >= 0")
        now = self._clock()
        self._prune(now)
        if len(self._events) + n > self.max_per_hour:
            return False
        self._events.extend([now] * n)
        return True
