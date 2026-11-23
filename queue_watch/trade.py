"""Trade planning, chunk execution, and post-order fill reconciliation for a fired watch."""
from dataclasses import asdict
from typing import Any, Callable

from broker.orders import build_headers
from queue_watch.config import GlobalSettings, WatchSettings, resolved_quantity
from queue_watch.executor import OrderBudget, build_plan, execute_plan
from queue_watch.feed import BrokerRestFeed
from queue_watch.models import Limits
from queue_watch.sizing import effective_max_order
from queue_watch.tokens import read_token, token_valid_for


async def execute_watch_trade(
    watch: WatchSettings,
    limits: Limits | None,
    now: float,
    *,
    settings: GlobalSettings,
    session: Any,
    token_reader: Callable[[int], str] | None,
    rest_feed: BrokerRestFeed | None,
    clock: Callable[[], float],
    sleep: Callable[[float], Any],
    emit: Callable[[str, str | None, str | None, dict, float], bool],
) -> None:
    """Validate pre-conditions, execute a chunked order plan, and check fills."""
    if limits is None:
        emit("trade_blocked", watch.id, watch.symbol, {"reason": "limits_unavailable"}, now)
        return

    try:
        total_qty = resolved_quantity(watch)
    except Exception as e:
        emit("trade_blocked", watch.id, watch.symbol, {"reason": f"invalid_quantity: {e}"}, now)
        return

    tok = None
    try:
        tok = token_reader(watch.account) if token_reader else read_token(watch.account)
    except Exception:
        emit(
            "token_warning",
            watch.id,
            watch.symbol,
            {"account": watch.account, "reason": "read_token_exception"},
            now,
        )
        return

    if not token_valid_for(tok, seconds=60.0, now=now):
        emit(
            "token_warning",
            watch.id,
            watch.symbol,
            {"account": watch.account, "reason": "expired_or_too_short"},
            now,
        )
        return

    broker_max = limits.max_sell_volume if watch.action == "sell" else limits.max_buy_volume
    try:
        eff_max = effective_max_order(watch.max_order, broker_max)
    except ValueError as e:
        emit("trade_blocked", watch.id, watch.symbol, {"reason": str(e)}, now)
        return

    try:
        plan = build_plan(
            action=watch.action,
            limits=limits,
            isin=watch.isin,
            name=watch.name or watch.symbol,
            total=total_qty,
            max_order=eff_max,
            account=watch.account,
        )
    except Exception as e:
        emit("trade_blocked", watch.id, watch.symbol, {"reason": str(e)}, now)
        return

    budget = OrderBudget(total_qty)
    emit("order_plan", watch.id, watch.symbol, {"plan": asdict(plan), "dry_run": settings.dry_run}, now)

    headers = build_headers(tok)
    chunk_results = await execute_plan(
        session=session,
        plan=plan,
        headers=headers,
        budget=budget,
        dry_run=settings.dry_run,
        gap_s=settings.chunk_gap_s,
        sleep=sleep,
    )

    for idx, res in enumerate(chunk_results):
        emit(
            "order_result",
            watch.id,
            watch.symbol,
            {
                "index": idx,
                "qty": res.qty,
                "classification": res.classification,
                "status": res.status,
                "order_id": res.order_id,
            },
            clock(),
        )

    if not settings.dry_run and rest_feed is not None:
        await _reconcile_fills(watch, plan, chunk_results, rest_feed, clock, sleep, emit)


async def _reconcile_fills(
    watch: WatchSettings,
    plan,
    chunk_results: list,
    rest_feed: BrokerRestFeed,
    clock: Callable[[], float],
    sleep: Callable[[float], Any],
    emit: Callable[[str, str | None, str | None, dict, float], bool],
) -> None:
    try:
        await sleep(1.0)
        orders = await rest_feed.orders(account=watch.account)
        order_ids = list(dict.fromkeys(c.order_id for c in chunk_results if c.order_id))
        if order_ids:
            for oid in order_ids:
                matching = next(
                    (o for o in orders if str(o.get("id")) == str(oid) or str(o.get("orderId")) == str(oid)),
                    None,
                )
                if matching:
                    emit(
                        "order_status",
                        watch.id,
                        watch.symbol,
                        {
                            "order_id": oid,
                            "executed_qty": matching.get("executedQuantity", 0),
                            "order_state": matching.get("orderState"),
                            "order_state_str": matching.get("orderStateStr", ""),
                        },
                        clock(),
                    )
        else:
            for matching in (
                o for o in orders
                if o.get("symbolIsin") == watch.isin
                and o.get("side") == plan.side
                and o.get("price") == plan.price
            ):
                emit(
                    "order_status",
                    watch.id,
                    watch.symbol,
                    {
                        "order_id": str(matching.get("id", "")),
                        "executed_qty": matching.get("executedQuantity", 0),
                        "order_state": matching.get("orderState"),
                        "order_state_str": matching.get("orderStateStr", ""),
                    },
                    clock(),
                )
    except Exception as e:
        emit("order_status", watch.id, watch.symbol, {"error": str(e)}, clock())
