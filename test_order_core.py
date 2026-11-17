import asyncio
import importlib.util
import os
import unittest

os.environ.setdefault("EASYTRADER_BEARER_TOKEN", "test-dummy-token")

from broker import orders as order_core

_spec = importlib.util.spec_from_file_location(
    "concurrent_test_module_core",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "4-concurrent-test.py"),
)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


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
    def test_script_reexports_same_objects(self):
        self.assertIs(m.classify_response, order_core.classify_response)
        self.assertIs(m.make_order_payload, order_core.make_order_payload)
        self.assertIs(m.build_headers, order_core.build_headers)
        self.assertIs(m.NOT_YET_OPEN_MARKERS, order_core.NOT_YET_OPEN_MARKERS)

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


if __name__ == "__main__":
    unittest.main()
