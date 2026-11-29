import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from broker import auth as auth_helper
from tests import cp1252_open


def make_jwt(seconds_left: float) -> str:
    def b64(obj):
        raw = json.dumps(obj).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{b64({'alg': 'none'})}.{b64({'exp': time.time() + seconds_left})}.sig"


class TestIsTokenValidBuffer(unittest.TestCase):
    def test_default_buffer_is_five_minutes(self):
        self.assertTrue(auth_helper.is_token_valid(make_jwt(600)))
        self.assertFalse(auth_helper.is_token_valid(make_jwt(200)))

    def test_custom_buffer(self):
        token = make_jwt(3600)
        self.assertTrue(auth_helper.is_token_valid(token, buffer_seconds=3000))
        self.assertFalse(auth_helper.is_token_valid(token, buffer_seconds=4000))


class TestGetValidTokenHorizon(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)  # load_env() must not see the real .env
        self._saved = os.environ.get("EASYTRADER_BEARER_TOKEN_1")

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()
        if self._saved is None:
            os.environ.pop("EASYTRADER_BEARER_TOKEN_1", None)
        else:
            os.environ["EASYTRADER_BEARER_TOKEN_1"] = self._saved

    def _get(self, cached_seconds_left, **kwargs):
        os.environ["EASYTRADER_BEARER_TOKEN_1"] = make_jwt(cached_seconds_left)
        fresh = make_jwt(40000)
        browser = mock.AsyncMock(return_value=fresh)
        with mock.patch.object(auth_helper, "get_token_via_browser", browser):
            token = asyncio.run(auth_helper.get_valid_token(1, **kwargs))
        return token, browser, fresh

    def test_cached_token_kept_when_it_covers_horizon(self):
        token, browser, _ = self._get(7200, min_valid_seconds=3600)
        browser.assert_not_called()
        self.assertEqual(token, os.environ["EASYTRADER_BEARER_TOKEN_1"])

    def test_cached_token_refreshed_when_it_expires_before_horizon(self):
        # Valid for 30 min: fine for the old fixed 5-min buffer, but the run
        # ends in 1 h, so it would die mid-run.
        token, browser, fresh = self._get(1800, min_valid_seconds=3600)
        browser.assert_awaited_once()
        self.assertEqual(token, fresh)

    def test_default_horizon_unchanged(self):
        _, browser, _ = self._get(1800)
        browser.assert_not_called()


class TestMofidBrowserLogin(unittest.IsolatedAsyncioTestCase):
    async def test_claims_bearer_only_from_the_easytrader_api(self):
        authentic = "https://api-mts.orbis.easytrader.ir/core/api/read"
        foreign = "https://example.org/?return=api-mts.orbis.easytrader.ir"
        for url, expected in ((authentic, "Bearer test-session"), (foreign, None)):
            with self.subTest(url=url):
                request = SimpleNamespace(
                    url=url, all_headers=mock.AsyncMock(return_value={"authorization": "Bearer test-session"}),
                )
                handlers = {}
                page = SimpleNamespace(on=lambda event, handler: handlers.update({event: handler}))
                context = SimpleNamespace(pages=[page], cookies=mock.AsyncMock(return_value=[]))

                async def goto(_):
                    await handlers["request"](request)
                    context.pages.clear()

                page.goto = goto

                @asynccontextmanager
                async def browser(_):
                    yield context

                with mock.patch.object(auth_helper, "open_login_browser", browser), \
                        mock.patch.object(auth_helper, "save_token_to_env") as save:
                    result = await auth_helper.get_token_via_browser(2)
                self.assertEqual(result, expected)
                if expected:
                    save.assert_called_once_with(expected, 2)
                else:
                    request.all_headers.assert_not_called()
                    save.assert_not_called()


class TestEnvFileEncoding(unittest.TestCase):
    """.env is written UTF-8 and may carry Persian comments; reading it back
    must not depend on the Windows locale default (cp1252)."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self._saved = os.environ.get("EASYTRADER_BEARER_TOKEN_1")

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()
        if self._saved is None:
            os.environ.pop("EASYTRADER_BEARER_TOKEN_1", None)
        else:
            os.environ["EASYTRADER_BEARER_TOKEN_1"] = self._saved

    def test_load_env_persian_comment_under_cp1252_locale_default(self):
        with open(".env", "w", encoding="utf-8") as f:
            f.write("# پیکربندی محیطی کاوان\n")
            f.write("EASYTRADER_BEARER_TOKEN_1=test-token\n")
        os.environ.pop("EASYTRADER_BEARER_TOKEN_1", None)
        with mock.patch("builtins.open", side_effect=cp1252_open):
            auth_helper.load_env()
        self.assertEqual(os.environ["EASYTRADER_BEARER_TOKEN_1"], "test-token")

    def test_save_token_preserves_persian_lines_under_cp1252_locale_default(self):
        with open(".env", "w", encoding="utf-8") as f:
            f.write("# پیکربندی محیطی کاوان\n")
            f.write("EASYTRADER_BEARER_TOKEN_1=test-old\n")
        with mock.patch("builtins.open", side_effect=cp1252_open):
            auth_helper.save_token_to_env("test-new", account_idx=1)
        with open(".env", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("# پیکربندی محیطی کاوان", content)
        self.assertIn("EASYTRADER_BEARER_TOKEN_1=Bearer test-new", content)


if __name__ == "__main__":
    unittest.main()
