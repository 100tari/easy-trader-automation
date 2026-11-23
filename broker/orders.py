"""Shared order construction, sending and response classification.

Extracted from 4-concurrent-test.py so other tools (e.g. queue watch) can
reuse the exact same payload shape, headers and classification rules.
"""
import json
import os
import time
from datetime import datetime

import aiohttp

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
        "orderFrom": 34,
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
)

# No confirmed hard-rejection (bad price tick, insufficient funds, invalid
# symbol, etc.) message text yet. Deliberately left empty: an unmatched
# failure falls into "unknown" (see classify_response), not real_failure,
# so the circuit breaker can't be tripped by a message we haven't actually
# seen and verified. Populate this once a genuine hard rejection is
# captured during real market hours.
REAL_FAILURE_MARKERS = ()


def classify_response(status, data):
    """Returns "accepted" | "not_yet_open" | "real_failure" | "unknown" | "network_error".

    - "network_error": no HTTP response at all (exception in send_order,
      e.g. connection refused/timeout). Categorically different from the
      buckets below — the broker never got to render a verdict.
    - "accepted": broker confirmed the order. Checked via isSuccessful is
      True (the confirmed schema field) with a defensive fallback onto a
      truthy id/orderId/order_id for endpoints/brokers that signal success
      differently. Truthy, not just "key present" — an empty string id is
      NOT an accept (this exact case caused the 209/209 false-accept bug
      in the 2026-08-03 log).
    - "not_yet_open" / "real_failure": matched against confirmed marker
      text (see comments above). Anything else falls to "unknown" rather
      than being guessed at, since guessing wrong here has previously
      caused the breaker to fire on the wrong thing.
    """
    if status is None:
        return "network_error"

    if 200 <= status < 300 and isinstance(data, dict):
        if data.get("isSuccessful") is True:
            return "accepted"
        if any(data.get(field) for field in ACCEPT_ID_FIELDS):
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
        text = " ".join(str(v) for v in data.values() if isinstance(v, str)).lower()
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
