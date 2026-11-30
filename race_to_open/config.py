"""Configuration loading and order spec resolution for race-to-open runs."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import json
import os

from broker.auth import load_env
from broker.tse import normalize_symbol, resolve_tse_ticker_cancellable

DEFAULT_ORDER_URL = "https://api-mts.orbis.easytrader.ir/core/api/v2/order"


@dataclass
class RunConfig:
    url: str = DEFAULT_ORDER_URL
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
    in_flight_drain_seconds: float = 5.0
    clock_samples: int = 8
    clock_max_spread_ms: float = 40.0
    lead_compensation: bool = False
    lead_margin_ms: float = 10.0
    lead_max_ms: float = 60.0
    orders_to_place: list[dict] = field(default_factory=list)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, *, now_mode: bool = False) -> "RunConfig":
        if env is None:
            load_env()
            env = os.environ

        safe_rate = float(env.get("SAFE_RATE_PER_SEC", "30"))
        orders_json = env.get("ORDERS_TO_PLACE", "[]")
        try:
            orders = json.loads(orders_json)
        except Exception as e:
            raise SystemExit(f"Error parsing ORDERS_TO_PLACE JSON: {e}")

        return cls(
            url=env.get("URL", DEFAULT_ORDER_URL),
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
            warmup_lead_seconds=5.0 if now_mode else float(env.get("WARMUP_LEAD_SECONDS", "5.0")),
            connector_keepalive_seconds=float(env.get("CONNECTOR_KEEPALIVE_SECONDS", "30.0")),
            token_margin_seconds=float(env.get("TOKEN_MARGIN_SECONDS", "120")),
            token_refresh_lead_seconds=300.0 if now_mode else float(env.get("TOKEN_REFRESH_LEAD_SECONDS", "300")),
            num_accounts=int(env.get("NUM_ACCOUNTS", "1")),
            skip_missed_slots=env.get("SKIP_MISSED_SLOTS", "1") != "0",
            send_end_time=env.get("SEND_END_TIME", "").strip(),
            max_sends=int(env.get("MAX_SENDS", "0")),
            account_stagger_seconds=float(env.get("ACCOUNT_STAGGER_MS", "0")) / 1000.0,
            volume_step=int(env.get("VOLUME_STEP", "0")),
            volume_step_reset=int(env.get("VOLUME_STEP_RESET", "0")),
            auto_clock_sync=env.get("AUTO_CLOCK_SYNC", "1") != "0",
            send_jitter_pct=float(env.get("SEND_JITTER_PCT", "0")),
            ramp_lead_sends=0 if now_mode else int(env.get("RAMP_LEAD_SENDS", "0")),
            in_flight_drain_seconds=float(env.get("IN_FLIGHT_DRAIN_SECONDS", "5.0")),
            clock_samples=int(env.get("CLOCK_SAMPLES", "8")),
            clock_max_spread_ms=float(env.get("CLOCK_MAX_SPREAD_MS", "40.0")),
            lead_compensation=env.get("LEAD_COMPENSATION", "0") in ("1", "true", "True"),
            lead_margin_ms=float(env.get("LEAD_MARGIN_MS", "10.0")),
            lead_max_ms=float(env.get("LEAD_MAX_MS", "60.0")),
            orders_to_place=orders,
        )


def positive_whole(value, field_name: str) -> int:
    try:
        number = Decimal(str(value))
        if number.is_finite() and number > 0 and number == number.to_integral_value():
            return int(number)
    except (InvalidOperation, ValueError):
        pass
    raise ValueError(f"{field_name} must be a positive whole number")


def order_price_intent(order: dict) -> tuple[int, int | None]:
    """Return the authorized side and fixed price; None means explicit daily limit."""
    side = order.get("side", 0)
    if isinstance(side, str):
        side = {"buy": 0, "sell": 1}.get(side.strip().lower())
    if type(side) is not int or side not in (0, 1):
        raise ValueError("side must be Buy or Sell")

    price = order.get("price")
    mode = order.get("price_mode")
    if mode not in (None, "fixed", "daily_limit"):
        raise ValueError("price_mode must be fixed or daily_limit")
    if mode != "fixed" and price in ("max_limit", "min_limit"):
        if price != ("max_limit" if side == 0 else "min_limit"):
            raise ValueError("the selected daily price limit does not match the order side")
        mode = "daily_limit"
    return side, None if mode == "daily_limit" else positive_whole(price, "price")


def _pytse_instrument(symbol: str) -> dict | None:
    """Look up by exact bundled index, then verify the symbol from live metadata."""
    from pytse_client.symbols_data import get_ticker_index
    from pytse_client.ticker.api_extractors import get_instrument_info

    symbol = normalize_symbol(symbol)
    try:
        index = get_ticker_index(symbol)
        if not index:
            return None
        info = get_instrument_info(index)
        if normalize_symbol(info.l_val18_afc) != symbol:
            return None
        band = info.static_threshold or {}
        return {
            "symbolIsin": info.instrument_id,
            "symbolName": info.l_val30,
            "sta_min": band.get("psGelStaMin"),
            "sta_max": band.get("psGelStaMax"),
        }
    except Exception:
        return None


def is_tal_window(target_open_time: str | None) -> bool:
    """True if target_open_time falls within the TAL (Trading At Last) window: 12:44:00 - 13:00:00."""
    if not target_open_time:
        return False
    t = str(target_open_time).strip()
    if "T" in t:
        t = t.split("T")[1]
    if "+" in t:
        t = t.split("+")[0]
    parts = t.split(":")
    if len(parts) < 2:
        return False
    try:
        h = int(parts[0])
        m = int(parts[1])
        s = float(parts[2]) if len(parts) > 2 else 0.0
        sec = h * 3600 + m * 60 + s
        return 45840 <= sec <= 46800
    except (ValueError, TypeError):
        return False


def resolve_orders(orders_list: list[dict], target_open_time: str | None = None) -> list[dict]:
    """Resolve an explicitly authorized order without altering its fixed price."""
    if not isinstance(orders_list, list) or not orders_list:
        raise SystemExit("Error: Add at least one order.")
    result = []
    tal_active = is_tal_window(target_open_time)
    for n, order in enumerate(orders_list, 1):
        try:
            if not isinstance(order, dict):
                raise ValueError("order must be an object")
            side, fixed_price = order_price_intent(order)
            quantity = positive_whole(order.get("quantity"), "quantity")
            resolved = dict(order, side=side, quantity=quantity, price=fixed_price)
            symbol = resolved.get("symbol")
            if symbol:
                if not isinstance(symbol, str) or not normalize_symbol(symbol):
                    raise ValueError("ticker symbol is invalid")
                info = resolve_tse_ticker_cancellable(symbol) or _pytse_instrument(symbol)
                if not info or not info.get("symbolIsin") or not info.get("symbolName"):
                    raise ValueError(f"Cannot verify symbol {symbol} details from TSE")

                # Handle TAL (Trading At Last) window auto-conversion
                in_tal = tal_active or is_tal_window(order.get("target_open_time")) or info.get("is_tal", False)
                if in_tal and info["symbolIsin"].endswith("0001") and info.get("closing_price"):
                    tal_isin = info["symbolIsin"][:-4] + "0003"
                    closing_p = info["closing_price"]
                    info = dict(info, symbolIsin=tal_isin, sta_min=closing_p, sta_max=closing_p, is_tal=True)
                    if fixed_price is None:
                        resolved["price"] = int(closing_p)

                if resolved.get("symbolIsin") not in (None, "", info["symbolIsin"]):
                    # If target is TAL session and saved isin was the base 0001, allow adaptation
                    if in_tal and resolved.get("symbolIsin") == info["symbolIsin"][:-4] + "0001":
                        pass
                    else:
                        raise ValueError(f"Saved ISIN does not match the current TSE instrument for {symbol}")
                resolved.update(symbolIsin=info["symbolIsin"], symbolName=info["symbolName"])
                try:
                    minimum = positive_whole(info.get("sta_min"), "floor")
                    maximum = positive_whole(info.get("sta_max"), "ceiling")
                    if minimum > maximum:
                        raise ValueError()
                except ValueError:
                    raise ValueError(f"Cannot determine daily price limits for {symbol}") from None
                if fixed_price is None:
                    resolved["price"] = maximum if side == 0 else minimum
                elif in_tal and info.get("is_tal") and fixed_price != minimum:
                    # In TAL, the price must be the closing price
                    resolved["price"] = minimum
                elif not minimum <= fixed_price <= maximum:
                    raise ValueError(
                        f"Fixed price {fixed_price} for {symbol} is outside today's valid range "
                        f"[{minimum}, {maximum}]; change the price or explicitly select a daily limit"
                    )
            else:
                if fixed_price is None:
                    raise ValueError("a ticker symbol is required for a daily price limit")
                if not resolved.get("symbolIsin") or not resolved.get("symbolName"):
                    raise ValueError("a ticker symbol or both symbolIsin and symbolName are required")
            print(f"[order] {resolved['symbolName']} ({resolved['symbolIsin']}) | Price: {resolved['price']}")
            result.append(resolved)
        except ValueError as exc:
            raise SystemExit(f"Error: Order {n}: {exc}.") from None
    return result
