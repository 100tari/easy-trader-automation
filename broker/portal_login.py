"""Interactive login for brokers that keep their session inside Chromium."""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from broker.browser import open_login_browser, profile_path
from broker.registry import DEFAULT_BROKER, get_broker


class LoginStatus(StrEnum):
    SIGNED_IN = "signed in"
    NEEDS_LOGIN = "needs login"
    CHECK_SESSION = "check saved session"
    UNVERIFIED = "couldn't verify"
    CANCELLED = "login cancelled"


@dataclass(frozen=True)
class AccountCheck:
    url: str
    has_account_data: Callable[[dict], bool]
    expired_statuses: tuple[int, ...] = (401,)

    def matches(self, response) -> bool:
        return (
            response.request.method == "GET"
            and response.url.partition("?")[0] == self.url
            and not response.from_service_worker
        )

    def confirms(self, body) -> bool:
        if not isinstance(body, dict) or body.get("errors") or body.get("success") is False:
            return False
        if body.get("type") == "error" or body.get("msgType") == "error":
            return False
        return self.has_account_data(body)

    async def status(self, response) -> LoginStatus:
        if response.status in self.expired_statuses:
            return LoginStatus.NEEDS_LOGIN
        media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if response.status == 200 and (media_type == "application/json" or media_type.endswith("+json")):
            from playwright.async_api import Error

            try:
                body = await asyncio.wait_for(response.json(), timeout=2)
            except (Error, TimeoutError, ValueError):
                return LoginStatus.UNVERIFIED
            if self.confirms(body):
                return LoginStatus.SIGNED_IN
        return LoginStatus.UNVERIFIED


def _account_number(field: str) -> Callable[[dict], bool]:
    def present(body: dict) -> bool:
        data = body.get("data")
        value = data.get(field) if isinstance(data, dict) else None
        return (isinstance(value, str) and bool(value.strip())) or (type(value) is int and value > 0)

    return present


def _farabi_portfolio(body: dict) -> bool:
    state, count = body.get("resultState"), body.get("totalCount")
    if type(state) is not int or state != 1 or type(count) is not int or count < 0:
        return False
    items = body.get("items")
    return isinstance(items, list) or ("items" in body and items is None and count == 0)


# These reads are issued by the official sites. Neither the app nor Playwright
# needs to construct authenticated requests or read cookies or bearer headers.
ACCOUNT_CHECKS = {
    "danayan": AccountCheck(
        "https://otapi.danayan.broker/api/v1/TseOms/GetIdentityAssetInfos",
        lambda body: isinstance(body.get("result"), list),
    ),
    "alvand": AccountCheck(
        "https://arzeshafarin.exirbroker.com/api/v1/user/customerInfo", _account_number("accountNumber"),
        expired_statuses=(401, 440),
    ),
    "bidar": AccountCheck(
        "https://api.bidartrader.ir/user-profile/api/v1/user/info", _account_number("dbsAccountNumber"),
    ),
    "farabi": AccountCheck(
        "https://gateway.farabixo.com/api/v2/portfolio", _farabi_portfolio,
    ),
}


async def login_to_portal(
    broker_id: str, account_idx: int, root: Path, *, timeout: float = 180,
) -> LoginStatus:
    """Open the official portal; retain the profile without exporting secrets."""
    from playwright.async_api import Error

    broker = get_broker(broker_id)
    if broker.id == DEFAULT_BROKER:
        raise ValueError("Mofid login uses the existing EasyTrader token helper.")
    check = ACCOUNT_CHECKS.get(broker.id)
    responses = asyncio.Queue(maxsize=8)
    status = LoginStatus.UNVERIFIED

    def observe(response):
        if check is not None and check.matches(response) and not responses.full():
            responses.put_nowait(response)

    async with open_login_browser(profile_path(broker.id, account_idx, root)) as context:
        # A cached, active profile can make its first account request on page load.
        context.on("response", observe)
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto(broker.portal_url, wait_until="domcontentloaded", timeout=15_000)
        except Error:
            return status

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while time_left := max(0, deadline - loop.time()):
            if not context.pages and responses.empty():
                break
            try:
                response = await asyncio.wait_for(responses.get(), timeout=min(time_left, 0.25))
            except TimeoutError:
                continue
            status = await check.status(response)
            if status is LoginStatus.SIGNED_IN:
                break
    return status
