"""Synthetic order-book fixtures for tests and dry runs."""
from .models import Book, Level, Limits, Side


def _levels(level: tuple[float, int, int] | None) -> tuple[Level, ...]:
    if level is None:
        return ()
    price, qty, orders = level
    return (Level(price, qty, orders),)


def make_book(ts: float,
              bid: tuple[float, int, int] | None = None,
              ask: tuple[float, int, int] | None = None) -> Book:
    """Book with at most one level per side; (price, qty, orders) tuples."""
    return Book(ts, _levels(bid), _levels(ask))


def collapse_series(limits: Limits, start_ts: float, volumes: list[int],
                    orders: int = 50, step_s: float = 1.0,
                    side: Side = Side.BUY,
                    end_broken: bool = False) -> list[Book]:
    """One book per volume with the queue at the limit price.

    With end_broken, a final book follows in which the price has left the
    limit (one price unit inside the band, so no queue is detected).
    """
    buy = side is Side.BUY
    limit_price = limits.price_max if buy else limits.price_min

    def book_at(ts: float, price: float, qty: int) -> Book:
        level = (price, qty, orders)
        return make_book(ts, bid=level) if buy else make_book(ts, ask=level)

    books = [book_at(start_ts + i * step_s, limit_price, v)
             for i, v in enumerate(volumes)]
    if end_broken:
        inside = limit_price - 1 if buy else limit_price + 1
        last_qty = volumes[-1] if volumes else 0
        books.append(book_at(start_ts + len(volumes) * step_s, inside, last_qty))
    return books
