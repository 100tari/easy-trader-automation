"""Confirmed Farabixo orders from saved Chromium profiles."""
import asyncio
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
import re
import time

from broker.browser import open_login_browser, profile_path
from broker.registry import FARABI_BROKER, get_broker


class Outcome(StrEnum):
    ACKNOWLEDGED = "acknowledged"
    LOGIN_REQUIRED = "login_required"
    NOT_SENT = "not_sent"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Submission:
    outcome: Outcome
    status: int | None = None
    order_id: str | None = None
    order_state: str | None = None
    executed_quantity: int | None = None


@dataclass(frozen=True)
class Schedule:
    start: float
    target: float
    end: float
    interval: Callable[[float], float]
    clock: Callable[[], float] = time.time


def prepare_orders(orders: list[dict], num_accounts: int) -> list[dict]:
    if num_accounts < 1:
        raise ValueError("Farabi requires a positive account count.")
    if not orders:
        raise ValueError("Farabi requires at least one order.")
    if len(orders) * num_accounts > 20:
        raise ValueError("Farabi supports at most 20 total orders per run.")
    broker = get_broker(FARABI_BROKER)
    return [broker.preview_payload(order) for order in orders]


def browser_arguments(payload: dict) -> dict:
    broker = get_broker(FARABI_BROKER)
    return {
        "origin": broker.portal_url.rstrip("/"),
        "storageKey": "oidc.user:https://account.irfarabi.com:farabixo-desktop",
        "migrationUrl": "https://gateway.farabixo.com/api/v2/order/users/migrated",
        "orderUrl": broker.order_url,
        "payload": payload,
    }


# Use the portal's existing OIDC session without returning credentials or
# raw response bodies from the browser. A preflight failure never sends a
# POST, and a failure during/after the POST is never automatically retried.
BROWSER_SUBMIT = """
async ({origin, storageKey, migrationUrl, orderUrl, payload, action = "submit", orderId, deadline, isin}) => {
    if (location.origin !== origin) return {outcome: "login_required"};

    let session;
    try {
        session = JSON.parse(localStorage.getItem(storageKey));
    } catch {
        return {outcome: "login_required"};
    }
    const validSession = () => session && typeof session.access_token === "string"
        && Boolean(session.access_token.trim()) && Number.isFinite(session.expires_at)
        && session.expires_at > Date.now() / 1000 + 8;
    if (!validSession()) return {outcome: "login_required"};

    const headers = {Authorization: `Bearer ${session.access_token}`, Accept: "application/json"};
    const options = {credentials: "omit", redirect: "error", cache: "no-store"};
    if (action === "snapshot") {
        if (!/^[A-Z0-9]{12}$/.test(isin)) return {outcome: "not_sent"};
        try {
            const url = new URL(`/api/v2/stockwatch/${isin}/simple`, orderUrl);
            const response = await fetch(url, {
                ...options, method: "GET", headers, signal: AbortSignal.timeout(3500),
            });
            if (!response.ok) return {outcome: "not_sent", status: response.status};
            const {isin: symbol, lowerPriceThreshold, upperPriceThreshold, maximumOrderQuantity,
                   instrumentStateCode, bidAsk} = await response.json();
            return {snapshot: {isin: symbol, lowerPriceThreshold, upperPriceThreshold,
                               maximumOrderQuantity, instrumentStateCode, bidAsk}};
        } catch {
            return {outcome: "not_sent"};
        }
    }
    let isMigrated;
    try {
        const response = await fetch(migrationUrl, {
            ...options, method: "GET", headers: {...headers, legacy: "true"},
            signal: AbortSignal.timeout(6000),
        });
        if (response.status === 401) return {outcome: "login_required", status: 401};
        if (!response.ok) return {outcome: "not_sent", status: response.status};
        isMigrated = (await response.json())?.isMigrated;
    } catch {
        return {outcome: "not_sent"};
    }
    if (typeof isMigrated !== "boolean") return {outcome: "not_sent"};
    if (!validSession()) return {outcome: "login_required"};

    if (action === "status" || action === "cancel") {
        let order, status;
        try {
            const response = await fetch(`${orderUrl}/${encodeURIComponent(orderId)}`, {
                ...options, method: "GET", headers: {...headers, legacy: String(!isMigrated)},
                signal: AbortSignal.timeout(6000),
            });
            if (!response.ok) return {outcome: "not_sent", status: response.status};
            status = response.status;
            order = await response.json();
            if (order?.orderId !== orderId || typeof order.orderStateEnglishTitle !== "string") {
                return {outcome: "unknown", status: response.status};
            }
        } catch {
            return {outcome: "not_sent"};
        }
        if (action === "status") {
            return {outcome: "acknowledged", status, orderId,
                    orderState: order.orderStateEnglishTitle,
                    executedQuantity: order.executedQuantity ?? order.parentExecutedQuantity};
        }
        const openStates = ["Confirmed", "ExecutedAndConfirmed", "InBook", "PartiallyExecuted", "ModifiedAndInBook"];
        if (!openStates.includes(order.orderStateEnglishTitle)
            || !/^[A-Z0-9]{12}$/.test(order.instrumentIdentification)
            || !validSession()) return {outcome: "not_sent", status};
        try {
            const response = await fetch(`${orderUrl}/cancel`, {
                ...options, method: "POST",
                headers: {...headers, legacy: String(!isMigrated), "Content-Type": "application/json"},
                body: JSON.stringify({
                    orderId, personageId: 1, orderExecutionType: "Desktop-Helium-Order",
                    deviceType: 1, instrumentIdentification: order.instrumentIdentification,
                }),
                signal: AbortSignal.timeout(8000),
            });
            return {outcome: response.ok ? "acknowledged" : "unknown", status: response.status, orderId};
        } catch {
            return {outcome: "unknown", orderId};
        }
    }
    if (action !== "submit") return {outcome: "not_sent"};
    if (deadline !== undefined && Date.now() >= deadline * 1000) return {outcome: "not_sent"};

    try {
        const response = await fetch(orderUrl, {
            ...options, method: "POST",
            headers: {...headers, legacy: String(!isMigrated), "Content-Type": "application/json"},
            body: JSON.stringify(payload), signal: AbortSignal.timeout(8000),
        });
        const status = response.status;
        if ([400, 401, 403, 422].includes(status)) return {outcome: "rejected", status};
        if (!response.ok) return {outcome: "unknown", status};
        const result = (await response.json())?.result;
        const hasId = typeof result?.orderId === "string" && Boolean(result.orderId.trim());
        const hasNoRuleAction = result?.ruleAction === null || result?.ruleAction === "";
        const notes = result?.ruleConditionMessageList;
        const hasNoNotes = notes === null || (Array.isArray(notes) && notes.length === 0);
        if (hasId && result.busyForResponse === false && hasNoRuleAction && hasNoNotes) {
            return {outcome: "acknowledged", status, orderId: result.orderId};
        }
        return {outcome: "unknown", status, orderId: hasId ? result.orderId : undefined};
    } catch {
        return {outcome: "unknown"};
    }
}
"""


@asynccontextmanager
async def open_order_page(account: int, root: Path | None):
    broker = get_broker(FARABI_BROKER)
    profile = profile_path(broker.id, account, Path.cwd() if root is None else root)
    async with open_login_browser(profile) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(broker.portal_url, wait_until="domcontentloaded", timeout=15_000)
        yield page


_ORDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_ORDER_STATE = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,79}")


async def _evaluate_order_action(page, args: dict) -> Submission:
    from playwright.async_api import Error

    try:
        result = await page.evaluate(BROWSER_SUBMIT, args)
    except Error:
        # A closed browser can interrupt evaluation after the gateway has
        # received the request. Do not assume a failure means no order.
        return Submission(Outcome.UNKNOWN)

    if not isinstance(result, dict):
        return Submission(Outcome.UNKNOWN)
    try:
        outcome = Outcome(result.get("outcome"))
    except ValueError:
        return Submission(Outcome.UNKNOWN)
    status = result.get("status")
    order_id, state, quantity = (result.get(k) for k in ("orderId", "orderState", "executedQuantity"))
    return Submission(
        outcome,
        status if type(status) is int and 100 <= status <= 599 else None,
        order_id if isinstance(order_id, str) and _ORDER_ID.fullmatch(order_id) else None,
        state if isinstance(state, str) and _ORDER_STATE.fullmatch(state) else None,
        quantity if type(quantity) is int and quantity >= 0 else None,
    )


async def submit_on_page(page, payload: dict, *, deadline: float | None = None) -> Submission:
    # For scheduled runs do not use the preview's timestamp from setup time.
    from datetime import UTC, datetime

    if deadline is not None:
        payload = dict(payload, validityDate=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    args = browser_arguments(payload)
    if deadline is not None:
        args["deadline"] = deadline
    result = await _evaluate_order_action(page, args)
    # Only transient/transport errors during the read-only check can retry.
    # The browser reports UNKNOWN for any transport failure after POST starts.
    if (result.outcome is Outcome.NOT_SENT and (result.status is None or result.status >= 500)
            and (deadline is None or time.time() + 0.25 < deadline)):
        await asyncio.sleep(0.25)
        return await _evaluate_order_action(page, args)
    return result


async def status_on_page(page, order_id: str) -> Submission:
    if not _ORDER_ID.fullmatch(order_id):
        raise ValueError("Invalid Farabixo order ID.")
    return await _evaluate_order_action(page, {
        **browser_arguments({}), "action": "status", "orderId": order_id,
    })


async def _run_order_action(action: str, order_id: str, account: int, root: Path | None) -> Submission:
    from playwright.async_api import Error

    if not _ORDER_ID.fullmatch(order_id):
        raise ValueError("Invalid Farabixo order ID.")
    try:
        async with open_order_page(account, root) as page:
            return await _evaluate_order_action(page, {
                **browser_arguments({}), "action": action, "orderId": order_id,
            })
    except (Error, OSError):
        return Submission(Outcome.NOT_SENT)


async def lookup_order(order_id: str, account: int, *, root: Path | None = None) -> Submission:
    return await _run_order_action("status", order_id, account, root)


async def cancel_order(order_id: str, account: int, *, root: Path | None = None) -> Submission:
    return await _run_order_action("cancel", order_id, account, root)


async def submit_batch(
    payloads: list[dict], num_accounts: int, *, root: Path | None = None, schedule: Schedule | None = None,
    on_status: Callable[[int, str, Submission], None] | None = None,
):
    """Send each confirmed row once per account, using that account's profile."""
    from playwright.async_api import Error

    if schedule:
        await asyncio.sleep(max(0.0, schedule.start - schedule.clock() - 15))
    next_send = schedule.target if schedule else 0.0
    known_orders = []
    stopped = False
    for account in range(1, num_accounts + 1):
        row = 1
        try:
            async with open_order_page(account, root) as page:
                for row, payload in enumerate(payloads, 1):
                    if schedule is None:
                        result = await submit_on_page(page, payload)
                    else:
                        await asyncio.sleep(max(0.0, next_send - schedule.clock()))
                        now = schedule.clock()
                        if now >= schedule.end:
                            yield account, row, Submission(Outcome.NOT_SENT)
                            stopped = True
                            break
                        next_send = now + schedule.interval(now)
                        result = await submit_on_page(page, payload, deadline=schedule.end)
                    yield account, row, result
                    if on_status is not None and result.order_id:
                        known_orders.append((account, result.order_id))
                    if result.outcome is not Outcome.ACKNOWLEDGED:
                        stopped = True
                        break
        except (Error, OSError):
            yield account, row, Submission(Outcome.NOT_SENT)
            stopped = True
        if stopped:
            break

    # Do not add status reads to the scheduled submission window.
    for account, order_id in dict.fromkeys(known_orders):
        try:
            status = await lookup_order(order_id, account, root=root)
        except ValueError:
            continue
        on_status(account, order_id, status)


async def submit_once(payload: dict, *, root: Path | None = None) -> Submission:
    """Submit one order from account #1."""
    async with aclosing(submit_batch([payload], 1, root=root)) as results:
        _, _, result = await anext(results)
        return result
