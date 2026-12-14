"""Credential precedence and the headless login wiring.

Account N must only ever use its own ``EASYTRADER_*_N`` values. Falling back
to the unsuffixed pair (account 1) would log account 2 in as account 1 and
write that token to ``EASYTRADER_BEARER_TOKEN_2``.
"""
import asyncio
import contextlib
import io
import os
import sys
import time
import types
import unittest
from unittest import mock

from broker import auth as auth_helper
from tests.test_broker_auth import AuthEnvTestCase, make_jwt

_real_sleep = asyncio.sleep


async def fast_sleep(_seconds=0):
    """Keep asyncio scheduling (and therefore create_task callbacks) real,
    but collapse the headless poll loops from ~15s to nothing."""
    await _real_sleep(0)


class FakeClock:
    """Monotonic clock the harness controls; each sleep advances it.

    A deadline-based poll loop needs time to move, but the real clock does
    not move while sleeps are collapsed, so the loop would spin forever.
    ``time()`` stays real so JWT expiry checks keep working.
    """

    def __init__(self):
        self._start = time.monotonic()
        self.offset = 0.0
        self.sleeps = []
        self.before_sleep = None

    def monotonic(self):
        return self._start + self.offset

    def time(self):
        return time.time()

    async def sleep(self, seconds=0):
        if self.before_sleep is not None:
            self.before_sleep()
        self.sleeps.append(seconds)
        self.offset += seconds
        await _real_sleep(0)

    @property
    def slept_seconds(self):
        return sum(self.sleeps)


class FakeTimeout(Exception):
    pass


class FakeRequest:
    def __init__(self, url, headers):
        self.url = url
        self.headers = headers


API_URL = "https://api-mts.orbis.easytrader.ir/core/api/v2/order"
LOGIN_URL = "https://d.easytrader.ir/account/login"


def bearer(jwt: str) -> str:
    """The capture path requires the full ``authorization`` header value."""
    return f"Bearer {jwt}"


class FakePage:
    def __init__(self, token=None, captcha=False, url=LOGIN_URL, fail=None,
                 error=None, token_after="goto"):
        self.url = url
        self._handlers = []
        self._token = token
        self._token_after = token_after
        self._pending = (
            FakeRequest(API_URL, {"authorization": token})
            if token and token_after == "goto" else None
        )
        self._captcha = captcha
        self._fail = fail or {}
        self._error = error or {}
        self.filled = {}
        self.goto_kwargs = None
        self.submit_clicked = False
        self.load_state_calls = 0

    def _maybe_fail(self, step):
        if step in self._fail:
            raise FakeTimeout(f"{step} timed out")

    def _maybe_error(self, step):
        """Raise a non-timeout Playwright error (changed/disabled control)."""
        if step in self._error:
            raise RuntimeError(f"{step} exploded")

    def on(self, event, callback):
        if event == "request":
            self._handlers.append(callback)

    async def _fire_pending(self):
        if self._pending is None:
            return
        pending, self._pending = self._pending, None
        for callback in self._handlers:
            callback(pending)
        await _real_sleep(0)  # let the create_task()d capture finish

    async def goto(self, url, **kwargs):
        self.goto_kwargs = kwargs
        self._maybe_fail("goto")
        self._maybe_error("goto")
        await self._fire_pending()

    async def wait_for_selector(self, selector, **kwargs):
        self._maybe_fail(f"selector:{selector}")
        self._maybe_error(f"selector:{selector}")
        return object()

    async def query_selector(self, selector):
        self._maybe_fail("query_selector")
        self._maybe_error("query_selector")
        return object() if self._captcha else None

    async def fill(self, selector, value):
        self._maybe_fail(f"fill:{selector}")
        self._maybe_error(f"fill:{selector}")
        self.filled[selector] = value

    async def click(self, selector, **kwargs):
        self._maybe_fail("click")
        self._maybe_error("click")
        self.submit_clicked = True
        if self._token_after == "click" and self._token:
            # The SPA fires its first authenticated call while redirecting.
            self._pending = FakeRequest(
                API_URL, {"authorization": self._token},
            )

    async def wait_for_url(self, url, **kwargs):
        self._maybe_fail("wait_for_url")
        self._maybe_error("wait_for_url")
        await self._fire_pending()

    async def wait_for_load_state(self, state, **kwargs):
        self.load_state_calls += 1
        if self._token_after == "settle" and self._token:
            # The token arrives while we are waiting for the page to settle.
            self._pending = FakeRequest(
                API_URL, {"authorization": self._token},
            )
            await self._fire_pending()
        self._maybe_fail("wait_for_load_state")
        self._maybe_error("wait_for_load_state")


class FakeContext:
    def __init__(self, page, cookies):
        self._page = page
        self._cookies = list(cookies)
        self.pages = [page]
        self.closed = False

    async def new_page(self):
        return self._page

    async def cookies(self):
        return list(self._cookies)

    async def close(self):
        self.closed = True
        self.pages = []


class FakeBrowser:
    def __init__(self, context):
        self.context = context
        self.closed = False

    async def new_context(self, **kwargs):
        return self.context

    async def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, browser):
        self._browser = browser

    async def launch(self, **kwargs):
        return self._browser


class FakePlaywright:
    def __init__(self, browser):
        self.chromium = FakeChromium(browser)


class FakeAsyncPlaywright:
    def __init__(self, playwright):
        self._playwright = playwright

    async def __aenter__(self):
        return self._playwright

    async def __aexit__(self, *exc):
        return False


class FakePlaywrightHarness:
    def __init__(self, page, cookies=()):
        self.page = page
        self.context = FakeContext(page, cookies)
        self.browser = FakeBrowser(self.context)
        self.clock = FakeClock()
        playwright = FakePlaywright(self.browser)
        module = types.ModuleType("playwright.async_api")
        module.async_playwright = lambda: FakeAsyncPlaywright(playwright)
        module.TimeoutError = FakeTimeout
        package = types.ModuleType("playwright")
        package.async_api = module
        self._modules = {"playwright": package, "playwright.async_api": module}
        self._target = auth_helper

    def _playwright_modules(self, chromium):
        playwright = FakePlaywright(self.browser)
        playwright.chromium = chromium
        module = types.ModuleType("playwright.async_api")
        module.async_playwright = lambda: FakeAsyncPlaywright(playwright)
        module.TimeoutError = FakeTimeout
        package = types.ModuleType("playwright")
        package.async_api = module
        return {"playwright": package, "playwright.async_api": module}

    def __enter__(self):
        self._patches = [
            mock.patch.dict(sys.modules, self._modules),
            mock.patch("asyncio.sleep", self.clock.sleep),
            mock.patch.object(auth_helper, "time", self.clock),
        ]
        for patcher in self._patches:
            patcher.start()
        return self

    def __exit__(self, *exc):
        for patcher in reversed(self._patches):
            patcher.stop()
        return False


class FakePersistentContext(FakeContext):
    """The headed login's launch_persistent_context result."""

    def __init__(self, page):
        super().__init__(page, [])


class FakePersistentChromium:
    """Chromium whose launch_persistent_context returns a headed context."""

    def __init__(self, context):
        self._context = context

    async def launch_persistent_context(self, **kwargs):
        return self._context


class FakeInteractiveHarness(FakePlaywrightHarness):
    """Harness for the headed (interactive) login path."""

    def __init__(self, persistent_context):
        self.context = persistent_context
        self.page = persistent_context.pages[0]
        self.browser = FakeBrowser(persistent_context)
        self.clock = FakeClock()
        self._modules = self._playwright_modules(
            FakePersistentChromium(persistent_context)
        )
        self._target = auth_helper

class TestCredentials(AuthEnvTestCase):
    def test_account_1_prefers_suffixed_vars(self):
        self.set_env(EASYTRADER_USERNAME_1="u1", EASYTRADER_PASSWORD_1="p1")
        self.assertEqual(auth_helper._credentials(1), ("u1", "p1"))

    def test_account_1_falls_back_to_unsuffixed(self):
        self.set_env(EASYTRADER_USERNAME="u", EASYTRADER_PASSWORD="p")
        self.assertEqual(auth_helper._credentials(1), ("u", "p"))

    def test_account_2_uses_its_own_vars(self):
        self.set_env(
            EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1",
            EASYTRADER_USERNAME_2="u2", EASYTRADER_PASSWORD_2="p2",
        )
        self.assertEqual(auth_helper._credentials(2), ("u2", "p2"))

    def test_account_2_does_not_borrow_account_1s_username(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1")
        self.assertIsNone(auth_helper._credentials(2))

    def test_account_2_does_not_borrow_account_1s_password(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1",
                     EASYTRADER_USERNAME_2="u2")
        self.assertIsNone(auth_helper._credentials(2))

    def test_account_3_ignores_account_2_values(self):
        self.set_env(EASYTRADER_USERNAME_2="u2", EASYTRADER_PASSWORD_2="p2")
        self.assertIsNone(auth_helper._credentials(3))

    def test_missing_credentials_returns_none(self):
        self.assertIsNone(auth_helper._credentials(1))
        self.assertIsNone(auth_helper._credentials(2))


class TestHeadlessCredentialWiring(AuthEnvTestCase):
    def test_headless_is_skipped_when_account_has_no_own_credentials(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1")
        browser = mock.AsyncMock(return_value=None)
        with mock.patch.object(
            auth_helper, "get_token_via_headless_browser",
            mock.AsyncMock(return_value=None),
        ) as headless, mock.patch.object(
            auth_helper, "get_token_via_browser", browser,
        ), mock.patch.object(auth_helper, "save_token_to_env") as save:
            token = asyncio.run(auth_helper.get_valid_token(2, min_valid_seconds=60))

        headless.assert_not_awaited()
        browser.assert_awaited_once_with(2, 60)
        save.assert_not_called()
        self.assertIsNone(token)
        self.assertNotIn("EASYTRADER_BEARER_TOKEN_2", os.environ)

    def test_headless_receives_resolved_credentials(self):
        self.set_env(EASYTRADER_USERNAME_2="u2", EASYTRADER_PASSWORD_2="p2")
        with mock.patch.object(
            auth_helper, "get_token_via_headless_browser",
            mock.AsyncMock(return_value=None),
        ) as headless, mock.patch.object(
            auth_helper, "get_token_via_browser", mock.AsyncMock(return_value=None),
        ):
            asyncio.run(auth_helper.get_valid_token(2, min_valid_seconds=3600))

        headless.assert_awaited_once_with(2, "u2", "p2", min_valid_seconds=3600)

    def test_attempt_message_printed_once(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1")
        harness = FakePlaywrightHarness(FakePage(token=bearer(make_jwt(40000))))
        captured = io.StringIO()
        with harness, mock.patch.object(auth_helper, "save_token_to_env"), \
                contextlib.redirect_stdout(captured):
            asyncio.run(auth_helper.get_valid_token(1, min_valid_seconds=60))

        self.assertEqual(
            captured.getvalue().count("Attempting headless browser login"), 1,
        )


import os  # noqa: E402  (kept last so the module reads top-down)


class TestHeadlessHorizon(AuthEnvTestCase):
    """A token that dies before the run ends must be rejected by the headless
    path, and get_valid_token must then fall through to interactive login
    instead of saving it and failing later in token_covers_run()."""

    def test_headless_rejects_token_shorter_than_horizon(self):
        short = bearer(make_jwt(120))
        page = FakePage(token=short)
        with FakePlaywrightHarness(page) as harness, \
                mock.patch.object(auth_helper, "save_token_to_env") as save:
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=3600,
                )
            )

        self.assertIsNone(token)
        save.assert_not_called()
        self.assertTrue(harness.browser.closed)

    def test_headless_accepts_token_covering_horizon(self):
        long_token = bearer(make_jwt(7200))
        page = FakePage(token=long_token)
        with FakePlaywrightHarness(page) as harness, \
                mock.patch.object(auth_helper, "save_token_to_env"):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=3600,
                )
            )

        self.assertEqual(token, long_token)

    def test_get_valid_token_never_returns_short_headless_token(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1")
        fresh = bearer(make_jwt(7200))
        with mock.patch.object(
            auth_helper, "get_token_via_headless_browser",
            mock.AsyncMock(return_value=bearer(make_jwt(60))),
        ), mock.patch.object(
            auth_helper, "get_token_via_browser", mock.AsyncMock(return_value=fresh),
        ) as browser, mock.patch.object(auth_helper, "save_token_to_env") as save:
            token = asyncio.run(auth_helper.get_valid_token(1, min_valid_seconds=3600))

        browser.assert_awaited_once_with(1, 3600)
        self.assertEqual(token, fresh)
        save.assert_not_called()


class TestHeadlessCookies(AuthEnvTestCase):
    """queue_watch/tokens.py:read_ls_cookie() needs EASYTRADER_LS_COOKIE_<n>,
    which only the interactive browser path used to write."""

    LS_COOKIE = {"name": "SESSION", "value": "x", "domain": ".easytrader.ir"}
    PORTAL_COOKIE = {"name": "PORTAL", "value": "y", "domain": "d.easytrader.ir"}

    def _login(self, account_idx, cookies):
        page = FakePage(token=bearer(make_jwt(7200)))
        with FakePlaywrightHarness(page, cookies=cookies):
            return asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    account_idx, "u", "p", min_valid_seconds=60,
                )
            )

    def test_saves_only_ls_scoped_cookies(self):
        with mock.patch.object(auth_helper, "save_cookie_to_env") as save:
            self._login(1, [self.LS_COOKIE, self.PORTAL_COOKIE])

        save.assert_called_once_with("SESSION=x", 1)

    def test_skips_save_when_no_ls_cookie(self):
        with mock.patch.object(auth_helper, "save_cookie_to_env") as save:
            self._login(1, [self.PORTAL_COOKIE])

        save.assert_not_called()

    def test_saves_under_account_suffix(self):
        with mock.patch.object(auth_helper, "save_cookie_to_env") as save:
            self._login(2, [self.LS_COOKIE])

        save.assert_called_once_with("SESSION=x", 2)

    def test_cookie_readable_by_queue_watch(self):
        from queue_watch.tokens import read_ls_cookie

        self._login(1, [self.LS_COOKIE])

        self.assertEqual(read_ls_cookie(1), "SESSION=x")


class TestTimeoutReporting(AuthEnvTestCase):
    """A failed headless login must say WHICH step timed out and for how long.

    'Headless browser: no token intercepted.' does not tell an operator
    whether the portal never loaded, the form was missing, or the SPA simply
    never fired an API call.
    """

    def _run(self, **page_kwargs):
        page = FakePage(**page_kwargs)
        captured = io.StringIO()
        with FakePlaywrightHarness(page), contextlib.redirect_stdout(captured), \
                mock.patch.object(auth_helper, "save_token_to_env"):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )
        return token, captured.getvalue()

    def assertReports(self, out, step, limit_ms, reached):
        self.assertIn(f"step={step}", out)
        self.assertIn(f"limit_ms={limit_ms}", out)
        self.assertIn(f"reached={reached}", out)
        self.assertIn("elapsed_ms=", out)

    def test_reports_page_load_timeout_source(self):
        token, out = self._run(fail={"goto": True})

        self.assertIsNone(token)
        self.assertReports(out, "page_load", 30000, "launched")

    def test_reports_login_form_timeout_source(self):
        token, out = self._run(fail={"selector:#user-name": True})

        self.assertIsNone(token)
        self.assertReports(out, "login_form", 10000, "portal_loaded")
        self.assertIn("selector=#user-name", out)

    def test_reports_password_field_timeout_source(self):
        token, out = self._run(fail={"selector:#password": True})

        self.assertIsNone(token)
        self.assertIn("selector=#password", out)

    def test_reports_redirect_timeout_source(self):
        token, out = self._run(fail={"wait_for_url": True})

        self.assertIsNone(token)
        self.assertReports(out, "login_redirect", 30000, "form_filled")

    def test_reports_networkidle_timeout_source(self):
        token, out = self._run(fail={"wait_for_load_state": True})

        self.assertIsNone(token)
        self.assertReports(out, "redirect_settle", 15000, "redirected")

    def test_reports_no_token_after_poll(self):
        token, out = self._run()  # form fills, no API call ever fires

        self.assertIsNone(token)
        self.assertReports(out, "token_capture", 15000, "redirected")

    def test_reports_missing_credentials(self):
        page = FakePage()
        captured = io.StringIO()
        with FakePlaywrightHarness(page), contextlib.redirect_stdout(captured):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(1, "", "", min_valid_seconds=60)
            )

        self.assertIsNone(token)
        self.assertIn("reason=no_credentials", captured.getvalue())
        self.assertIn("reached=start", captured.getvalue())

    def test_reports_captcha_as_abort_source(self):
        token, out = self._run(captcha=True)

        self.assertIsNone(token)
        self.assertIn("reason=captcha", out)
        # More precise than portal_loaded: the form was located before the
        # CAPTCHA field was found, so report how far the flow actually got.
        self.assertIn("reached=form_found", out)

    def test_success_line_includes_elapsed_ms(self):
        token, out = self._run(token=bearer(make_jwt(7200)))

        self.assertIsNotNone(token)
        self.assertRegex(out, r"result=ok")
        self.assertRegex(out, r"elapsed_ms=\d+")


class TestInteractiveTimeoutReporting(AuthEnvTestCase):
    def test_interactive_timeout_names_its_limit(self):
        """The headed browser waits 180s for a human; say so explicitly."""
        page = FakePage(url="https://d.easytrader.ir/account/login")

        class FakePersistent:
            def __init__(self):
                self.pages = [page]

            async def cookies(self):
                return []

            async def close(self):
                pass

        class Chromium(FakeChromium):
            async def launch_persistent_context(self, **kwargs):
                return FakePersistent()

        module = types.ModuleType("playwright.async_api")
        module.async_playwright = lambda: FakeAsyncPlaywright(
            types.SimpleNamespace(chromium=Chromium(None))
        )
        module.TimeoutError = FakeTimeout
        packages = {"playwright": types.ModuleType("playwright"),
                    "playwright.async_api": module}

        # Jump only broker.auth's clock past the limit so the 180s poll exits
        # immediately. broker.auth.time is the global module, so patch a
        # stand-in onto broker.auth instead of time.monotonic itself, which
        # asyncio's event loop also calls.
        stub = types.SimpleNamespace(
            time=time.time, monotonic=mock.Mock(side_effect=[0.0, 0.0, 181.0] * 4),
        )
        captured = io.StringIO()
        with mock.patch.dict(sys.modules, packages), \
                mock.patch.object(auth_helper, "time", stub), \
                mock.patch("asyncio.sleep", fast_sleep), \
                contextlib.redirect_stdout(captured):
            token = asyncio.run(auth_helper.get_token_via_browser(1, min_valid_seconds=60))

        self.assertIsNone(token)
        out = captured.getvalue()
        self.assertIn("step=interactive_login", out)
        self.assertIn("limit_ms=180000", out)


class TestHeadlessPollBudget(AuthEnvTestCase):
    """The capture poll is a wall-clock budget, not a sleep count.

    HEADLESS_TIMEOUTS is in milliseconds; treating 15_000 as a number of 1s
    sleeps makes a headless login with no token hang for ~4.2 hours before
    falling back instead of 15 seconds.
    """

    def test_poll_reads_the_budget_as_seconds(self):
        self.assertLessEqual(auth_helper.HEADLESS_TIMEOUTS_MS["token_capture"], 60_000)

    def test_poll_stops_after_the_budget_not_after_15000_sleeps(self):
        page = FakePage()  # form fills and submits, but no token ever arrives
        with FakePlaywrightHarness(page) as harness, \
                mock.patch.object(auth_helper, "save_token_to_env"):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )

        budget = auth_helper.HEADLESS_TIMEOUTS_MS["token_capture"] / 1000.0
        self.assertIsNone(token)
        self.assertLessEqual(len(harness.clock.sleeps), budget * 4 + 1)
        self.assertAlmostEqual(harness.clock.slept_seconds, budget, places=6)

    def test_timeout_report_matches_the_time_actually_waited(self):
        page = FakePage()
        captured = io.StringIO()
        with FakePlaywrightHarness(page) as harness, \
                contextlib.redirect_stdout(captured), \
                mock.patch.object(auth_helper, "save_token_to_env"):
            asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )

        out = captured.getvalue()
        self.assertIn("step=token_capture", out)
        self.assertIn("limit_ms=15000", out)
        self.assertRegex(out, r"elapsed_ms=1[45]\d{3}")


class TestInteractiveWindowState(AuthEnvTestCase):
    """`reached` must describe what happened before the context was closed.

    get_token_via_browser read context.pages *after* await context.close(),
    and closing empties the page list, so every real timeout reported
    reached=window_closed even when the window was still open.
    """

    def _run(self, empty_pages=False):
        page = FakePage(url="https://d.easytrader.ir/account/login")
        persistent = FakePersistentContext(page)
        captured = io.StringIO()
        with FakeInteractiveHarness(persistent) as harness, \
                contextlib.redirect_stdout(captured):
            if empty_pages:
                # The user shuts the window: the page list empties mid-wait.
                harness.clock.before_sleep = lambda: setattr(persistent, "pages", [])
            token = asyncio.run(
                auth_helper.get_token_via_browser(1, min_valid_seconds=60)
            )
        return token, captured.getvalue(), harness

    def test_reports_waiting_for_login_when_window_still_open(self):
        token, out, harness = self._run()

        self.assertIsNone(token)
        self.assertIn("step=interactive_login", out)
        self.assertIn("reached=waiting_for_login", out)
        self.assertAlmostEqual(
            harness.clock.slept_seconds, auth_helper.INTERACTIVE_LOGIN_WAIT, places=1,
        )

    def test_reports_window_closed_when_user_shuts_browser(self):
        token, out, _ = self._run(empty_pages=True)

        self.assertIsNone(token)
        self.assertIn("reached=window_closed", out)


class TestHeadlessUnexpectedErrors(AuthEnvTestCase):
    """A changed or disabled control must fall back, never crash the run.

    Everything except the explicit Playwright timeouts escaped: the headless
    body has only try/finally, and get_valid_token does not guard the call.
    """

    def _run(self, **page_kwargs):
        page = FakePage(**page_kwargs)
        captured = io.StringIO()
        with FakePlaywrightHarness(page), contextlib.redirect_stdout(captured), \
                mock.patch.object(auth_helper, "save_token_to_env"):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )
        return token, captured.getvalue()

    def test_form_fill_error_is_reported_not_raised(self):
        token, out = self._run(error={"fill:#user-name": True})

        self.assertIsNone(token)
        self.assertIn("reason=unexpected_error", out)
        self.assertIn("RuntimeError", out)
        self.assertIn("fill:#user-name", out)

    def test_captcha_probe_error_is_reported_not_raised(self):
        token, out = self._run(error={"query_selector": True})

        self.assertIsNone(token)
        self.assertIn("reason=unexpected_error", out)

    def test_load_state_error_is_reported_not_raised(self):
        token, out = self._run(error={"wait_for_load_state": True})

        self.assertIsNone(token)
        self.assertIn("reason=unexpected_error", out)

    def test_get_valid_token_falls_back_when_headless_raises(self):
        self.set_env(EASYTRADER_USERNAME="u1", EASYTRADER_PASSWORD="p1")
        fresh = bearer(make_jwt(7200))
        with mock.patch.object(
            auth_helper, "get_token_via_headless_browser",
            mock.AsyncMock(side_effect=RuntimeError("browser exploded")),
        ), mock.patch.object(
            auth_helper, "get_token_via_browser", mock.AsyncMock(return_value=fresh),
        ) as browser, mock.patch.object(auth_helper, "save_token_to_env"):
            token = asyncio.run(auth_helper.get_valid_token(1, min_valid_seconds=60))

        browser.assert_awaited_once()
        self.assertEqual(token, fresh)


class TestRedirectSettleKeepsToken(AuthEnvTestCase):
    """A token captured during redirect must survive a networkidle timeout.

    The SPA can keep polling/WebSockets open, so 'networkidle' may never
    arrive; that is not a login failure and must not discard a valid token.
    """

    def test_keeps_token_that_arrives_while_settle_times_out(self):
        token_value = bearer(make_jwt(7200))
        page = FakePage(token=token_value, token_after="settle",
                        fail={"wait_for_load_state": True})
        with FakePlaywrightHarness(page), \
                contextlib.redirect_stdout(io.StringIO()):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )

        self.assertEqual(page.load_state_calls, 1)
        self.assertEqual(token, token_value)

    def test_skips_settle_wait_when_token_already_captured(self):
        token_value = bearer(make_jwt(7200))
        page = FakePage(token=token_value, token_after="click")
        with FakePlaywrightHarness(page) as harness, \
                mock.patch.object(auth_helper, "save_token_to_env"), \
                contextlib.redirect_stdout(io.StringIO()):
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )

        self.assertEqual(token, token_value)
        # No point settling, or polling, for a token that already arrived.
        self.assertEqual(page.load_state_calls, 0)
        self.assertLess(harness.clock.slept_seconds, 1.0)


class TestLoginErrorBranches(AuthEnvTestCase):
    """The branches the reviewer named as untested, plus the main happy path."""

    def _run(self, **page_kwargs):
        page = FakePage(**page_kwargs)
        captured = io.StringIO()
        with FakePlaywrightHarness(page) as harness, \
                contextlib.redirect_stdout(captured), \
                mock.patch.object(auth_helper, "save_cookie_to_env") as save_cookie:
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )
        return token, captured.getvalue(), harness, save_cookie

    def test_reports_navigation_error_source(self):
        token, out, _, _ = self._run(error={"goto": True})

        self.assertIsNone(token)
        self.assertIn("reason=navigation_error", out)
        self.assertIn("step=page_load", out)
        self.assertIn("detail=goto exploded", out)

    def test_reports_login_error_source(self):
        token, out, _, _ = self._run(error={"wait_for_url": True})

        self.assertIsNone(token)
        self.assertIn("reason=login_error", out)
        self.assertIn("step=login_redirect", out)

    def test_form_fill_then_submit_captures_token_end_to_end(self):
        """The main path: fill, submit, capture during redirect, save cookie."""
        token_value = bearer(make_jwt(7200))
        page = FakePage(token=token_value, token_after="click")
        ls_cookie = {"name": "SESSION", "value": "x", "domain": ".easytrader.ir"}
        captured = io.StringIO()
        with FakePlaywrightHarness(page, cookies=[ls_cookie]) as harness, \
                contextlib.redirect_stdout(captured), \
                mock.patch.object(auth_helper, "save_cookie_to_env") as save_cookie:
            token = asyncio.run(
                auth_helper.get_token_via_headless_browser(
                    1, "u", "p", min_valid_seconds=60,
                )
            )

        self.assertEqual(token, token_value)
        self.assertTrue(page.submit_clicked)
        self.assertEqual(page.filled["#user-name"], "u")
        self.assertEqual(page.filled["#password"], "p")
        save_cookie.assert_called_once_with("SESSION=x", 1)
        self.assertIn("result=ok", captured.getvalue())


if __name__ == "__main__":
    unittest.main()
