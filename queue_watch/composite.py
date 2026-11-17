"""Composite market data feed orchestrating stream, broker REST, and TSETMC polling."""
import asyncio
import inspect
import time
from typing import Any, Callable

from queue_watch.broker_stream import BrokerStreamFeed
from queue_watch.feed import Backoff, BrokerRestFeed, FeedError, LiveFeed
from queue_watch.models import Book, Limits, WatchKey


class CompositeFeed:
    """Three-tier market data feed: push stream -> broker REST -> TSETMC polling."""

    def __init__(
        self,
        stream: BrokerStreamFeed | None,
        rest: BrokerRestFeed | None,
        tsetmc: LiveFeed,
        clock: Callable[[], float] = time.time,
        rest_cooldown_s: float = 30.0,
    ):
        self.stream = stream
        self.rest = rest
        self.tsetmc = tsetmc
        self.clock = clock
        self.rest_cooldown_s = float(rest_cooldown_s)

        self.last_source: str = ""
        self._rest_backoff = Backoff(base=1.0, cap=self.rest_cooldown_s)
        self._rest_cooldown_until: float = 0.0

    @property
    def stream_active(self) -> bool:
        return self.stream is not None and self.stream.healthy()

    @property
    def rest_active(self) -> bool:
        # REST is gated by cooldown/backoff, not by the healthy flag: the flag
        # starts False and would otherwise never let REST bootstrap. After a
        # failure, _rest_cooldown_until holds the feed off; once the cooldown
        # expires it is retried with growing backoff.
        if self.rest is None:
            return False
        return self.clock() >= self._rest_cooldown_until

    def healthy(self) -> bool:
        return (
            self.stream_active
            or (self.rest is not None and self.rest.healthy())
            or (self.tsetmc is not None and self.tsetmc.healthy())
        )

    async def _call(self, fn: Callable, *args: Any, **kwargs: Any) -> Any:
        res = fn(*args, **kwargs)
        if inspect.isawaitable(res):
            return await res
        return res

    async def book(self, key: WatchKey) -> Book:
        last_err: Exception | None = None

        # 1. Stream
        if self.stream_active:
            try:
                b = await self._call(self.stream.book, key)
                self.last_source = "stream"
                return b
            except Exception as e:
                last_err = e

        # 2. Broker REST
        if self.rest_active:
            try:
                b = await self._call(self.rest.book, key)
                self.last_source = "rest"
                self._rest_backoff.reset()
                return b
            except Exception as e:
                last_err = e
                delay = self._rest_backoff.next_delay()
                self._rest_cooldown_until = self.clock() + delay

        # 3. TSETMC polling
        try:
            b = await self._call(self.tsetmc.book, key)
            self.last_source = "tsetmc"
            return b
        except Exception as e:
            last_err = e

        if isinstance(last_err, FeedError):
            raise last_err
        raise FeedError(f"all feeds failed: {last_err}")

    async def limits(self, key: WatchKey) -> Limits:
        exchange_lim: Limits | None = None
        last_err: Exception | None = None

        # 1. TSETMC exchange limits (authoritative price bands / state)
        try:
            exchange_lim = await self._call(self.tsetmc.limits, key)
        except Exception as e:
            last_err = e

        # 2. Broker stream limits — consulted before REST per the binding plan
        # when exchange limits are unavailable, provided the stream is live.
        if exchange_lim is None and self.stream is not None and self.stream_active:
            try:
                exchange_lim = await self._call(self.stream.limits, key)
            except Exception as e:
                last_err = e

        # 3. Broker REST limits
        if exchange_lim is None and self.rest_active:
            try:
                exchange_lim = await self._call(self.rest.limits, key)
            except Exception as e:
                last_err = e

        if exchange_lim is None:
            if isinstance(last_err, FeedError):
                raise last_err
            raise FeedError(f"failed to obtain limits: {last_err}")

        # Secondary: merge broker order/volume maxima over exchange bands.
        broker_lim: Limits | None = None
        if self.stream is not None and self.stream_active:
            try:
                broker_lim = await self._call(self.stream.limits, key)
            except Exception:
                broker_lim = None

        if broker_lim is None and self.rest_active:
            try:
                broker_lim = await self._call(self.rest.limits, key)
            except Exception:
                broker_lim = None

        if broker_lim is not None:
            return Limits(
                price_min=exchange_lim.price_min,
                price_max=exchange_lim.price_max,
                state=exchange_lim.state,
                order_min=broker_lim.order_min if broker_lim.order_min is not None else exchange_lim.order_min,
                order_max=broker_lim.order_max if broker_lim.order_max is not None else exchange_lim.order_max,
                max_buy_volume=broker_lim.max_buy_volume,
                max_sell_volume=broker_lim.max_sell_volume,
            )

        return exchange_lim
