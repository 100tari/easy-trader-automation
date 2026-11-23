import asyncio
import builtins
import os
import unittest
from unittest import mock

from broker import orders as order_core
from race_to_open import runner as race_runner

_real_print = builtins.print


def _cp1252_print(*args, **kwargs):
    """Simulate Windows piped stdout: the ANSI code page (cp1252) encodes the
    text before it is written, raising UnicodeEncodeError on Persian."""
    text = " ".join(str(a) for a in args)
    text.encode("cp1252")
    _real_print(*args, **kwargs)


class _FakeResponse:
    status = 200

    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body

    async def text(self):
        return str(self._body)


class _FakePost:
    def __init__(self, session, url):
        self._session = session
        self._session.urls.append(url)

    async def __aenter__(self):
        return _FakeResponse(self._session.body)

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, body):
        self.body = body
        self.urls = []

    def post(self, url, json=None, headers=None):
        return _FakePost(self, url)


class OrderCoreTests(unittest.TestCase):
    def test_runner_uses_shared_order_primitives(self):
        self.assertIs(race_runner.classify_response, order_core.classify_response)
        self.assertIs(race_runner.send_order, order_core.send_order)

    def test_order_url_reads_env_at_call_time(self):
        old = os.environ.get("URL")
        os.environ["URL"] = "https://x/o"
        try:
            self.assertEqual(order_core.order_url(), "https://x/o")
        finally:
            if old is None:
                del os.environ["URL"]
            else:
                os.environ["URL"] = old

    def test_send_order_posts_to_given_url(self):
        body = {"isSuccessful": True, "id": "o1", "message": "", "omsError": None}
        session = _FakeSession(body)
        spec = {"price": 100, "quantity": 1, "symbolIsin": "IRX", "symbolName": "X"}
        result = asyncio.run(
            order_core.send_order(session, spec, {}, label="t", url="https://given/url")
        )
        self.assertEqual(session.urls, ["https://given/url"])
        self.assertEqual(result, (200, body))

    def test_payload_validity_date_and_type(self):
        spec = {
            "price": 100,
            "quantity": 1,
            "symbolIsin": "IRX",
            "symbolName": "X",
            "validityType": 1,
            "validityDate": "2026-11-17T12:30:00",
        }
        payload = order_core.make_order_payload(spec)
        self.assertEqual(payload["validityType"], 1)
        self.assertEqual(payload["validityDate"], "2026-11-17T12:30:00")

    def test_format_validity_date(self):
        # 1700000000 -> 2023-11-14T...
        formatted = order_core.format_validity_date(1700000000)
        self.assertRegex(formatted, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


class TestSendOrderConsoleEncoding(unittest.TestCase):
    """Windows regression: piped stdout uses the ANSI code page (cp1252).
    Printing the broker's Persian response raised UnicodeEncodeError inside
    send_order's try block, and the blanket except turned an already-received
    HTTP verdict into (None, error) -> network_error, hiding a possibly
    accepted live order."""

    SPEC = {
        "price": 37150,
        "quantity": 1,
        "symbolIsin": "IRO1KVAN0001",
        "symbolName": "مس کاوان نماد",
    }

    def test_persian_response_verdict_survives_cp1252_console(self):
        body = {"isSuccessful": True, "id": "o1", "message": "سفارش ثبت شد", "omsError": None}
        session = _FakeSession(body)
        with mock.patch("builtins.print", side_effect=_cp1252_print):
            result = asyncio.run(
                order_core.send_order(session, self.SPEC, {}, label="acc#1-req#1")
            )
        self.assertEqual(result, (200, body))

    def test_persian_error_message_still_returns_network_error(self):
        class _BoomSession:
            def post(self, *a, **k):
                raise RuntimeError("خطا در اتصال به کارگزار")

        with mock.patch("builtins.print", side_effect=_cp1252_print):
            result = asyncio.run(
                order_core.send_order(_BoomSession(), self.SPEC, {}, label="acc#1-req#1")
            )
        self.assertIsNone(result[0])
        self.assertIn("خطا", result[1])


if __name__ == "__main__":
    unittest.main()
