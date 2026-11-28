"""Q4: full-depth MarketSheet book + Lightstreamer protocol (second server, MARKETSHEET_ADAPTER).

Pure parsing/merge; no Qt. Lightstreamer subscription wiring uses the same
injectable client_factory/subscription_factory pattern as BrokerStreamFeed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MARKETSHEET_ADAPTER = "MARKETSHEET_ADAPTER"
MARKETSHEET_TOPIC = "marketsheet"
MARKETSHEET_DETAILS_BUY_TOPIC = "marketsheet-details-buy"
MARKETSHEET_DETAILS_SELL_TOPIC = "marketsheet-details-sell"
MARKETSHEET_AGGREGATE_SCHEMA = ["buy-count", "sell-count", "buy-volume", "sell-volume"]
MARKETSHEET_DETAILS_SCHEMA = ["meta"]

CMD_ADD = "add"
CMD_UPD = "upd"
CMD_DEL = "del"


@dataclass(frozen=True)
class SheetOp:
    cmd: str
    amount: float | None = None
    price: float | None = None
    volume: float | None = None


@dataclass(frozen=True)
class SheetEntry:
    price: float
    volume: float = 0.0
    amount: float = 0.0
    extra: dict | None = None


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def deserialize_ls_message(msg) -> list[SheetOp]:
    """Port of live `deserializeLSMessage`. `$` segments; `cmd:rest`; `|` records;
    add/upd -> `a p v`; del -> `p`. Malformed records skipped."""
    if not msg or not isinstance(msg, str):
        return []
    ops: list[SheetOp] = []
    for segment in msg.split("$"):
        if not segment:
            continue
        if ":" not in segment:
            continue
        cmd, rest = segment.split(":", 1)
        cmd = cmd.strip()
        for record in rest.split("|"):
            record = record.strip()
            if not record:
                continue
            if cmd == CMD_DEL:
                ops.append(SheetOp(cmd=cmd, price=_num(record.split(" ")[0])))
                continue
            parts = record.split(" ")
            if len(parts) < 3:
                continue
            ops.append(SheetOp(cmd=cmd, amount=_num(parts[0]), price=_num(parts[1]), volume=_num(parts[2])))
    return ops


def parse_aggregate(fields: dict) -> dict:
    return {
        "buy_count": int(_num(fields.get("buy-count"))),
        "sell_count": int(_num(fields.get("sell-count"))),
        "buy_volume": int(_num(fields.get("buy-volume"))),
        "sell_volume": int(_num(fields.get("sell-volume"))),
    }


def market_sheet_all_url(ms_url: str, isin: str) -> str:
    return ms_url.rstrip("/") + "/MarketSheet/all/" + isin


def market_sheet_sum_url(ms_url: str, isin: str) -> str:
    return ms_url.rstrip("/") + "/MarketSheet/sum/" + isin


def _entry_from_rest(raw: dict) -> SheetEntry:
    price = _num(raw.get("price"))
    volume = _num(raw.get("volume", raw.get("qty", raw.get("quantity", 0))))
    amount = _num(raw.get("amount", raw.get("count", raw.get("orders", 0))))
    extra = {k: v for k, v in raw.items() if k not in ("price", "volume", "qty", "quantity", "amount", "count", "orders")}
    return SheetEntry(price=price, volume=volume, amount=amount, extra=extra or None)


class MarketSheetBook:
    """Full-depth book for one ISIN; buy descending, sell ascending."""

    def __init__(self, isin: str = ""):
        self.isin = isin
        self.buy: list[SheetEntry] = []
        self.sell: list[SheetEntry] = []
        self.aggregate: dict | None = None

    def _list(self, side: str) -> list[SheetEntry]:
        return self.buy if side == "buy" else self.sell

    def _sort(self, side: str) -> None:
        lst = self._list(side)
        lst.sort(key=lambda e: e.price, reverse=(side == "buy"))

    def _replace_or_add(self, entry: SheetEntry, side: str) -> None:
        lst = self._list(side)
        for i, e in enumerate(lst):
            if e.price == entry.price:
                lst[i] = entry
                self._sort(side)
                return
        lst.append(entry)
        self._sort(side)

    def _delete(self, price: float, side: str) -> None:
        lst = self._list(side)
        for i, e in enumerate(lst):
            if e.price == price:
                del lst[i]
                return

    def apply_op(self, op: SheetOp, side: str) -> None:
        if op.cmd in (CMD_ADD, CMD_UPD):
            self._replace_or_add(SheetEntry(price=op.price or 0.0, volume=op.volume or 0.0, amount=op.amount or 0.0), side)
        elif op.cmd == CMD_DEL:
            self._delete(op.price or 0.0, side)

    def apply_message(self, msg: str, side: str) -> None:
        for op in deserialize_ls_message(msg):
            self.apply_op(op, side)

    def load_snapshot(self, buy: list[dict] | None, sell: list[dict] | None) -> None:
        """REST snapshot merge (live: find-by-price dedupe then sort)."""
        merged_buy: dict[float, SheetEntry] = {}
        for raw in buy or []:
            e = _entry_from_rest(raw)
            merged_buy[e.price] = e
        merged_sell: dict[float, SheetEntry] = {}
        for raw in sell or []:
            e = _entry_from_rest(raw)
            merged_sell[e.price] = e
        self.buy = sorted(merged_buy.values(), key=lambda e: e.price, reverse=True)
        self.sell = sorted(merged_sell.values(), key=lambda e: e.price)
