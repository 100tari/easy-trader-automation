"""Shared order construction, sending and response classification.

Extracted from 4-concurrent-test.py so other tools (e.g. queue watch) can
reuse the exact same payload shape, headers and classification rules.
"""
import json
import os
import re
import time
from datetime import datetime

import aiohttp

from broker.ratelimit import is_rate_limited

ORDER_URL_DEFAULT = "https://api-mts.orbis.easytrader.ir/core/api/v2/order"


def order_url():
    return os.environ.get("URL", ORDER_URL_DEFAULT)


def format_create_datetime(epoch):
    """Same output as strftime("%-m/%-d/%Y, %-I:%M:%S %p") but portable: the
    "%-" no-padding flag is glibc-only (raises on Windows) and %p follows the
    locale."""
    dt = datetime.fromtimestamp(epoch)
    hour12 = dt.hour % 12 or 12
    meridiem = "PM" if dt.hour >= 12 else "AM"
    return f"{dt.month}/{dt.day}/{dt.year}, {hour12}:{dt.minute:02d}:{dt.second:02d} {meridiem}"


def format_validity_date(epoch=None):
    """Formats validityDate timestamp for broker API (ISO-like string)."""
    t = time.time() if epoch is None else epoch
    # EasyTrader expects wall-clock ISO string without trailing Z
    return datetime.fromtimestamp(t).strftime("%Y-%m-%dT%H:%M:%S")


def make_order_payload(order_spec):
    now_str = format_create_datetime(time.time())
    payload = {
        "price": order_spec["price"],
        "quantity": order_spec["quantity"],
        "side": order_spec.get("side", 0),
        "validityType": order_spec.get("validityType", 0),
        "createDateTime": now_str,
        "symbolIsin": order_spec["symbolIsin"],
        "symbolName": order_spec["symbolName"],
        "orderModelType": 1,
        "orderFrom": ORDER_FROM_DESKTOP,
    }
    if "validityDate" in order_spec and order_spec["validityDate"]:
        payload["validityDate"] = order_spec["validityDate"]
    return payload


def _safe_log(message: str) -> None:
    """print() that cannot raise on console encoding failures.

    Windows gives piped stdout the ANSI code page (e.g. cp1252), which cannot
    encode the Persian text in broker responses. A UnicodeEncodeError here
    must never mask the HTTP verdict send_order already received, so fall
    back to an ASCII-escaped rendering (encodable on every console).
    """
    try:
        print(message)
    except UnicodeEncodeError:
        print(message.encode("ascii", "backslashreplace").decode("ascii"))


async def send_order(session, order_spec, headers, label="", url=None):
    t0 = time.perf_counter()
    try:
        payload = {"order": make_order_payload(order_spec)}
        async with session.post(url or order_url(), json=payload, headers=headers) as resp:
            try:
                data = await resp.json()
            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                # Broker didn't send valid JSON (plain text, HTML error page,
                # etc.) — fall back to raw text so classify_response can
                # still see and match against the real body instead of an
                # exception message.
                data = await resp.text()
            elapsed = time.perf_counter() - t0
            _safe_log(f"[{label}] t+{elapsed*1000:.1f}ms HTTP {resp.status} -> {data}")
            return resp.status, data
    except Exception as e:
        _safe_log(f"[{label}] ERROR: {e}")
        return None, str(e)


ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")
_CODE_PREFIX = re.compile(r"^\s*(\d{4,6}):")

# CONFIRMED 2026-08-03 (see logs/run-2026-08-03.jsonl): every attempt sent
# outside the valid submission window returns HTTP 200 with a body shaped
# like {"isSuccessful": false, "id": "", "message": "<this>", "omsError": null}.
# That run spanned 21:11-21:56 local time (well outside trading hours) and
# got this exact message on all 209/209 attempts, which is consistent with
# it being the broker's generic "not a valid time to submit this order"
# response rather than a hard/permanent rejection — so it's classified as
# not_yet_open, not real_failure. Note the zero-width non-joiner (U+200C)
# between "می" and "باشد" — an earlier version of this string was missing
# it and never matched anything as a result.
NOT_YET_OPEN_MARKERS = (
    "محدوده زمانی سفارش معتبر نمی\u200cباشد",
    "محدوده زمانی سفارش معتبر نمیباشد",
    "وضعیت گروه اجازه فعالیت نمی\u200cدهد",
    "وضعیت گروه اجازه فعالیت نمیدهد",
    "groupstatenotallowerror",
    "ساعت مجاز ثبت سفارش",
    "ساعت مجاز معاملات مرحله پایانی",
)

# Confirmed hard-rejection messages (bad price tick, rate interval, etc.)
REAL_FAILURE_MARKERS = (
    "قیمت خارج از محدوده مجاز",
    "ارسال سفارش با فاصله کمتراز",
    "priceisnotinrangeerror",
    "orderintervalerror",
    "حداقل سفارش خرید",
    "حداقل ارزش سفارش",
)


def order_response_id(data):
    """Return the first truthy broker ID, even on a rejected response."""
    if isinstance(data, dict):
        for field in ACCEPT_ID_FIELDS:
            value = data.get(field)
            if value:
                return value
    return None


def _oms_error_entries(data):
    errors = data.get("omsError")
    if isinstance(errors, list):
        yield from (error for error in errors if isinstance(error, dict))


def order_error_codes(data) -> tuple[int, ...]:
    if not isinstance(data, dict):
        return ()
    codes = set()
    for error in _oms_error_entries(data):
        code = str(error.get("code", ""))
        if re.fullmatch(r"[0-9]{4,6}", code):
            codes.add(int(code))
    message = data.get("message")
    if isinstance(message, str) and (match := _CODE_PREFIX.match(message)):
        codes.add(int(match[1]))
    return tuple(sorted(codes))


def classify_response(status, data):
    """Returns "accepted" | "not_yet_open" | "real_failure" | "rate_limited" | "unknown" | "network_error".

    - "network_error": no HTTP response at all (exception in send_order,
      e.g. connection refused/timeout). Categorically different from the
      buckets below — the broker never got to render a verdict.
    - "accepted": broker confirmed the order. Checked via isSuccessful is
      True (the confirmed schema field) with a defensive fallback onto a
      truthy id/orderId/order_id ONLY when isSuccessful is not explicitly False.
      An explicit isSuccessful=False is never accepted, even if the broker
      attaches a tracking ID to the error payload.
    - "not_yet_open" / "real_failure": matched against confirmed marker
      text (see comments above). Anything else falls to "unknown" rather
      than being guessed at, since guessing wrong here has previously
      caused the breaker to fire on the wrong thing.
    """
    if status is None:
        return "network_error"

    # F6: broker rate limiting (HTTP 429 or 1000-orders/hour message).
    if is_rate_limited(status, data):
        return "rate_limited"

    if 200 <= status < 300 and isinstance(data, dict):
        if data.get("isSuccessful") is True:
            return "accepted"
        if data.get("isSuccessful") is not False and order_response_id(data) is not None:
            return "accepted"

    # IMPORTANT: don't build this via str(data) when data is a dict. str()
    # on a dict/list calls repr() on each nested string, and Python's
    # repr() escapes non-printable Unicode (e.g. the zero-width non-joiner,
    # U+200C, which is common in ordinary Persian text) as the literal
    # 6-character sequence \u200c instead of leaving the real character in
    # place. That silently breaks substring matching against exactly the
    # kind of text these markers need to match. Pull the actual string
    # fields out directly instead.
    if isinstance(data, dict):
        parts = [str(v) for v in data.values() if isinstance(v, (str, int, float))]
        for error in _oms_error_entries(data):
            parts.extend(str(v) for v in error.values() if isinstance(v, (str, int, float)))
        text = " ".join(parts).lower()
    else:
        text = str(data).lower() if data is not None else ""
    if any(marker.lower() in text for marker in REAL_FAILURE_MARKERS):
        return "real_failure"
    if any(marker.lower() in text for marker in NOT_YET_OPEN_MARKERS):
        return "not_yet_open"
    return "unknown"


def build_headers(token):
    return {
        "authorization": token if token.lower().startswith("bearer ") else f"Bearer {token}",
        "content-type": "application/json",
        "accept": "application/json, text/plain, */*",
        "accept-language": "fa",
        "referer": "https://d.easytrader.ir/",
        "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
    }

# ---------------------------------------------------------------------------
# F5: pre-flight buying-power + min-order-value checks (GET easy/api/money)
# ---------------------------------------------------------------------------

# Verified live 2026-11-28 response fields; amounts integer RIAL (unit note parked).
MONEY_URL_PATH = "/easy/api/money"
MONEY_T_SELECTIONS = {"T0": "buyPowerT0", "T1": "buyPowerT1", "T2": "buyPowerT2"}


class BuyingPowerError(Exception):
    """Pre-flight buying-power / min-order-value check failed."""


def order_cost_rial(order_spec) -> int:
    """price * quantity for one order; missing fields count as 0."""
    try:
        price = order_spec.get("price") or 0
        quantity = order_spec.get("quantity") or 0
        return int(price) * int(quantity)
    except (TypeError, ValueError):
        return 0


async def get_money(session, headers, base_url="https://api-mts.orbis.easytrader.ir", timeout=4.0):
    """GET easy/api/money -> buying-power snapshot (buyPowerT0/T1/T2, t0/t1/t2, ...)."""
    url = base_url.rstrip("/") + MONEY_URL_PATH
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                raise OSError(f"easy/api/money returned HTTP {resp.status}")
            data = await resp.json()
    except OSError:
        raise
    except Exception as e:
        raise OSError(f"easy/api/money request failed: {e}") from e
    if not isinstance(data, dict):
        raise OSError(f"easy/api/money returned non-object body: {data!r}")
    return data


def check_buying_power(
    money,
    orders,
    t="T2",
    buffer_pct=0.0,
    min_order_value_rial=0,
    side_buy=0,
):
    """Raise BuyingPowerError unless buy orders fit buyPower{t}.

    - Only buy-side orders (side == side_buy, default 0=Buy) require buying power.
    - Sum(price*quantity) * (1 + buffer_pct) <= buyPower{t}.
    - Optional per-order min-order-value floor (broker 8006; exact source parked).
    - `money` from get_money(); amounts RIAL (unit parked).
    """
    field = MONEY_T_SELECTIONS[t.upper() if isinstance(t, str) else "T2"]
    buy_orders = [o for o in orders if (o.get("side", side_buy) == side_buy)]

    if min_order_value_rial > 0:
        for o in buy_orders:
            cost = order_cost_rial(o)
            if 0 < cost < min_order_value_rial:
                raise BuyingPowerError(
                    f"order value {cost} < minimum {min_order_value_rial} RIAL "
                    f"for {o.get('symbolIsin') or o.get('symbolName') or '?'}"
                )

    required = sum(order_cost_rial(o) for o in buy_orders)
    if required == 0:
        return
    required_with_buffer = int(required * (1.0 + float(buffer_pct)))
    raw = money.get(field) if isinstance(money, dict) else None
    try:
        available = int(raw)
    except (TypeError, ValueError):
        raise BuyingPowerError(f"missing/invalid {field} in money snapshot: {raw!r}") from None
    if available < required_with_buffer:
        raise BuyingPowerError(
            f"insufficient {field}: available={available} required={required_with_buffer} "
            f"(base={required}, buffer_pct={buffer_pct})"
        )

# ---------------------------------------------------------------------------
# F4: order lifecycle — modify / cancel / batch-cancel / panic cancel
# ---------------------------------------------------------------------------

ORDER_FROM_DESKTOP = 34  # orderFrom=OrbisDesktop (verified live); supervisor/system differ
CORE_API_DEFAULT = "https://api-mts.orbis.easytrader.ir/core/api"

_OPEN_ORDER_STATES_EXCLUDED = {"cancel", "canceled", "cancelled", "done", "executed", "rejected"}


def _classify_http(status, data):
    return classify_response(status, data)


async def update_order(session, modify_order, headers, base_url=CORE_API_DEFAULT, timeout=4.0):
    """PUT core/api/v2/order body {"modifyOrder": {...}} (price/quantity/validity edit).

    Queue-position semantics are broker-side (parked P5); returns (status, data, verdict).
    """
    body = dict(modify_order)
    body.setdefault("orderFrom", ORDER_FROM_DESKTOP)
    url = base_url.rstrip("/") + "/v2/order"
    try:
        async with session.put(url, json={"modifyOrder": body}, headers=headers, timeout=timeout) as resp:
            try:
                data = await resp.json()
            except Exception:
                data = await resp.text()
            status = resp.status
    except Exception as e:
        _safe_log(f"[update_order] ERROR: {e}")
        return None, str(e), "network_error"
    verdict = _classify_http(status, data)
    return status, data, verdict


async def cancel_order(session, order_id, headers, order_from=ORDER_FROM_DESKTOP, base_url=CORE_API_DEFAULT, timeout=4.0):
    """DELETE core/api/v2/delete-order body {"orderId": ..., "orderFrom": ...}."""
    if order_id is None or order_id == "":
        raise ValueError("order_id required")
    url = base_url.rstrip("/") + "/v2/delete-order"
    payload = {"orderId": order_id, "orderFrom": order_from}
    try:
        async with session.delete(url, json=payload, headers=headers, timeout=timeout) as resp:
            try:
                data = await resp.json()
            except Exception:
                data = await resp.text()
            status = resp.status
    except Exception as e:
        _safe_log(f"[cancel_order] ERROR: {e}")
        return None, str(e), "network_error"
    return status, data, _classify_http(status, data)


async def batch_cancel_orders(session, order_ids, headers, order_from=ORDER_FROM_DESKTOP, base_url=CORE_API_DEFAULT, timeout=4.0, payload_format="ids"):
    """POST core/api/order/batchDelete. Body shape parked (P6); default bare id list.

    payload_format="ids": [id,...]; "objects": [{"orderId":..., "orderFrom":...},...]
    Empty input short-circuits with no HTTP call.
    """
    ids = [i for i in order_ids if i]
    if not ids:
        return None, None, "unknown"
    if payload_format == "objects":
        body = [{"orderId": i, "orderFrom": order_from} for i in ids]
    else:
        body = ids
    url = base_url.rstrip("/") + "/order/batchDelete"
    try:
        async with session.post(url, json=body, headers=headers, timeout=timeout) as resp:
            try:
                data = await resp.json()
            except Exception:
                data = await resp.text()
            status = resp.status
    except Exception as e:
        _safe_log(f"[batch_cancel_orders] ERROR: {e}")
        return None, str(e), "network_error"
    return status, data, _classify_http(status, data)


async def list_open_orders(session, headers, base_url=CORE_API_DEFAULT, timeout=4.0):
    """GET core/api/order -> list of open order dicts (orders=[], algoSuffixCharacters)."""
    url = base_url.rstrip("/") + "/order"
    async with session.get(url, headers=headers, timeout=timeout) as resp:
        data = await resp.json()
    orders = data.get("orders") if isinstance(data, dict) else None
    return list(orders or [])


# F4 alias
batch_cancel = batch_cancel_orders


async def panic_cancel(session, headers, base_url=CORE_API_DEFAULT, timeout=4.0):
    """Emergency cancel-all: list open orders and cancel each individually.

    Returns {"attempted": N, "ok": bool, "results": [...]}. Best-effort; no raise.
    (Uses per-order cancel_order; batch_cancel_orders is available for bulk.)
    """
    results = []
    try:
        open_orders = await list_open_orders(session, headers, base_url=base_url, timeout=timeout)
    except Exception as e:
        return {"attempted": 0, "ok": False, "results": [], "error": str(e)}

    targets = []
    for o in open_orders:
        oid = o.get("id") or o.get("orderId") or o.get("order_id")
        if not oid:
            continue
        state = str(o.get("orderState") or o.get("state") or "").lower()
        if state in _OPEN_ORDER_STATES_EXCLUDED:
            continue
        targets.append((oid, o.get("orderFrom", ORDER_FROM_DESKTOP)))

    for oid, order_from in targets:
        try:
            status, data, verdict = await cancel_order(
                session, oid, headers, order_from=order_from, base_url=base_url, timeout=timeout
            )
            results.append({"orderId": oid, "status": status, "verdict": verdict})
        except Exception as e:
            results.append({"orderId": oid, "status": None, "verdict": "network_error", "error": str(e)})

    ok = bool(targets) and all(r["verdict"] in ("accepted", "unknown") for r in results)
    return {"attempted": len(targets), "ok": ok if targets else True, "results": results}

# ---------------------------------------------------------------------------
# F3: order slicing / auto-splitting (verified live split fn bt$2)
# ---------------------------------------------------------------------------

MAX_ORDERS_AFTER_DIVIDE = 1000  # live const MaxOrdersAfterDivide=1e3
BUY_SIDE = 0
SELL_SIDE = 1


def split_quantity(total, per_ticket_cap):
    """Split `total` into chunks of at most `per_ticket_cap`. Verified live algorithm:

    if !cap or cap<=0 or total<=cap -> [total]
    else n=ceil(total/cap); [cap]*(n-1) + [total-(n-1)*cap]
    """
    total = int(total)
    if per_ticket_cap is None:
        return [total]
    cap = int(per_ticket_cap)
    if cap <= 0 or total <= cap:
        return [total]
    n = -(-total // cap)  # ceil
    if n - 1 > MAX_ORDERS_AFTER_DIVIDE or n > MAX_ORDERS_AFTER_DIVIDE:
        raise ValueError(
            f"split would produce {n} chunks > MaxOrdersAfterDivide={MAX_ORDERS_AFTER_DIVIDE}"
        )
    chunks = [cap] * (n - 1)
    chunks.append(total - (n - 1) * cap)
    return chunks


async def create_order_with_splitting(
    session,
    order_spec,
    headers,
    per_ticket_cap=None,
    max_valid_buy_volume=None,
    max_valid_sell_volume=None,
    url=None,
    label="split",
):
    """Send one order sliced into per-ticket-cap chunks; returns list of send results.

    Cap precedence: explicit per_ticket_cap wins; else stream limit for side
    (buy->max_valid_buy_volume, sell->max_valid_sell_volume); else single order.
    Each child keeps all fields except quantity; chunks sent sequentially.
    """
    spec = dict(order_spec)
    total = int(spec.get("quantity") or 0)
    if per_ticket_cap is None:
        side = spec.get("side", BUY_SIDE)
        per_ticket_cap = max_valid_sell_volume if side == SELL_SIDE else max_valid_buy_volume
    chunks = split_quantity(total, per_ticket_cap)
    results = []
    for idx, chunk in enumerate(chunks):
        child = dict(spec, quantity=chunk)
        results.append(await send_order(session, child, headers, label=f"{label}#{idx+1}/{len(chunks)}", url=url))
    return results

# ---------------------------------------------------------------------------
# Q2: REST order-place query (MS queue placement)
# ---------------------------------------------------------------------------

MS_API_DEFAULT = "https://api-mts.orbis.easytrader.ir/ms/api"


async def get_order_places(session, order_ids, headers, action_type="get", ms_url=MS_API_DEFAULT, timeout=4.0):
    """GET ms/api/MarketSheet/order-place?actionType=get|push, header order-id: id1,id2.

    Returns orderPlaces list; empty on no ids / 404 Invalid OrderId / non-200 / errors.
    """
    ids = [str(i) for i in order_ids if i]
    if not ids:
        return []
    hdrs = dict(headers or {})
    hdrs["order-id"] = ",".join(ids)
    url = ms_url.rstrip("/") + "/MarketSheet/order-place?actionType=" + str(action_type)
    try:
        async with session.get(url, headers=hdrs, timeout=timeout) as resp:
            if resp.status != 200:
                return []
            data = await resp.json()
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    places = data.get("orderPlaces")
    return list(places) if isinstance(places, list) else []

cancel_all_open = panic_cancel
