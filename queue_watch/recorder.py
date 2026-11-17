"""Market data and queue state recording for queue watch."""
import datetime as dt
import json
from pathlib import Path
from typing import Callable

from queue_watch.models import Book, Queue


def default_path(symbol: str, day: dt.date | None = None) -> str:
    """Generate default recording log path for symbol on day."""
    if day is None:
        day = dt.date.today()
    return f"logs/queue-{day.isoformat()}-{symbol}.jsonl"


class Recorder:
    """Appends market observations and queue metrics to a JSONL log file."""

    def __init__(self, path_for: Callable[[str], str] = default_path):
        self.path_for = path_for

    def record(
        self,
        symbol: str,
        book: Book,
        queue: Queue | None,
        state: str,
        metrics: dict,
        source: str,
    ) -> None:
        p = Path(self.path_for(symbol))
        p.parent.mkdir(parents=True, exist_ok=True)

        iso_str = dt.datetime.fromtimestamp(book.ts).isoformat()
        row = {
            "ts": book.ts,
            "iso": iso_str,
            "source_ts": book.source_ts,
            "source": source,
            "bids": [[l.price, l.qty, l.orders] for l in book.bids],
            "asks": [[l.price, l.qty, l.orders] for l in book.asks],
            "queue": (
                {
                    "side": queue.side.name.lower(),
                    "qty": queue.qty,
                    "orders": queue.orders,
                    "price": queue.price,
                }
                if queue is not None
                else None
            ),
            "state": state,
            "metrics": metrics,
        }
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
