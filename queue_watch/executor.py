"""Order plan, budget tracking and chunk execution for queue watch."""
import asyncio
from dataclasses import dataclass
from typing import Any, Callable

from broker.orders import ACCEPT_ID_FIELDS, classify_response, send_order
from queue_watch.models import Limits
from queue_watch.sizing import split_quantity


@dataclass
class OrderPlan:
    symbol_isin: str
    symbol_name: str
    side: int  # 0 = buy, 1 = sell
    price: float
    chunks: list[int]
    account: int


def trade_price(action: str, limits: Limits) -> float:
    """Return execution price taking the tighter of exchange and broker limits."""
    if action == "sell":
        floor = limits.order_min if limits.order_min is not None else limits.price_min
        return float(max(limits.price_min, floor))
    elif action == "buy":
        ceiling = limits.order_max if limits.order_max is not None else limits.price_max
        return float(min(limits.price_max, ceiling))
    raise ValueError(f"unknown action: {action!r}")


def build_plan(
    action: str,
    limits: Limits,
    isin: str,
    name: str,
    total: int,
    max_order: int,
    account: int,
) -> OrderPlan:
    """Build an OrderPlan for the given action and instrument."""
    if action == "sell":
        side = 1
    elif action == "buy":
        side = 0
    else:
        raise ValueError(f"unknown action: {action!r}")
    price = trade_price(action, limits)
    chunks = split_quantity(total, max_order)
    return OrderPlan(
        symbol_isin=isin,
        symbol_name=name,
        side=side,
        price=price,
        chunks=chunks,
        account=account,
    )


class OrderBudget:
    """Tracks shares committed across chunk orders."""

    def __init__(self, total: int):
        self.total = int(total)
        self._committed = 0

    def reserve(self, qty: int) -> bool:
        if self._committed + qty > self.total:
            return False
        self._committed += qty
        return True

    def release(self, qty: int) -> None:
        self._committed = max(0, self._committed - qty)

    @property
    def committed(self) -> int:
        return self._committed


@dataclass
class ChunkResult:
    qty: int
    classification: str
    status: int | None
    data: Any
    order_id: str | None = None


async def execute_plan(
    session: Any,
    plan: OrderPlan,
    headers: dict,
    budget: OrderBudget,
    dry_run: bool,
    sender: Callable = send_order,
    gap_s: float = 0.0,
    sleep: Callable = asyncio.sleep,
) -> list[ChunkResult]:
    """Reserve budget and send chunk orders concurrently with gap_s pacing."""
    results: list[ChunkResult | None] = [None] * len(plan.chunks)
    to_send: list[tuple[int, int]] = []

    for i, chunk in enumerate(plan.chunks):
        if not budget.reserve(chunk):
            results[i] = ChunkResult(
                qty=chunk,
                classification="budget_blocked",
                status=None,
                data="budget exceeded",
                order_id=None,
            )
        else:
            to_send.append((i, chunk))

    if dry_run:
        for i, chunk in to_send:
            results[i] = ChunkResult(
                qty=chunk,
                classification="dry_run",
                status=None,
                data="dry-run",
                order_id=None,
            )
        return [r for r in results if r is not None]

    async def _send_chunk(idx: int, qty: int) -> tuple[int, ChunkResult]:
        order_spec = {
            "price": plan.price,
            "quantity": qty,
            "side": plan.side,
            "symbolIsin": plan.symbol_isin,
            "symbolName": plan.symbol_name,
        }
        label = f"qw#{plan.account}-chunk{idx + 1}"
        try:
            status, data = await sender(session, order_spec, headers, label=label)
        except Exception as e:
            status, data = None, str(e)

        cls = classify_response(status, data)
        order_id = None
        if cls == "accepted" and isinstance(data, dict):
            for field in ACCEPT_ID_FIELDS:
                val = data.get(field)
                if val:
                    order_id = str(val)
                    break

        if cls in ("not_yet_open", "real_failure"):
            budget.release(qty)

        return idx, ChunkResult(
            qty=qty,
            classification=cls,
            status=status,
            data=data,
            order_id=order_id,
        )

    tasks = []
    for task_idx, (idx, qty) in enumerate(to_send):
        if task_idx > 0 and gap_s > 0:
            await sleep(gap_s)
        tasks.append(asyncio.create_task(_send_chunk(idx, qty)))

    if tasks:
        chunk_results = await asyncio.gather(*tasks)
        for idx, res in chunk_results:
            results[idx] = res

    return [r for r in results if r is not None]
