"""Configuration loading and order spec resolution for race-to-open runs."""
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import os

from broker.auth import load_env
from broker.orders import ORDER_URL_DEFAULT
from broker.registry import DEFAULT_BROKER, get_broker


def load_run_environment() -> Mapping[str, str]:
    load_env()
    return os.environ


def read_order_specs(env: Mapping[str, str]) -> list[dict]:
    try:
        orders = json.loads(env.get("ORDERS_TO_PLACE", "[]"))
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid ORDERS_TO_PLACE JSON: {e}") from None
    if not isinstance(orders, list) or not all(isinstance(order, dict) for order in orders):
        raise ValueError("ORDERS_TO_PLACE must be a JSON array of order objects.")
    return orders


@dataclass
class RunConfig:
    url: str = ORDER_URL_DEFAULT
    ramp_start_time: str = "08:44:57.500"
    target_open_time: str = "08:45:00.000"
    safe_rate_per_sec: float = 30.0
    order_cap: int = 8
    max_consecutive_real_failures: int = 5
    tail_min_seconds: float = 1.0
    base_rate_per_sec: float = 30.0
    peak_rate_per_sec: float = 30.0
    peak_hold_seconds: float = 0.3
    rate_taper_seconds: float = 1.0
    warmup_lead_seconds: float = 5.0
    connector_keepalive_seconds: float = 30.0
    token_margin_seconds: float = 120.0
    token_refresh_lead_seconds: float = 300.0
    num_accounts: int = 1
    skip_missed_slots: bool = True
    send_end_time: str = ""
    send_end_epoch: float | None = None
    max_sends: int = 0
    account_stagger_seconds: float = 0.0
    volume_step: int = 0
    volume_step_reset: int = 0
    auto_clock_sync: bool = True
    send_jitter_pct: float = 0.0
    ramp_lead_sends: int = 0
    orders_to_place: list[dict] = field(default_factory=list)
    broker_id: str = DEFAULT_BROKER

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, broker_id: str | None = None) -> "RunConfig":
        if env is None:
            env = load_run_environment()

        broker = get_broker(broker_id if broker_id is not None else env.get("BROKER"))
        safe_rate = float(env.get("SAFE_RATE_PER_SEC", "30"))

        return cls(
            url=broker.resolve_order_url(env.get("URL")),
            ramp_start_time=env.get("RAMP_START_TIME", "08:44:57.500"),
            target_open_time=env.get("TARGET_OPEN_TIME", "08:45:00.000"),
            safe_rate_per_sec=safe_rate,
            order_cap=int(env.get("ORDER_CAP", "8")),
            max_consecutive_real_failures=int(env.get("MAX_CONSECUTIVE_REAL_FAILURES", "5")),
            tail_min_seconds=float(env.get("TAIL_MIN_SECONDS", "1.0")),
            base_rate_per_sec=float(env.get("BASE_RATE_PER_SEC", str(safe_rate))),
            peak_rate_per_sec=float(env.get("PEAK_RATE_PER_SEC", str(safe_rate))),
            peak_hold_seconds=float(env.get("PEAK_HOLD_SECONDS", "0.3")),
            rate_taper_seconds=float(env.get("RATE_TAPER_SECONDS", "1.0")),
            warmup_lead_seconds=float(env.get("WARMUP_LEAD_SECONDS", "5.0")),
            connector_keepalive_seconds=float(env.get("CONNECTOR_KEEPALIVE_SECONDS", "30.0")),
            token_margin_seconds=float(env.get("TOKEN_MARGIN_SECONDS", "120")),
            token_refresh_lead_seconds=float(env.get("TOKEN_REFRESH_LEAD_SECONDS", "300")),
            num_accounts=int(env.get("NUM_ACCOUNTS", "1")),
            skip_missed_slots=env.get("SKIP_MISSED_SLOTS", "1") != "0",
            send_end_time=env.get("SEND_END_TIME", "").strip(),
            max_sends=int(env.get("MAX_SENDS", "0")),
            account_stagger_seconds=float(env.get("ACCOUNT_STAGGER_MS", "0")) / 1000.0,
            volume_step=int(env.get("VOLUME_STEP", "0")),
            volume_step_reset=int(env.get("VOLUME_STEP_RESET", "0")),
            auto_clock_sync=env.get("AUTO_CLOCK_SYNC", "1") != "0",
            send_jitter_pct=float(env.get("SEND_JITTER_PCT", "0")),
            ramp_lead_sends=int(env.get("RAMP_LEAD_SENDS", "0")),
            orders_to_place=read_order_specs(env),
            broker_id=broker.id,
        )


def _normalize_side(side) -> int:
    if isinstance(side, str):
        low = side.lower()
        if low == "buy":
            return 0
        if low == "sell":
            return 1
    return side


def resolve_orders(orders_list: list[dict]) -> list[dict]:
    """Resolve symbolIsin, symbolName, and price limits for order specs
    that specify a "symbol" without pre-resolved instrument metadata.
    """
    resolved_list = []
    for order in orders_list:
        resolved = dict(order)
        if "symbol" in resolved:
            symbol = resolved["symbol"]
            side = _normalize_side(resolved.get("side", 0))
            resolved["side"] = side

            needs_lookup = (
                "symbolIsin" not in resolved
                or "symbolName" not in resolved
                or "price" not in resolved
                or resolved.get("price") in ("max_limit", "min_limit")
            )

            if not needs_lookup:
                resolved["price"] = int(resolved["price"])
                print(
                    f"[TSE] Using already-resolved details for {symbol} -> "
                    f"{resolved['symbolName']} ({resolved['symbolIsin']}) | Price: {resolved['price']}"
                )
                resolved_list.append(resolved)
                continue

            print(f"[TSE] Resolving details for symbol: {symbol} using pytse-client...")
            try:
                import pytse_client as tse

                ticker = tse.Ticker(symbol)

                if "symbolIsin" not in resolved:
                    if hasattr(ticker, "instrument_id") and ticker.instrument_id:
                        resolved["symbolIsin"] = ticker.instrument_id
                    else:
                        raise ValueError(f"Ticker {symbol} has no valid instrument_id.")

                if "symbolName" not in resolved:
                    resolved["symbolName"] = ticker.title if ticker.title else symbol

                if "price" not in resolved or resolved["price"] in ("max_limit", "min_limit"):
                    resolved["price"] = int(ticker.sta_max) if side == 0 else int(ticker.sta_min)
                else:
                    resolved["price"] = int(resolved["price"])

                print(
                    f"[TSE] Resolved {symbol} -> {resolved['symbolName']} "
                    f"({resolved['symbolIsin']}) | Price: {resolved['price']}"
                )
            except Exception as e:
                raise SystemExit(f"Error: Failed to resolve symbol {symbol} details: {e}")
        else:
            for field_name in ("symbolIsin", "symbolName", "price", "quantity"):
                if field_name not in resolved:
                    raise SystemExit(
                        f"Error: Order spec must contain either 'symbol' or '{field_name}' key."
                    )
            resolved["side"] = _normalize_side(resolved.get("side", 0))
            resolved["price"] = int(resolved["price"])

        resolved_list.append(resolved)
    return resolved_list
