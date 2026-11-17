"""Market data feeds: public TSETMC polling, broker REST, and historical replay."""
import asyncio
import datetime as dt
import json
import time
from typing import Any, Callable, Protocol

import aiohttp

from broker.orders import build_headers
from queue_watch.models import Book, Limits, WatchKey
from queue_watch.parsers import (
    group_history,
    parse_rest_book,
    parse_rest_limits,
    parse_tsetmc_book,
    parse_tsetmc_limits,
)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


class FeedError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Backoff:
    """Exponential backoff with cap and reset."""

    def __init__(self, base: float = 1.0, cap: float = 30.0):
        self.base = float(base)
        self.cap = float(cap)
        self._current = self.base
        self._first = True

    def next_delay(self) -> float:
        if self._first:
            self._first = False
            return self._current
        self._current = min(self.cap, self._current * 2.0)
        return self._current

    def reset(self) -> None:
        self._current = self.base
        self._first = True


class Feed(Protocol):
    async def book(self, key: WatchKey) -> Book: ...
    async def limits(self, key: WatchKey) -> Limits: ...
    def healthy(self) -> bool: ...


async def _get_json(
    session: Any,
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    json_body: Any = None,
) -> Any:
    kw: dict[str, Any] = {}
    if headers is not None:
        kw["headers"] = headers
    if json_body is not None:
        kw["json"] = json_body

    try:
        async with session.request(method, url, **kw) as resp:
            text = await resp.text()
            if resp.status != 200:
                raise FeedError(f"HTTP {resp.status}: {text[:100]}", status=resp.status)
            if not text or not text.strip():
                raise FeedError("empty body", status=resp.status)
            try:
                return json.loads(text)
            except Exception as e:
                raise FeedError(f"invalid JSON: {e}", status=resp.status)
    except FeedError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise FeedError(f"network error: {e}")
    except Exception as e:
        raise FeedError(f"request error: {e}")


class LiveFeed:
    """TSETMC public polling feed."""

    def __init__(self, session: Any, clock: Callable[[], float] = time.time):
        self.session = session
        self.clock = clock
        self._healthy = False

    def healthy(self) -> bool:
        return self._healthy

    async def book(self, key: WatchKey) -> Book:
        url = f"https://cdn.tsetmc.com/api/BestLimits/{key.ins_code}"
        try:
            payload = await _get_json(self.session, "GET", url, headers=_BROWSER_HEADERS)
            book = parse_tsetmc_book(payload, self.clock())
            self._healthy = True
            return book
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))

    async def limits(self, key: WatchKey) -> Limits:
        url_info = f"https://cdn.tsetmc.com/api/Instrument/GetInstrumentInfo/{key.ins_code}"
        url_closing = f"https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceInfo/{key.ins_code}"
        try:
            info_data = await _get_json(self.session, "GET", url_info, headers=_BROWSER_HEADERS)
            closing_data = await _get_json(self.session, "GET", url_closing, headers=_BROWSER_HEADERS)
            try:
                lim = parse_tsetmc_limits(info_data, closing_data)
            except ValueError as e:
                raise FeedError(f"invalid limits: {e}")
            self._healthy = True
            return lim
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))


class BrokerRestFeed:
    """Authenticated broker REST market data and active orders feed."""

    def __init__(
        self,
        session: Any,
        token_reader: Callable[[int], str],
        account: int = 1,
        clock: Callable[[], float] = time.time,
        base_url: str = "https://api-mts.orbis.easytrader.ir",
    ):
        self.session = session
        self.token_reader = token_reader
        self.account = int(account)
        self.clock = clock
        self.base_url = base_url.rstrip("/")
        self._healthy = False

    def healthy(self) -> bool:
        return self._healthy

    def _get_headers(self, is_post: bool = False) -> dict:
        return self._get_headers_for_account(self.account, is_post)

    async def book(self, key: WatchKey) -> Book:
        url = f"{self.base_url}/ms/api/MarketSheet/all/{key.isin}"
        try:
            headers = self._get_headers(is_post=False)
            payload = await _get_json(self.session, "GET", url, headers=headers)
            b = parse_rest_book(payload, self.clock())
            self._healthy = True
            return b
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))

    async def totals(self, key: WatchKey) -> dict:
        url = f"{self.base_url}/ms/api/MarketSheet/sum/{key.isin}"
        try:
            headers = self._get_headers(is_post=False)
            payload = await _get_json(self.session, "GET", url, headers=headers)
            self._healthy = True
            return {
                "buy_volume": payload.get("buyVolume", 0),
                "buy_orders": payload.get("buyCount", 0),
                "sell_volume": payload.get("sellVolume", 0),
                "sell_orders": payload.get("sellCount", 0),
            }
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))

    async def limits(self, key: WatchKey) -> Limits:
        url = f"{self.base_url}/symbols/api/MarketData/symbol-info-data"
        try:
            headers = self._get_headers(is_post=True)
            payload = await _get_json(self.session, "POST", url, headers=headers, json_body={"isin": key.isin})
            try:
                lim = parse_rest_limits(payload)
            except ValueError as e:
                raise FeedError(f"invalid limits: {e}")
            self._healthy = True
            return lim
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))

    async def orders(self, account: int | None = None) -> list[dict]:
        url = f"{self.base_url}/core/api/order"
        try:
            acc = account if account is not None else self.account
            headers = self._get_headers_for_account(acc, is_post=False)
            payload = await _get_json(self.session, "GET", url, headers=headers)
            self._healthy = True
            return payload.get("orders") or []
        except Exception as e:
            self._healthy = False
            if isinstance(e, FeedError):
                raise
            raise FeedError(str(e))

    def _get_headers_for_account(self, account: int, is_post: bool = False) -> dict:
        tok = self.token_reader(account)
        if not tok or not tok.strip():
            self._healthy = False
            raise FeedError("no token", status=401)
        headers = build_headers(tok)
        if not is_post:
            headers.pop("content-type", None)
        return headers


class ReplayFeed:
    """Historical replay feed that walks a book series and repeats the last book."""

    def __init__(self, series: dict[str, list[Book]], limits: dict[str, Limits]):
        self.series = series
        self._limits = limits
        self._indices: dict[str, int] = {}
        self._now = 0.0

    @property
    def now(self) -> float:
        return self._now

    def healthy(self) -> bool:
        return True

    def exhausted(self, key: WatchKey) -> bool:
        books = self.series.get(key.isin, [])
        return self._indices.get(key.isin, 0) >= len(books)

    async def book(self, key: WatchKey) -> Book:
        books = self.series.get(key.isin, [])
        if not books:
            raise FeedError(f"no replay data for {key.isin}")
        idx = self._indices.get(key.isin, 0)
        if idx < len(books):
            b = books[idx]
            self._indices[key.isin] = idx + 1
        else:
            b = books[-1]
        self._now = b.ts
        return b

    async def limits(self, key: WatchKey) -> Limits:
        if key.isin in self._limits:
            return self._limits[key.isin]
        raise FeedError(f"no limits for {key.isin}")


async def fetch_history(session: Any, ins_code: str, day: dt.date) -> list[Book]:
    """Fetch past day delta book history and reconstruct complete books."""
    yyyymmdd = day.strftime("%Y%m%d")
    url = f"https://cdn.tsetmc.com/api/BestLimits/{ins_code}/{yyyymmdd}"
    data = await _get_json(session, "GET", url, headers=_BROWSER_HEADERS)
    return group_history(data, day)
