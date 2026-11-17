"""Queue-shrinking signals: pure evaluation, no I/O.

One update() is a single evaluation; requiring several consecutive breaches
(confirm_polls) is the engine's job.
"""
from collections import deque
from dataclasses import dataclass, field

from .models import Queue


@dataclass
class SignalConfig:
    drop_from_peak_pct: float | None = 50.0
    drop_rate_pct: float | None = None
    drop_rate_window_s: float = 10.0
    floor_shares: int | None = None
    floor_rials: int | None = None
    order_count_drop_pct: float | None = None
    mode: str = "any"  # "any" | "all"
    confirm_polls: int = 2
    min_queue_shares: int = 0
    reference_size: int | None = None


@dataclass
class SignalResult:
    breached: bool
    reasons: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


def _drop_pct(peak: float, now: float) -> float:
    """Percent fall from peak to now; 0 when there is no peak to fall from."""
    if peak <= 0:
        return 0.0
    return (peak - now) * 100 / peak


class SignalTracker:
    def __init__(self, cfg: SignalConfig):
        self.cfg = cfg
        self._peak = 0
        self._peak_orders = 0
        self._history: deque[tuple[float, int]] = deque()
        self._seeded = False

    def reset(self) -> None:
        """Forget peak and history; the next update re-seeds the peak."""
        self._peak = 0
        self._peak_orders = 0
        self._history.clear()
        self._seeded = False

    def update(self, queue: Queue, now: float) -> SignalResult:
        cfg = self.cfg
        if not self._seeded:
            self._peak = max(queue.qty, cfg.reference_size or 0)
            self._peak_orders = queue.orders
            self._seeded = True
        else:
            self._peak = max(self._peak, queue.qty)
            self._peak_orders = max(self._peak_orders, queue.orders)

        cutoff = now - cfg.drop_rate_window_s
        while self._history and self._history[0][0] < cutoff:
            self._history.popleft()
        self._history.append((now, queue.qty))
        window_max = max(q for _, q in self._history)

        drop_from_peak = _drop_pct(self._peak, queue.qty)
        drop_rate = _drop_pct(window_max, queue.qty)
        order_drop = _drop_pct(self._peak_orders, queue.orders)
        pct_of_peak = queue.qty * 100 / self._peak if self._peak > 0 else 100.0

        # (name, enabled, breached), in reporting order
        checks = [
            ("drop_from_peak", cfg.drop_from_peak_pct is not None,
             cfg.drop_from_peak_pct is not None
             and drop_from_peak >= cfg.drop_from_peak_pct),
            ("drop_rate", cfg.drop_rate_pct is not None,
             cfg.drop_rate_pct is not None and drop_rate >= cfg.drop_rate_pct),
            ("floor", cfg.floor_shares is not None or cfg.floor_rials is not None,
             (cfg.floor_shares is not None and queue.qty <= cfg.floor_shares)
             or (cfg.floor_rials is not None
                 and queue.qty * queue.price <= cfg.floor_rials)),
            ("order_count_drop", cfg.order_count_drop_pct is not None,
             cfg.order_count_drop_pct is not None
             and order_drop >= cfg.order_count_drop_pct),
        ]
        enabled = [(n, b) for n, e, b in checks if e]
        hit = [n for n, b in enabled if b]
        if cfg.mode == "all":
            breached = bool(enabled) and len(hit) == len(enabled)
        else:
            breached = bool(hit)

        metrics = {
            "volume": queue.qty,
            "peak": self._peak,
            "pct_of_peak": pct_of_peak,
            "drop_rate_pct": drop_rate,
            "orders": queue.orders,
            "peak_orders": self._peak_orders,
        }
        return SignalResult(breached, hit if breached else [], metrics)
