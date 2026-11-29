"""CLI entrypoint for race-to-open order submission."""
import argparse
import asyncio
from datetime import datetime
import json
import math
import time
from contextlib import aclosing

import aiohttp

from broker.auth import get_valid_token
from broker.clock import get_clock_offset
from broker.orders import build_headers
from broker.registry import BROKERS, FARABI_BROKER, get_broker
from race_to_open.config import RunConfig, load_run_environment, read_order_specs, resolve_orders
from race_to_open.runner import log_run_meta, run_open_window, warm_up_connections
from race_to_open.scheduling import (
    compute_send_interval,
    parse_time_today,
    resolve_run_epochs,
    sleep_until,
    token_covers_run,
    token_required_seconds,
)
from stdio import ensure_utf8_stdio


async def acquire_tokens(config: RunConfig, horizon_epoch: float) -> list[str]:
    tokens = []
    for i in range(1, config.num_accounts + 1):
        required = token_required_seconds(
            horizon_epoch,
            tail_min_s=config.tail_min_seconds,
            token_margin_s=config.token_margin_seconds,
        )
        token = await get_valid_token(i, min_valid_seconds=required)
        if not token:
            raise SystemExit(f"Error: Failed to obtain valid token for Account #{i}")
        tokens.append(token)
    return tokens


async def run_farabi(env, *, scheduled: bool) -> None:
    from broker.farabi_submit import Outcome, Schedule, prepare_orders, submit_batch

    try:
        accounts = int(env.get("BROKER_FARABI_NUM_ACCOUNTS", "1"))
    except ValueError:
        raise SystemExit("Error: BROKER_FARABI_NUM_ACCOUNTS must be a positive integer.") from None
    try:
        payloads = prepare_orders(read_order_specs(env), accounts)
        schedule = None
        if scheduled:
            cfg = RunConfig.from_env(env, broker_id=FARABI_BROKER)
            rates = (cfg.safe_rate_per_sec, cfg.base_rate_per_sec, cfg.peak_rate_per_sec)
            if not all(math.isfinite(rate) and rate > 0 for rate in rates):
                raise ValueError("Farabi schedule requires finite, positive rates.")
            if not math.isfinite(cfg.tail_min_seconds) or cfg.tail_min_seconds <= 0:
                raise ValueError("Farabi schedule requires a finite, positive tail.")
            if cfg.order_cap < len(payloads) or (cfg.max_sends and cfg.max_sends < len(payloads) * accounts):
                raise ValueError("The Farabi batch exceeds ORDER_CAP or MAX_SENDS.")
            # Open on the configured target; unlike the Mofid burst, do not
            # speculatively submit before market open or duplicate draft rows.
            ramp, target = resolve_run_epochs(cfg.ramp_start_time, cfg.target_open_time)
            if ramp > target:
                raise ValueError("Farabi ramp start must not be after target open.")
            end = target + cfg.tail_min_seconds
            if cfg.send_end_time:
                hard_stop = parse_time_today(cfg.send_end_time, datetime.fromtimestamp(target)).timestamp()
                if hard_stop <= target:
                    raise ValueError("Farabi SEND_END_TIME must be after target open.")
                end = min(end, hard_stop)
            schedule = Schedule(ramp, target, end, lambda now: max(
                1.0 / cfg.safe_rate_per_sec,
                compute_send_interval(
                    now, ramp, target, base_rate=cfg.base_rate_per_sec,
                    peak_rate=cfg.peak_rate_per_sec, peak_hold_s=cfg.peak_hold_seconds,
                    rate_taper_s=cfg.rate_taper_seconds,
                ),
            ))
    except ValueError as e:
        raise SystemExit(f"Error: {e}") from None

    print(f"Farabi (Farabixo) — {len(payloads)} order(s) per account, {accounts} account(s)")
    if schedule:
        print(f"Scheduled start: {datetime.fromtimestamp(schedule.target).isoformat(sep=' ')}")
    def report_status(account, order_id, result):
        if result.order_state:
            quantity = f" — {result.executed_quantity} executed" if result.executed_quantity is not None else ""
            print(f"Farabi account #{account}, order {order_id}: {result.order_state}{quantity}")
        else:
            print(f"Farabi account #{account}, order {order_id}: status unavailable; check the portal.")

    failure = None
    async with aclosing(submit_batch(payloads, accounts, schedule=schedule, on_status=report_status)) as results:
        async for account, row, result in results:
            status = f" (HTTP {result.status})" if result.status is not None else ""
            label = f"Farabi account #{account}, order #{row}"
            if result.order_id:
                label += f" [ID {result.order_id}]"
            if result.outcome is Outcome.ACKNOWLEDGED:
                print(f"{label}: acknowledged. Check the portal for its current status.")
                continue
            if result.outcome is Outcome.LOGIN_REQUIRED:
                detail = "not sent; log in to this account in the app."
            elif result.outcome is Outcome.NOT_SENT:
                detail = f"not sent; could not open the session or check the account{status}."
            elif result.outcome is Outcome.REJECTED:
                detail = f"rejected{status}."
            else:
                detail = f"status unknown{status}; check the portal before retrying."
            failure = f"{label}: {detail} Remaining orders were not sent."
            print(failure)
    if failure:
        raise SystemExit(1)


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="EasyTrader High-Precision Trading Automation")
    parser.add_argument("--broker", choices=BROKERS, help="Override BROKER for this run (default: mofid).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--now",
        action="store_true",
        help="Submit immediately without waiting for start time.",
    )
    mode.add_argument("--preview", action="store_true", help="Print request bodies without login or network access.")
    mode.add_argument("--order-status", metavar="ID", help="Read a Farabixo order status without submitting.")
    mode.add_argument("--cancel-order", metavar="ID", help="Request cancellation of a Farabixo order.")
    parser.add_argument("--confirm-cancel", action="store_true", help="Confirm the live cancellation request.")
    parser.add_argument("--account", type=int, default=1, help="Farabi account index for order management (default: 1).")
    args = parser.parse_args(argv)

    env = load_run_environment()
    try:
        broker = get_broker(args.broker if args.broker is not None else env.get("BROKER"))
    except ValueError as e:
        raise SystemExit(f"Error: {e}") from None
    if args.cancel_order is not None:
        if broker.id != FARABI_BROKER or args.account < 1 or not args.confirm_cancel:
            parser.error("--cancel-order requires Farabi, a positive --account, and --confirm-cancel.")
        from broker.farabi_submit import Outcome, cancel_order

        try:
            result = await cancel_order(args.cancel_order, args.account)
        except ValueError as e:
            raise SystemExit(f"Error: {e}") from None
        if result.outcome is Outcome.ACKNOWLEDGED:
            print("Farabixo received the cancellation request. Check order status to confirm cancellation.")
            return
        if result.outcome in (Outcome.NOT_SENT, Outcome.LOGIN_REQUIRED):
            raise SystemExit("Farabi: cancellation not sent. Check the session and whether this order is open.")
        raise SystemExit("Farabi: cancellation status unknown. Check the portal before trying again.")
    if args.confirm_cancel:
        parser.error("--confirm-cancel requires --cancel-order.")
    if args.order_status is not None:
        if broker.id != FARABI_BROKER or args.account < 1:
            parser.error("--order-status requires Farabi and a positive --account.")
        from broker.farabi_submit import lookup_order

        try:
            result = await lookup_order(args.order_status, args.account)
        except ValueError as e:
            raise SystemExit(f"Error: {e}") from None
        if result.order_state is None:
            raise SystemExit("Farabi: order status unavailable. Check the account, session, and order ID.")
        quantity = f" — {result.executed_quantity} executed" if result.executed_quantity is not None else ""
        print(f"Farabi account #{args.account}, order {result.order_id}: {result.order_state}{quantity}")
        return
    if args.preview:
        try:
            payloads = [broker.preview_payload(order) for order in read_order_specs(env)]
        except ValueError as e:
            raise SystemExit(f"Error: {e}") from None
        if not payloads:
            raise SystemExit("Error: Configure at least one order to preview.")
        url = broker.resolve_order_url(env.get("URL"))
        destination = broker.order_url if url == broker.order_url else "(configured Mofid URL)"
        print(f"{broker.name} — offline preview; nothing sent")
        print(f"POST {destination}")
        for payload in payloads:
            print(json.dumps(payload, ensure_ascii=False))
        return
    if broker.id == FARABI_BROKER:
        await run_farabi(env, scheduled=not args.now)
        return
    if not broker.supports_live_orders:
        raise SystemExit(f"Error: {broker.name} live ordering is not verified. Use --preview.")

    try:
        cfg = RunConfig.from_env(env, broker_id=broker.id)
    except ValueError as e:
        raise SystemExit(f"Error: {e}") from None
    print(f"Broker: {broker.name}")
    orders = resolve_orders(cfg.orders_to_place)

    clock_offset = 0.0
    if args.now:
        horizon_epoch = time.time()
    else:
        ramp_epoch, target_epoch = resolve_run_epochs(
            cfg.ramp_start_time,
            cfg.target_open_time,
            lead_sends=cfg.ramp_lead_sends,
            base_rate=cfg.base_rate_per_sec,
        )
        horizon_epoch = target_epoch
        if cfg.send_end_time:
            cfg.send_end_epoch = parse_time_today(
                cfg.send_end_time, datetime.fromtimestamp(target_epoch)
            ).timestamp()
            if cfg.send_end_epoch <= target_epoch:
                raise SystemExit(
                    f"Error: SEND_END_TIME {cfg.send_end_time} is not after "
                    f"TARGET_OPEN_TIME {cfg.target_open_time}."
                )

    tokens = await acquire_tokens(cfg, horizon_epoch)
    if not args.now:
        refresh_epoch = ramp_epoch - cfg.warmup_lead_seconds - cfg.token_refresh_lead_seconds
        if refresh_epoch > time.time():
            print(f"Waiting until token re-check (~{cfg.token_refresh_lead_seconds:.0f}s before warm-up)...")
            sleep_until(refresh_epoch)
        tokens = await acquire_tokens(cfg, horizon_epoch)

    for i, token in enumerate(tokens, 1):
        if not token_covers_run(token, horizon_epoch, tail_min_s=cfg.tail_min_seconds):
            raise SystemExit(
                f"Error: token for Account #{i} expires before the run ends. Log in again and retry."
            )
    headers_list = [build_headers(t) for t in tokens]

    connector = aiohttp.TCPConnector(
        limit_per_host=max(cfg.num_accounts * cfg.order_cap, 10),
        ttl_dns_cache=300,
        keepalive_timeout=cfg.connector_keepalive_seconds,
    )
    async with aiohttp.ClientSession(connector=connector) as session:
        if args.now:
            ramp_epoch = time.time()
            target_epoch = time.time()
            print("Bypassing sleep wait and executing order burst immediately (--now mode)...")
            print("Warming up connections...")
            await warm_up_connections(session, headers_list, cfg.url)
        else:
            if cfg.auto_clock_sync:
                now = time.time()
                warmup_target = ramp_epoch - cfg.warmup_lead_seconds
                max_sync_s = min(2.0, max(0.0, warmup_target - now))
                if max_sync_s > 0.1:
                    try:
                        clock_offset, clk_rtt, clk_src = await asyncio.wait_for(
                            get_clock_offset(session, cfg.url), timeout=max_sync_s
                        )
                        print(f"[clock] Sync via {clk_src}: offset={clock_offset*1000:+.1f}ms, rtt={clk_rtt*1000:.1f}ms")
                        ramp_epoch -= clock_offset
                        target_epoch -= clock_offset
                        if cfg.send_end_epoch:
                            cfg.send_end_epoch -= clock_offset
                    except Exception as e:
                        print(f"[clock] Sync skipped ({e}); using unadjusted local clock.")
                else:
                    print("[clock] Sync skipped (insufficient time before warm-up/ramp); using unadjusted local clock.")

            warmup_epoch = ramp_epoch - cfg.warmup_lead_seconds
            if warmup_epoch > time.time():
                print(f"Waiting until warm-up time (~{cfg.warmup_lead_seconds:.1f}s before ramp start)...")
                sleep_until(warmup_epoch)

            print("Warming up connections...")
            await warm_up_connections(session, headers_list, cfg.url)

            print(f"Waiting until ramp start {cfg.ramp_start_time} (epoch {ramp_epoch:.3f})...")
            sleep_until(ramp_epoch)

        print(
            f"Sending for {cfg.num_accounts} accounts, rate-shaped "
            f"{cfg.base_rate_per_sec}->{cfg.peak_rate_per_sec}/s, "
            "not waiting on responses between sends..."
        )
        try:
            log_run_meta(ramp_epoch, target_epoch, cfg, clock_offset=clock_offset)
        except Exception as e:
            print(f"log_run_meta failed (non-fatal): {e}")
        _, accepted_counts = await run_open_window(
            session, ramp_epoch, target_epoch, orders, headers_list, config=cfg
        )

        print("Done.")
        for idx, count in enumerate(accepted_counts):
            print(f"Account #{idx+1}: accepted {count}/{cfg.order_cap} cap.")


def run_cli(argv: list[str] | None = None) -> None:
    ensure_utf8_stdio()
    asyncio.run(main(argv))
