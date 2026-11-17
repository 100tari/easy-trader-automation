import asyncio
import base64
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from broker import auth as auth_helper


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


if __name__ == "__main__":
    unittest.main()
