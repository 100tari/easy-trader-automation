"""Payload parsers: TSETMC REST payloads and broker Lightstreamer fields."""
import datetime as _dt
import math

from queue_watch.models import Book, Level, Limits

_STREAM_LEVELS = 5
_LEVEL1_KEYS = tuple(
    f"{side}-{what}-1"
    for side in ("buy", "sell")
    for what in ("price", "volume", "order-count")
)


def _num(v):
    """Tolerant number conversion (Lightstreamer sends strings)."""
    if v is None or v == "":
        raise ValueError("missing number")
    n = float(v)
    if not math.isfinite(n):
        raise ValueError("non-finite number")
    return n


def _levels(rows, price_key, qty_key, orders_key):
    out = []
    for r in rows:
        try:
            price, qty, orders = (_num(r.get(price_key)), _num(r.get(qty_key)),
                                  _num(r.get(orders_key) or 0))
        except (ValueError, TypeError):
            continue
        if price > 0 and qty > 0:
            out.append(Level(price, int(qty), int(orders)))
    return tuple(out)


def _sorted_levels(rows):
    return sorted(rows, key=lambda r: r.get("number") or 0)


def _book_from_rows(rows, ts, source_ts=None):
    rows = _sorted_levels(rows)
    return Book(
        ts,
        _levels(rows, "pMeDem", "qTitMeDem", "zOrdMeDem"),
        _levels(rows, "pMeOf", "qTitMeOf", "zOrdMeOf"),
        source_ts,
    )


def parse_tsetmc_book(payload: dict, ts: float) -> Book:
    return _book_from_rows(payload.get("bestLimits") or [], ts)


def _positive(v):
    try:
        n = _num(v)
    except (ValueError, TypeError):
        return None
    return n if n > 0 else None


def parse_tsetmc_limits(payload: dict) -> Limits:
    info = payload.get("closingPriceInfo") or {}
    pmin, pmax = _positive(info.get("priceMin")), _positive(info.get("priceMax"))
    if pmin is None or pmax is None:
        raise ValueError("priceMin/priceMax missing or not positive")
    state = ((info.get("instrumentState") or {}).get("cEtaval") or "").strip()
    return Limits(pmin, pmax, state)


def group_history(payload: dict, day: _dt.date) -> list[Book]:
    groups: dict[int, list[dict]] = {}
    for row in payload.get("bestLimitsHistory") or []:
        try:
            h = int(row["hEven"])
            _dt.time(h // 10000, h // 100 % 100, h % 100)  # validates HHMMSS
        except (KeyError, ValueError, TypeError):
            continue  # skip malformed rows; valid rows still produce Books
        groups.setdefault(h, []).append(row)
    books = []
    for h, rows in groups.items():
        t = _dt.datetime(day.year, day.month, day.day, h // 10000, h // 100 % 100, h % 100)
        books.append(_book_from_rows(rows, t.timestamp()))
    books.sort(key=lambda b: b.ts)
    return books


def _parse_source_ts(value, ts):
    """PROVISIONAL: the real broker-stream timestamp format is unknown until a
    live probe (see the broker-stream findings). Accepts a numeric epoch
    (seconds, or milliseconds if > 1e11) or an HH:MM:SS / HHMMSS string taken
    as local time on the date of the book's receipt time. Anything else gives
    None; never raises."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            n = float(value)
        elif isinstance(value, str) and value.strip():
            s = value.strip()
            digits = s.replace(":", "")
            if (digits.isdigit() and len(digits) == 6
                    and (":" not in s or (len(s) == 8 and s[2] == ":" and s[5] == ":"))):
                day = _dt.datetime.fromtimestamp(ts)
                return _dt.datetime(day.year, day.month, day.day, int(digits[:2]),
                                    int(digits[2:4]), int(digits[4:])).timestamp()
            n = float(s)
        else:
            return None
        if not math.isfinite(n) or n <= 0:
            return None
        return n / 1000.0 if n > 1e11 else n
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def parse_stream_book(fields: dict, ts: float) -> Book:
    """Build a Book from broker `bestlimit` fields. Raises ValueError when a
    level-1 KEY is absent (field not yet received in a partial snapshot). A
    present key with ""/0/None/non-positive/non-finite value is an empty
    level and is dropped (a legitimately empty side). Levels 2..5 may be
    absent."""
    missing = [k for k in _LEVEL1_KEYS if k not in fields]
    if missing:
        raise ValueError(f"level-1 fields missing: {', '.join(missing)}")
    rows = []
    for i in range(1, _STREAM_LEVELS + 1):
        rows.append({
            "number": i,
            "pMeDem": fields.get(f"buy-price-{i}"),
            "qTitMeDem": fields.get(f"buy-volume-{i}"),
            "zOrdMeDem": fields.get(f"buy-order-count-{i}"),
            "pMeOf": fields.get(f"sell-price-{i}"),
            "qTitMeOf": fields.get(f"sell-volume-{i}"),
            "zOrdMeOf": fields.get(f"sell-order-count-{i}"),
        })
    book = _book_from_rows(rows, ts)
    return Book(book.ts, book.bids, book.asks, _parse_source_ts(fields.get("timestamp"), ts))


def _volume(v):
    n = _positive(v)
    return int(n) if n is not None else None


def parse_stream_limits(fields: dict) -> Limits | None:
    lo, hi = _positive(fields.get("min-daily-price")), _positive(fields.get("max-daily-price"))
    if lo is None or hi is None:
        return None
    return Limits(
        price_min=lo, price_max=hi,
        state=str(fields.get("state-code") or "").strip(),
        order_min=lo, order_max=hi,
        max_buy_volume=_volume(fields.get("max-valid-buy-volume")),
        max_sell_volume=_volume(fields.get("max-valid-sell-volume")),
    )
