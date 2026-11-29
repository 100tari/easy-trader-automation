"""One confirmed Farabixo buy from the saved Chromium profile; no retries."""
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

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


def prepare_order(orders: list[dict], num_accounts: int) -> dict:
    if num_accounts != 1:
        raise ValueError("Farabi Run Now requires exactly one account (account #1).")
    if len(orders) != 1:
        raise ValueError("Farabi Run Now requires exactly one order.")
    payload = get_broker(FARABI_BROKER).preview_payload(orders[0])
    if payload["orderSide"] != 1:
        raise ValueError("Farabi Run Now supports buy orders only; sells are preview-only.")
    return payload


def browser_arguments(payload: dict) -> dict:
    broker = get_broker(FARABI_BROKER)
    return {
        "origin": broker.portal_url.rstrip("/"),
        "storageKey": "oidc.user:https://account.irfarabi.com:farabixo-desktop",
        "migrationUrl": "https://gateway.farabixo.com/api/v2/order/users/migrated",
        "orderUrl": broker.order_url,
        "payload": payload,
    }


# Use the portal's existing OIDC session without returning it, any response
# body, or identifiers from the browser. A preflight failure never sends a
# POST, and a failure during/after the POST is never automatically retried.
BROWSER_SUBMIT = """
async ({origin, storageKey, migrationUrl, orderUrl, payload}) => {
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
            return {outcome: "acknowledged", status};
        }
        return {outcome: "unknown", status};
    } catch {
        return {outcome: "unknown"};
    }
}
"""


async def submit_once(payload: dict, *, root: Path | None = None) -> Submission:
    """Call the Farabixo gateway once after checking the saved session."""
    from playwright.async_api import Error

    broker = get_broker(FARABI_BROKER)
    profile = profile_path(broker.id, 1, Path.cwd() if root is None else root)
    evaluating = False
    try:
        async with open_login_browser(profile) as context:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(broker.portal_url, wait_until="domcontentloaded", timeout=15_000)
            evaluating = True
            result = await page.evaluate(BROWSER_SUBMIT, browser_arguments(payload))
    except (Error, OSError):
        # A closed browser can interrupt evaluation after the gateway has
        # received the request. Do not assume a failure means no order.
        return Submission(Outcome.UNKNOWN if evaluating else Outcome.NOT_SENT)

    if not isinstance(result, dict):
        return Submission(Outcome.UNKNOWN)
    try:
        outcome = Outcome(result.get("outcome"))
    except ValueError:
        return Submission(Outcome.UNKNOWN)
    status = result.get("status")
    return Submission(outcome, status if type(status) is int and 100 <= status <= 599 else None)
