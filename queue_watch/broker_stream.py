"""Broker Lightstreamer push stream feed for real-time 5-level book and symbol limits."""
import asyncio
from dataclasses import dataclass
import time
from typing import Any, Callable

from queue_watch.feed import FeedError
from queue_watch.models import Book, Limits, OrderPlace, WatchKey
from queue_watch.order_events import ORDER_STREAM_ADAPTER, ORDER_STREAM_SCHEMA, ORDER_STREAM_TOPIC, OrderEvent, parse_order_event
from queue_watch.parsers import parse_stream_book, parse_stream_limits

BOOK_FIELDS = ["timestamp"] + [
    f"{side}-{what}-{n}"
    for n in range(1, 6)
    for side in ("buy", "sell")
    for what in ("price", "volume", "order-count")
]

SYMBOL_FIELDS = [
    "min-daily-price",
    "max-daily-price",
    "state-code",
    "min-dealable-price",
    "min-valid-buy-volume",
    "max-valid-buy-volume",
    "min-valid-sell-volume",
    "max-valid-sell-volume",
    "last-trade-price",
    "prev-closing-price",
    "trade-date2",
]


try:
    import lightstreamer.client.ls_python_client_haxe as _haxe
    _haxe.com_lightstreamer_internal__Constants_Constants_Fields_.TLCP_VERSION = "TLCP-2.1.0"
    _haxe.com_lightstreamer_internal__Constants_Constants_Fields_.FULL_TLCP_VERSION = "TLCP-2.1.0.lightstreamer.com"
    _haxe.com_lightstreamer_internal__Constants_Constants_Fields_.LS_LIB_NAME = "javascript_client"
    _haxe.com_lightstreamer_internal__Constants_Constants_Fields_.LS_LIB_VERSION = "8.0.0"
    _haxe.com_lightstreamer_internal__Constants_Constants_Fields_.LS_CID = "mgQkwtwdysogQz2BJ4Ji kOj2Bg"
except Exception:
    pass


@dataclass
class StreamAuth:
    server_url: str = "https://ls.easytrader.ir/"
    adapter_set: str = "lsadapter-conf"
    user: str = ""
    password: str = ""
    cookie: str | None = None


class _SubListener:
    def __init__(
        self,
        isin: str,
        schema_fields: list[str],
        cache: dict[str, str],
        on_update: Callable[[str, str], None],
        kind: str = "book",
    ):
        self.isin = isin
        self.schema_fields = schema_fields
        self.cache = cache
        self.on_update = on_update
        self.kind = kind

    def onItemUpdate(self, update: Any) -> None:
        changed = False
        for f in self.schema_fields:
            has_changed = True
            if hasattr(update, "isValueChanged"):
                try:
                    has_changed = update.isValueChanged(f)
                except Exception:
                    has_changed = True
            if has_changed:
                try:
                    val = update.getValue(f)
                except Exception:
                    val = None
                if val is not None:
                    self.cache[f] = str(val)
                    changed = True
        if changed:
            self.on_update(self.isin, self.kind)


class _ClientStatusListener:
    def __init__(self, on_status_change: Callable[[str], None]):
        self.on_status_change = on_status_change

    def onStatusChange(self, status: str) -> None:
        self.on_status_change(status)


class BrokerStreamFeed:
    """Lightstreamer client managing bestlimit and symbol subscriptions."""

    def __init__(
        self,
        auth: StreamAuth,
        isins: list[str],
        client_factory: Any = None,
        subscription_factory: Any = None,
        clock: Callable[[], float] = time.time,
        stale_after_s: float = 5.0,
    ):
        self.auth = auth
        self.isins = list(isins)
        self.clock = clock
        self.stale_after_s = float(stale_after_s)

        self._book_fields: dict[str, dict[str, str]] = {isin: {} for isin in self.isins}
        self._symbol_fields: dict[str, dict[str, str]] = {isin: {} for isin in self.isins}
        # Separate freshness timestamps per feed kind: a symbol update must
        # not refresh a stalled book's staleness clock (FEED-3).
        self._book_ts: dict[str, float] = {}
        self._symbol_ts: dict[str, float] = {}
        self._last_update_overall: float | None = None
        self._status: str = "DISCONNECTED"

        if client_factory:
            self.client = client_factory(auth.server_url, auth.adapter_set)
        else:
            from lightstreamer.client import LightstreamerClient
            self.client = LightstreamerClient(auth.server_url, auth.adapter_set)

        if hasattr(self.client, "connectionDetails"):
            if auth.user:
                self.client.connectionDetails.setUser(auth.user)
            if auth.password:
                self.client.connectionDetails.setPassword(auth.password)

        if auth.cookie and hasattr(self.client, "addCookies"):
            try:
                from http.cookies import SimpleCookie
                sc = SimpleCookie()
                sc.load(auth.cookie)
                self.client.addCookies(auth.server_url, sc)
            except Exception:
                pass

        if subscription_factory:
            sub_cls = subscription_factory
        else:
            from lightstreamer.client import Subscription
            sub_cls = Subscription

        self.client.addListener(_ClientStatusListener(self._on_status_change))
        self._subscription_cls = sub_cls
        self._order_event_listeners: list[Callable[[OrderEvent], None]] = []
        self._order_stream_subs: list[Any] = []
        self._orderplace: dict[str, OrderPlace] = {}
        self._orderplace_subs: dict[str, Any] = {}
        self._orderplace_listeners: list[Callable[[OrderPlace], None]] = []

        # Create two subscriptions per ISIN
        for isin in self.isins:
            book_sub = sub_cls("MERGE", [f"bestlimit:{isin}"], BOOK_FIELDS)
            book_sub.setDataAdapter("BESTLIMIT_ADAPTER")
            book_sub.setRequestedSnapshot("yes")
            book_sub.addListener(
                _SubListener(isin, BOOK_FIELDS, self._book_fields[isin], self._record_update, "book")
            )
            self.client.subscribe(book_sub)

            sym_sub = sub_cls("MERGE", [f"symbol:{isin}"], SYMBOL_FIELDS)
            sym_sub.setDataAdapter("RLC_ADAPTER")
            sym_sub.setRequestedSnapshot("yes")
            sym_sub.addListener(
                _SubListener(isin, SYMBOL_FIELDS, self._symbol_fields[isin], self._record_update, "symbol")
            )
            self.client.subscribe(sym_sub)

    def add_order_event_listener(self, callback: Callable[[OrderEvent], None]) -> None:
        self._order_event_listeners.append(callback)

    def subscribe_order_stream(self, items: list[str] | None = None) -> None:
        """SLE_ADAPTER 'order' topic; order events dispatched to listeners."""
        sub_items = list(items) if items else [""]
        sub = self._subscription_cls("MERGE", sub_items, list(ORDER_STREAM_SCHEMA))
        sub.setDataAdapter(ORDER_STREAM_ADAPTER)
        try:
            sub.topic = ORDER_STREAM_TOPIC
        except Exception:
            pass
        try:
            sub.setRequestedSnapshot("no")
        except Exception:
            pass

        def _on_update(update: Any) -> None:
            vals: dict[str, str] = {}
            for f in ORDER_STREAM_SCHEMA:
                try:
                    v = update.getValue(f)
                except Exception:
                    v = None
                if v is not None:
                    vals[f] = str(v)
            ev = parse_order_event(vals, ts=self.clock())
            if ev is not None:
                for cb in self._order_event_listeners:
                    cb(ev)

        class _OrderListener:
            def onItemUpdate(self, update: Any) -> None:
                _on_update(update)

        sub.addListener(_OrderListener())
        self.client.subscribe(sub)
        self._order_stream_subs.append(sub)

    def add_orderplace_listener(self, callback: Callable[[OrderPlace], None]) -> None:
        self._orderplace_listeners.append(callback)

    def order_place(self, order_id: str) -> OrderPlace | None:
        return self._orderplace.get(order_id)

    def track_order_place(self, order_id: str, isin: str = "") -> None:
        """Subscribe SLE_ADAPTER orderplace for order_id; re-track replaces."""
        if order_id in self._orderplace_subs:
            try:
                self.client.unsubscribe(self._orderplace_subs[order_id])
            except Exception:
                pass
        sub = self._subscription_cls("MERGE", [order_id], list(ORDERPLACE_SCHEMA))
        sub.setDataAdapter(ORDERPLACE_ADAPTER)
        try:
            sub.topic = ORDERPLACE_TOPIC
        except Exception:
            pass
        try:
            sub.setRequestedSnapshot("no")
        except Exception:
            pass

        def _on_update(update: Any) -> None:
            vals: dict[str, str] = {}
            for f in ORDERPLACE_SCHEMA:
                try:
                    v = update.getValue(f)
                except Exception:
                    v = None
                if v is not None:
                    vals[f] = str(v)
            try:
                inst = getattr(update, "inst", order_id) or order_id
            except Exception:
                inst = order_id
            op_isin = vals.get("isin", isin)
            try:
                volume_ahead = int(float(vals.get("volume-ahead", "0") or 0))
            except (TypeError, ValueError):
                volume_ahead = 0
            try:
                order_place = int(float(vals.get("placement", "0") or 0))
            except (TypeError, ValueError):
                order_place = 0
            op = OrderPlace(isin=op_isin, order_id=str(inst), volume_ahead=volume_ahead, order_place=order_place)
            self._orderplace[str(inst)] = op
            for cb in self._orderplace_listeners:
                cb(op)

        class _OrderPlaceListener:
            def onItemUpdate(self, update: Any) -> None:
                _on_update(update)

        sub.addListener(_OrderPlaceListener())
        self.client.subscribe(sub)
        self._orderplace_subs[order_id] = sub

    def untrack_order_place(self, order_id: str) -> None:
        sub = self._orderplace_subs.pop(order_id, None)
        if sub is not None:
            try:
                self.client.unsubscribe(sub)
            except Exception:
                pass
        self._orderplace.pop(order_id, None)

    def _record_update(self, isin: str, kind: str) -> None:
        now = self.clock()
        if kind == "book":
            self._book_ts[isin] = now
        else:
            self._symbol_ts[isin] = now
        self._last_update_overall = now

    def _on_status_change(self, status: str) -> None:
        self._status = status

    async def start(self) -> None:
        self.client.connect()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            st = self.client.getStatus() if hasattr(self.client, "getStatus") else self._status
            if st in ("CONNECTED:WS-STREAMING", "CONNECTED:HTTP-STREAMING"):
                return
            await asyncio.sleep(0.05)

    async def stop(self) -> None:
        self.client.disconnect()

    def book(self, key: WatchKey) -> Book:
        fields = self._book_fields.get(key.isin)
        if not fields:
            raise FeedError("no book yet")
        last_ts = self._book_ts.get(key.isin)
        if last_ts is None or (self.clock() - last_ts > self.stale_after_s):
            raise FeedError("stream stale")
        try:
            return parse_stream_book(fields, self.clock())
        except ValueError as e:
            raise FeedError(f"incomplete: {e}")

    def limits(self, key: WatchKey) -> Limits:
        # Do not serve cached limits from a disconnected or stale stream
        # (FEED-4); require a live, fresh connection first.
        if not self.healthy():
            raise FeedError("stream not healthy")
        last_ts = self._symbol_ts.get(key.isin)
        if last_ts is None or (self.clock() - last_ts > self.stale_after_s):
            raise FeedError("stream limits stale")
        fields = self._symbol_fields.get(key.isin)
        if not fields:
            raise FeedError("no limits yet")
        lim = parse_stream_limits(fields)
        if lim is None:
            raise FeedError("incomplete limits")
        return lim

    def healthy(self) -> bool:
        st = self.client.getStatus() if hasattr(self.client, "getStatus") else self._status
        connected = st in ("CONNECTED:WS-STREAMING", "CONNECTED:HTTP-STREAMING")
        fresh = (
            self._last_update_overall is not None
            and (self.clock() - self._last_update_overall <= self.stale_after_s)
        )
        return connected and fresh

ORDERPLACE_ADAPTER = "SLE_ADAPTER"
ORDERPLACE_TOPIC = "orderplace"
ORDERPLACE_SCHEMA = ["isin", "volume-ahead", "placement"]
# verified live field map tr$2: placement->orderPlace, volume-ahead->volumeAhead, isin->isin
