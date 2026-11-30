"""CLI entrypoint for race-to-open order submission."""
import argparse
import asyncio
from datetime import datetime
from functools import partial
from pathlib import Path
import time

import aiohttp

from broker.auth import get_valid_token
from broker.clock import get_clock_offset, mts_base_from_order_url
from broker.orders import build_headers
from race_to_open.config import RunConfig, resolve_orders
from race_to_open.runner import (
    MIN_DISPATCH_GAP_SECONDS,
    OpeningStateError,
    log_run_meta,
    opening_run_lock,
    opening_state_path,
    persist_opening_run,
    read_unresolved_opening_run,
    reconcile_opening_run,
    run_open_window,
    run_open_window_batch_create,
    warm_up_connections,
)
from race_to_open.scheduling import (
    first_slot,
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


def resolve_opening_schedule(config: RunConfig) -> tuple[float, float, float | None]:
    ramp, target = resolve_run_epochs(
        config.ramp_start_time, config.target_open_time,
        lead_sends=config.ramp_lead_sends, base_rate=config.base_rate_per_sec,
    )
    if ramp > target:
        raise ValueError("Ramp start time must be before target open time.")
    end = None
    if config.send_end_time:
        end = parse_time_today(config.send_end_time, datetime.fromtimestamp(target)).timestamp()
        if end <= target:
            raise ValueError("SEND_END_TIME must be after TARGET_OPEN_TIME.")
    return ramp, target, end


async def main(argv: list[str] | None = None, *, state_path: Path | None = None) -> None:
    parser = argparse.ArgumentParser(description="Paced EasyTrader opening-window order submission")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--now",
        action="store_true",
        help="Submit live orders after warm-up instead of waiting for the configured target.",
    )
    action.add_argument(
        "--reconcile",
        action="store_true",
        help="Clear an unresolved opening run only after reviewing its orders in every configured broker account.",
    )
    parser.add_argument("--confirmed-target-epoch", type=float, help=argparse.SUPPRESS)
    parser.add_argument(
        "--batch-create",
        action="store_true",
        help="F2 fast path: stage drafts, fire one core/api/order/batchCreate per account at target.",
    )
    args = parser.parse_args(argv)
    if args.confirmed_target_epoch is not None and (args.now or args.reconcile):
        parser.error("--confirmed-target-epoch is only for scheduled runs")
    state_path = state_path if state_path is not None else opening_state_path()
    try:
        if args.reconcile:
            cleared = reconcile_opening_run(state_path)
            print("Opening run marked reconciled." if cleared else "No unresolved opening run.")
            return
        with opening_run_lock(state_path):
            if read_unresolved_opening_run(state_path) is not None:
                raise OpeningStateError(
                    f"Unresolved opening run: {state_path}. Reconcile its broker orders before rerunning; "
                    "use --reconcile only after reviewing them."
                )
            await _run_live(args.now, state_path, args.confirmed_target_epoch, batch_create=args.batch_create)
            state_path.unlink(missing_ok=True)
    except (OpeningStateError, OSError, ValueError) as exc:
        raise SystemExit(f"Error: {exc}") from None


async def _run_live(now_mode: bool, state_path: Path, confirmed_target: float | None, batch_create: bool = False) -> None:
    cfg = RunConfig.from_env(now_mode=now_mode)
    if cfg.num_accounts < 1:
        raise SystemExit("Error: Configure at least one account.")

    clock_offset = 0.0
    clock_source = "local"
    clock_rtt = None
    clock_samples = None
    clock_best_rtt_ms = None
    clock_spread_ms = None
    lead_seconds = 0.0
    if now_mode:
        horizon_epoch = time.time()
    else:
        ramp_epoch, target_epoch, cfg.send_end_epoch = resolve_opening_schedule(cfg)
        if confirmed_target is not None and confirmed_target != target_epoch:
            raise ValueError("The scheduled target changed; confirm the opening run again.")
        horizon_epoch = target_epoch

    order_specs = [
        dict(o, target_open_time=o.get("target_open_time") or cfg.target_open_time)
        for o in cfg.orders_to_place
    ]
    orders = resolve_orders(order_specs) if now_mode else None
    tokens = await acquire_tokens(cfg, horizon_epoch)
    if not now_mode:
        refresh_epoch = ramp_epoch - cfg.warmup_lead_seconds - cfg.token_refresh_lead_seconds
        if refresh_epoch > time.time():
            print(f"Waiting until token re-check (~{cfg.token_refresh_lead_seconds:.0f}s before warm-up)...")
            sleep_until(refresh_epoch)
        tokens = await acquire_tokens(cfg, horizon_epoch)

    if orders is None:
        target_midnight = datetime.fromtimestamp(horizon_epoch).replace(
            hour=0, minute=0, second=0, microsecond=0,
        ).timestamp()
        if target_midnight > time.time():
            sleep_until(target_midnight)
        order_specs = [
            dict(o, target_open_time=o.get("target_open_time") or cfg.target_open_time)
            for o in cfg.orders_to_place
        ]
        orders = resolve_orders(order_specs)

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
        if now_mode:
            print("--now mode submits live orders after warm-up.")
            warmup_budget = 2.0
        else:
            warmup_epoch = ramp_epoch - cfg.warmup_lead_seconds
            if warmup_epoch > time.time():
                print(f"Waiting until warm-up time (~{cfg.warmup_lead_seconds:.1f}s before ramp start)...")
                sleep_until(warmup_epoch)

            warmup_budget = min(2.0, max(0.0, max(ramp_epoch, target_epoch) - time.time()))

        if warmup_budget > 0:
            print("Warming up connections...")
            try:
                await asyncio.wait_for(
                    warm_up_connections(session, headers_list, cfg.url), timeout=warmup_budget,
                )
            except TimeoutError:
                print("[warmup] Deadline reached; warm connection not confirmed.")

        if not now_mode and cfg.auto_clock_sync:
            now = time.time()
            sync_budget = min(max(1.0, cfg.warmup_lead_seconds - 1.0), max(0.0, max(ramp_epoch, target_epoch) - now - 0.2))
            if sync_budget > 0.1:
                try:
                    sync_res = await get_clock_offset(
                        session,
                        cfg.url,
                        base_url=mts_base_from_order_url(cfg.url),
                        token=headers_list[0].get("authorization") if headers_list else None,
                        sample_count=cfg.clock_samples,
                        max_spread_seconds=cfg.clock_max_spread_ms / 1000.0,
                        timeout=sync_budget,
                    )
                    measured_offset, clock_rtt, clk_src = sync_res[:3]
                    clock_samples = getattr(sync_res, "samples", None)
                    clock_best_rtt_ms = getattr(sync_res, "best_rtt_ms", None)
                    clock_spread_ms = getattr(sync_res, "spread_ms", None)
                    if clk_src.startswith(("ntp:", "server-time:")):
                        clock_source = clk_src
                        clock_offset = measured_offset
                        order_path_rtt = clock_rtt if clk_src.startswith("server-time:") else None
                        comp_target, lead_seconds = first_slot(
                            target_epoch,
                            clock_offset=clock_offset,
                            best_rtt=order_path_rtt,
                            margin=cfg.lead_margin_ms / 1000.0,
                            lead_max=cfg.lead_max_ms / 1000.0,
                            enabled=cfg.lead_compensation,
                        )
                        ramp_epoch -= clock_offset + lead_seconds
                        target_epoch = comp_target
                        if cfg.send_end_epoch is not None:
                            cfg.send_end_epoch -= clock_offset
                        print(f"[clock] Sync via {clock_source}: offset={clock_offset*1000:+.1f}ms, "
                              f"rtt={clock_rtt*1000:.1f}ms")
                        if lead_seconds > 0:
                            print(f"[clock] Lead compensation: {lead_seconds*1000:+.1f}ms before server open")
                    else:
                        clock_source = "http-date"
                        print("[clock] HTTP Date too coarse for dispatch; using unadjusted local clock.")
                except Exception as e:
                    print(f"[clock] Sync skipped ({e}); using unadjusted local clock.")
            else:
                print("[clock] Sync skipped (insufficient time before ramp); using unadjusted local clock.")

        if now_mode:
            ramp_epoch = target_epoch = time.time()

        print(
            f"Arming {cfg.num_accounts} account(s) with a shared "
            f"{MIN_DISPATCH_GAP_SECONDS * 1000:.0f} ms minimum dispatch gap."
        )
        try:
            log_run_meta(
                ramp_epoch,
                target_epoch,
                cfg,
                clock_offset=clock_offset,
                clock_source=clock_source,
                clock_rtt=clock_rtt,
                clock_samples=clock_samples,
                clock_best_rtt_ms=clock_best_rtt_ms,
                clock_spread_ms=clock_spread_ms,
                lead_ms=round(lead_seconds * 1000.0, 1),
            )
        except Exception as e:
            print(f"log_run_meta failed (non-fatal): {e}")
        if batch_create:
            # F2 fast path; fallback remains the concurrent path on failure.
            persist_opening_run(state_path, cfg, orders, None if now_mode else horizon_epoch)
            try:
                _, results = await run_open_window_batch_create(
                    session, target_epoch, orders, headers_list, config=cfg,
                )
            except Exception as e:
                print(f"[batch-create] failed ({e}); falling back to concurrent send.")
                _, accepted_counts = await run_open_window(
                    session, ramp_epoch, target_epoch, orders, headers_list, config=cfg, raise_on_uncertain=True,
                    clock_offset=clock_offset,
                )
            else:
                accepted_counts = [1 if r["verdict"] == "accepted" else 0 for r in results]
                for r in results:
                    if r["verdict"] != "accepted":
                        print(f"[batch-create] account #{r['account']}: {r['verdict']} {r['data']!r}")
                # F2 fallback: concurrent N-parallel send when batch produced no accepted orders.
                if not any(accepted_counts):
                    print("[batch-create] no accepted batch results; falling back to concurrent send.")
                    _, accepted_counts = await run_open_window(
                        session, ramp_epoch, target_epoch, orders, headers_list, config=cfg, raise_on_uncertain=True,
                        clock_offset=clock_offset,
                    )
        else:
            _, accepted_counts = await run_open_window(
                session, ramp_epoch, target_epoch, orders, headers_list, config=cfg, raise_on_uncertain=True,
                before_first_dispatch=partial(persist_opening_run, state_path, cfg, orders,
                                              None if now_mode else horizon_epoch),
                clock_offset=clock_offset,
            )

        print("Done.")
        for idx, count in enumerate(accepted_counts):
            print(f"Account #{idx+1}: accepted {count}/{cfg.order_cap} cap.")


def run_cli(argv: list[str] | None = None) -> None:
    ensure_utf8_stdio()
    asyncio.run(main(argv))
