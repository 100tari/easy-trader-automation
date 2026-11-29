"""Authenticated Farabixo depth and Queue Watch order execution."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path
import time

from broker.farabi_submit import (
    BROWSER_SUBMIT, Outcome, browser_arguments, open_order_page, status_on_page, submit_on_page,
)
from broker.registry import FARABI_BROKER, get_broker
from queue_watch.config import resolved_quantity
from queue_watch.executor import build_plan
from queue_watch.feed import FeedError
from queue_watch.models import Book, Level, Limits, WatchKey, classify_state
from queue_watch.sizing import effective_max_order


def parse_snapshot(data: dict, key: WatchKey, now: float) -> tuple[Book, Limits]:
    if not isinstance(data, dict) or data.get("isin") != key.isin:
        raise ValueError("Farabixo returned the wrong instrument.")
    low, high, maximum = (data.get(k) for k in (
        "lowerPriceThreshold", "upperPriceThreshold", "maximumOrderQuantity",
    ))
    if not all(type(v) is int and v > 0 for v in (low, high, maximum)) or low >= high:
        raise ValueError("Farabixo trading limits are unavailable.")
    rows = data.get("bidAsk")
    if not isinstance(rows, list):
        raise ValueError("Farabixo depth is unavailable.")
    sides = []
    for side in ("bid", "ask"):
        levels = []
        for row in rows:
            values = [row.get(side + field) for field in ("Price", "Quantity", "Number")] if isinstance(row, dict) else []
            if len(values) != 3 or not all(type(v) is int and v >= 0 for v in values):
                raise ValueError("Farabixo depth is malformed.")
            if values[0] and values[1]:
                levels.append(Level(*values))
        sides.append(tuple(sorted(levels, key=lambda level: level.price, reverse=side == "bid")))
    state = data.get("instrumentStateCode")
    if not isinstance(state, str):
        raise ValueError("Farabixo instrument state is unavailable.")
    return Book(now, *sides), Limits(low, high, state, low, high, maximum, maximum)


class FarabiWatchBroker:
    def __init__(self, root: Path, data_account: int):
        self.root = root
        self.data_account = data_account
        self._stack = AsyncExitStack()
        self._pages = {}
        self._lock = asyncio.Lock()
        self._books = {}
        self._healthy = False

    async def close(self):
        await self._stack.aclose()

    def healthy(self) -> bool:
        return self._healthy

    async def _page(self, account: int):
        if account not in self._pages:
            self._pages[account] = await self._stack.enter_async_context(open_order_page(account, self.root))
        return self._pages[account]

    async def _snapshot_on_page(self, page, key: WatchKey):
        reply = await page.evaluate(BROWSER_SUBMIT, {
            **browser_arguments({}), "action": "snapshot", "isin": key.isin,
        })
        return parse_snapshot(reply.get("snapshot") if isinstance(reply, dict) else None, key, time.time())

    async def _snapshot(self, key: WatchKey) -> tuple[Book, Limits]:
        from playwright.async_api import Error

        async with self._lock:
            cached = self._books.get(key)
            if cached is not None and time.time() - cached[0].ts < 0.25:
                return cached
            try:
                snapshot = await self._snapshot_on_page(await self._page(self.data_account), key)
            except (Error, OSError, ValueError) as e:
                self._healthy = False
                raise FeedError("Farabixo depth or saved session is unavailable") from e
            self._healthy = True
            self._books[key] = snapshot
            return snapshot

    async def book(self, key: WatchKey) -> Book:
        return (await self._snapshot(key))[0]

    async def limits(self, key: WatchKey) -> Limits:
        return (await self._snapshot(key))[1]

    async def trade(self, watch, limits, now, settings, emit):
        from playwright.async_api import Error

        def report(event, payload):
            return emit(event, watch.id, watch.symbol, payload, time.time())

        try:
            quantity = resolved_quantity(watch)
            if limits is None or classify_state(limits.state) != "trading":
                raise ValueError("exchange_limits_unavailable_or_not_trading")
            if settings.dry_run:
                report("order_result", {"qty": quantity, "classification": "dry_run"})
                return
            async with self._lock:
                page = await self._page(watch.account)
                _, fresh = await self._snapshot_on_page(page, WatchKey(watch.isin, watch.ins_code))
                if classify_state(fresh.state) != "trading":
                    raise ValueError("farabixo_instrument_not_trading")
                maximum = fresh.max_buy_volume if watch.action == "buy" else fresh.max_sell_volume
                if maximum is None:
                    raise ValueError("farabixo_order_limit_unavailable")
                max_chunk = effective_max_order(watch.max_order, maximum)
                if quantity > 20 * max_chunk:
                    raise ValueError("farabixo_watch_requires_more_than_20_chunks")
                plan = build_plan(
                    watch.action,
                    Limits(limits.price_min, limits.price_max, limits.state, fresh.order_min, fresh.order_max),
                    watch.isin, watch.name or watch.symbol, quantity,
                    max_chunk, watch.account,
                )
                if not max(limits.price_min, fresh.price_min) <= plan.price <= min(limits.price_max, fresh.price_max):
                    raise ValueError("farabixo_and_exchange_price_bands_do_not_overlap")
                if not report("order_plan", {"plan": asdict(plan), "dry_run": False, "broker": FARABI_BROKER}):
                    return
                for index, chunk in enumerate(plan.chunks):
                    if index:
                        await asyncio.sleep(max(0.25, settings.chunk_gap_s))
                    payload = get_broker(FARABI_BROKER).preview_payload({
                        "symbolIsin": plan.symbol_isin, "price": plan.price, "side": plan.side, "quantity": chunk,
                    })
                    result = await submit_on_page(page, payload)
                    recorded = report("order_result", {
                        "index": index, "qty": chunk, "classification": str(result.outcome),
                        "status": result.status, "order_id": result.order_id,
                    })
                    if result.order_id:
                        status = await status_on_page(page, result.order_id)
                        report("order_status", {
                            "order_id": result.order_id, "order_state_str": status.order_state,
                            "executed_qty": status.executed_quantity,
                        })
                    if not recorded or result.outcome is not Outcome.ACKNOWLEDGED:
                        return
        except (Error, OSError, ValueError) as e:
            # Avoid exposing browser paths or portal internals in process logs.
            reason = str(e) if isinstance(e, ValueError) else "farabixo_session_unavailable"
            report("trade_blocked", {"reason": reason})
