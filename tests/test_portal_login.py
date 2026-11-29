import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


class TestProfileIsolation(unittest.TestCase):
    def test_profiles_are_separate_and_mofid_keeps_its_legacy_path(self):
        from broker.browser import profile_path

        root = Path("/data")
        self.assertEqual(profile_path("mofid", 2, root), root / ".playwright_session_2")
        self.assertEqual(profile_path("bmi", 2, root), root / ".playwright_session_bmi_2")
        self.assertNotEqual(profile_path("bmi", 2, root), profile_path("ordibehesht", 2, root))
        self.assertNotEqual(profile_path("bmi", 1, root), profile_path("bmi", 2, root))
        for broker_id, account in (("../mofid", 1), ("bmi", 0), ("bmi", 1.5)):
            with self.subTest(broker=broker_id, account=account), self.assertRaises(ValueError):
                profile_path(broker_id, account, root)


class TestSharedBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_closes_the_persistent_browser_even_if_login_is_cancelled(self):
        from broker.browser import open_login_browser

        with tempfile.TemporaryDirectory() as temp:
            context = SimpleNamespace(close=mock.AsyncMock())
            launch = mock.AsyncMock(return_value=context)
            manager = mock.MagicMock()
            manager.__aenter__.return_value = SimpleNamespace(
                chromium=SimpleNamespace(launch_persistent_context=launch)
            )
            entered = asyncio.Event()
            profile = Path(temp, ".playwright_session_bidar_1")
            with mock.patch("playwright.async_api.async_playwright", return_value=manager):
                async def use_browser():
                    async with open_login_browser(profile):
                        entered.set()
                        await asyncio.Future()

                task = asyncio.create_task(use_browser())
                await asyncio.wait_for(entered.wait(), timeout=1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(launch.await_args.kwargs["user_data_dir"], str(profile))
            self.assertFalse(launch.await_args.kwargs["headless"])
            context.close.assert_awaited_once()


def response(url, body=None, *, status=200, method="GET", content_type="application/json"):
    return SimpleNamespace(
        url=url, request=SimpleNamespace(method=method), status=status,
        headers={"content-type": content_type}, json=mock.AsyncMock(return_value=body),
        from_service_worker=False,
    )


class TestPortalLogin(unittest.IsolatedAsyncioTestCase):
    async def _visit(self, broker, responses=(), *, close=False):
        from broker.portal_login import login_to_portal

        listener = None
        context = SimpleNamespace(pages=[], on=mock.Mock())

        def attach(name, callback):
            self.assertEqual(name, "response")
            nonlocal listener
            listener = callback

        async def goto(_url, **_kwargs):
            for captured in responses:
                listener(captured)
            if close:
                context.pages.clear()

        context.on.side_effect = attach
        page = SimpleNamespace(goto=mock.AsyncMock(side_effect=goto))
        context.pages.append(page)
        opened = []

        @asynccontextmanager
        async def browser(profile):
            opened.append(profile)
            yield context

        with mock.patch("broker.portal_login.open_login_browser", browser):
            status = await login_to_portal(broker, 2, Path("/data"), timeout=0.05)
        return status, opened, page

    async def test_three_portals_confirm_known_read_only_account_responses(self):
        from broker.portal_login import LoginStatus

        cases = (
            ("danayan", "https://otapi.danayan.broker/api/v1/TseOms/GetIdentityAssetInfos", {"result": []}),
            ("alvand", "https://arzeshafarin.exirbroker.com/api/v1/user/customerInfo", {"data": {"accountNumber": "sample"}}),
            ("bidar", "https://api.bidartrader.ir/user-profile/api/v1/user/info", {"data": {"dbsAccountNumber": 123}}),
        )
        for broker, url, body in cases:
            with self.subTest(broker=broker):
                result, profiles, page = await self._visit(broker, [response(url, body)])
                self.assertEqual(result, LoginStatus.SIGNED_IN)
                self.assertEqual(profiles, [Path(f"/data/.playwright_session_{broker}_2")])
                self.assertEqual(page.goto.await_count, 1)

    async def test_unrelated_responses_and_http_200_login_pages_do_not_verify(self):
        from broker.portal_login import LoginStatus

        url = "https://api.bidartrader.ir/user-profile/api/v1/user/info"
        body = {"data": {"dbsAccountNumber": 123}}
        foreign = response(url.replace("bidartrader.ir", "bidartrader.ir.example"), body)
        html = response(url, content_type="text/html")
        post = response(url, body, method="POST")
        stale = response(url, body)
        stale.from_service_worker = True
        result, _, _ = await self._visit("bidar", [foreign, html, post, stale, response(url, {"data": {}})])
        self.assertEqual(result, LoginStatus.UNVERIFIED)
        for ignored in (foreign, html, post, stale):
            ignored.json.assert_not_called()

    async def test_auth_denial_is_distinct_from_unknown(self):
        from broker.portal_login import LoginStatus

        url = "https://arzeshafarin.exirbroker.com/api/v1/user/customerInfo"
        for status, expected in ((440, LoginStatus.NEEDS_LOGIN), (403, LoginStatus.UNVERIFIED)):
            with self.subTest(status=status):
                result, _, _ = await self._visit("alvand", [response(url, status=status)])
                self.assertEqual(result, expected)

    async def test_farabi_verifies_the_broker_portfolio_in_its_own_browser_profile(self):
        from broker.portal_login import LoginStatus

        url = "https://gateway.farabixo.com/api/v2/portfolio"
        data = {"resultState": 1, "totalCount": 0, "items": []}
        result, profiles, page = await self._visit("farabi", [response(url, data)])
        self.assertEqual(result, LoginStatus.SIGNED_IN)
        self.assertEqual(profiles, [Path("/data/.playwright_session_farabi_2")])
        self.assertEqual(page.goto.await_args.args[0], "https://farabixo.irfarabi.com/")

    async def test_farabi_distinguishes_rejected_sessions_from_unsuccessful_portfolio_json(self):
        from broker.portal_login import LoginStatus

        url = "https://gateway.farabixo.com/api/v2/portfolio"
        cases = [
            (response(url, status=401), LoginStatus.NEEDS_LOGIN),
            (response(url, {"resultState": 0, "totalCount": 0, "items": []}), LoginStatus.UNVERIFIED),
            (response(url, {"resultState": True, "totalCount": 0, "items": []}), LoginStatus.UNVERIFIED),
            (response(url, {"resultState": 1, "totalCount": 1, "items": None}), LoginStatus.UNVERIFIED),
            (response(url, {"resultState": 1, "totalCount": 0}), LoginStatus.UNVERIFIED),
        ]
        for reply, expected in cases:
            with self.subTest(reply=reply):
                result, _, _ = await self._visit("farabi", [reply])
                self.assertEqual(result, expected)

    async def test_unverified_portal_login_uses_a_separate_account_profile(self):
        from broker.portal_login import LoginStatus

        for broker, portal in (
            ("bmi", "https://online.bmibourse.ir"),
            ("ordibehesht", "https://online.oibourse.ir"),
            ("mobin", "https://online.mobinsb.ir/"),
        ):
            with self.subTest(broker=broker):
                result, profiles, page = await self._visit(broker, close=True)
                self.assertEqual(result, LoginStatus.UNVERIFIED)
                self.assertEqual(profiles, [Path(f"/data/.playwright_session_{broker}_2")])
                self.assertEqual(page.goto.await_args.args[0], portal)
