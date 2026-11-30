"""Core data types and queue detection for queue watch."""
from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True)
class Level:
    price: float
    qty: int
    orders: int


@dataclass(frozen=True)
class Book:
    """Order book snapshot, best level first, empty levels dropped.

    ts is local receipt time; source_ts is the publisher time when known.
    """
    ts: float
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    source_ts: float | None = None


@dataclass(frozen=True)
class Limits:
    """price_* are exchange limits (queue detection); order_* are the broker's
    accepted band; volumes are the broker per-order maximums."""
    price_min: float
    price_max: float
    state: str
    order_min: float | None = None
    order_max: float | None = None
    max_buy_volume: int | None = None
    max_sell_volume: int | None = None


@dataclass(frozen=True)
class OrderPlace:
    """Native queue placement for one order (SLE_ADAPTER orderplace stream).

    order_place = rank in queue (live maps `placement`); volume_ahead = shares
    ahead (live `volume-ahead`). Verified schema ["isin","volume-ahead","placement"].
    """
    isin: str
    order_id: str
    volume_ahead: int
    order_place: int


@dataclass(frozen=True)
class WatchKey:
    isin: str  # the broker stream needs this
    ins_code: str  # TSETMC needs this


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Queue:
    side: Side
    qty: int
    orders: int
    price: float


def detect_queue(book: Book, limits: Limits) -> Queue | None:
    """Buy queue: best bid sits at price_max with volume and no ask at or
    below it. Sell queue is the mirror at price_min. Collapsed limits
    (frozen instrument) are never a queue."""
    if limits.price_max <= limits.price_min:
        return None
    if book.bids:
        bid = book.bids[0]
        if (bid.price > 0 and bid.qty > 0 and bid.price == limits.price_max
                and not any(a.qty > 0 and a.price <= bid.price for a in book.asks)):
            return Queue(Side.BUY, bid.qty, bid.orders, bid.price)
    if book.asks:
        ask = book.asks[0]
        if (ask.price > 0 and ask.qty > 0 and ask.price == limits.price_min
                and not any(b.qty > 0 and b.price >= ask.price for b in book.bids)):
            return Queue(Side.SELL, ask.qty, ask.orders, ask.price)
    return None


TRADING_STATES = {"A"}
# Unverified list: only "A" (title مجاز) was observed on 2026-11-14. Confirm the
# others at the first live session and from Task 0's `state-code` findings.
NON_TRADING_STATES = {"AG", "AS", "AR", "I", "IG", "IS", "IR"}


def classify_state(state: str) -> str:
    if state in TRADING_STATES:
        return "trading"
    if state in NON_TRADING_STATES:
        return "non_trading"
    return "unknown"
