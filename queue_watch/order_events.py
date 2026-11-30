"""Q3: SLE_ADAPTER 'order' real-time order event stream.

Verified live EasyTrader:
- subscription adapter SLE_ADAPTER, topic `order`, schema ["timestamp","meta"]
- meta = JSON string; type stripped of leading '$'
- message types: OrderResult, OrderError, OrderElimination, Trade,
  SupervisorTrade, TradeCancellation, OrderEvent
- order-CRUD (separate from message type): Add=0001, Update=0002, Delete=0003
No Qt/lightstreamer imports here; pure parsing (queue_watch stays headless).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

ORDER_STREAM_ADAPTER = "SLE_ADAPTER"
ORDER_STREAM_TOPIC = "order"
ORDER_STREAM_SCHEMA = ["timestamp", "meta"]

ORDER_STREAM_ADD = "0001"
ORDER_STREAM_UPDATE = "0002"
ORDER_STREAM_DELETE = "0003"

ORDER_EVENT_MESSAGE_TYPES = (
    "OrderResult",
    "OrderError",
    "OrderElimination",
    "Trade",
    "SupervisorTrade",
    "TradeCancellation",
    "OrderEvent",
)

_CRUD = {ORDER_STREAM_ADD, ORDER_STREAM_UPDATE, ORDER_STREAM_DELETE}
_CRUD_ALIASES = {"Add": ORDER_STREAM_ADD, "Update": ORDER_STREAM_UPDATE, "Delete": ORDER_STREAM_DELETE}


@dataclass(frozen=True)
class OrderEvent:
    type: str | None            # e.g. OrderResult/Trade/... or stream CRUD 0001/0002/0003; None if unparseable
    fields: dict = field(default_factory=dict)  # full parsed meta
    ts: float = 0.0             # local receipt time
    source_ts: float | None = None  # broker timestamp seconds when parseable
    raw_meta: str | dict | None = None

    @property
    def crud(self) -> str | None:
        if self.type in _CRUD:
            return self.type
        return _CRUD_ALIASES.get(self.type)

    @property
    def order_id(self):
        return self.fields.get("id") or self.fields.get("orderId") or self.fields.get("order_id")


def _parse_source_ts(value) -> float | None:
    if value is None:
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    # broker emits epoch ms (verified); accept seconds passthrough
    if n > 1e11:
        return n / 1000.0
    return n


def _parse_meta(meta) -> dict:
    if isinstance(meta, dict):
        return dict(meta)
    if isinstance(meta, str):
        try:
            parsed = json.loads(meta)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def parse_order_event(raw, ts: float = 0.0) -> OrderEvent | None:
    """Parse one Lightstreamer `order` item update into OrderEvent; None if not a dict."""
    if not isinstance(raw, dict):
        return None
    meta = raw.get("meta")
    fields = _parse_meta(meta)
    etype = fields.get("type")
    if isinstance(etype, str):
        etype = etype.lstrip("$") or None
    elif etype is None:
        etype = None
    else:
        etype = str(etype)
    return OrderEvent(
        type=etype,
        fields=fields,
        ts=ts,
        source_ts=_parse_source_ts(raw.get("timestamp")),
        raw_meta=meta if isinstance(meta, (str, dict)) else None,
    )
