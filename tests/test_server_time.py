"""F1: broker-native server-time sync (easy/api/account/server-time)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from broker import clock as broker_clock


def make_session(payload, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def get(url, **kwargs):
        if capture is not None:
            capture.append((url, kwargs))
        return cm

    session.get = get
    return session


class TestQueryServerTime(unittest.TestCase):
    def test_parses_diff_and_server_timestamp_ms(self):
        session = make_session({"diff": 68, "serverTimestamp": 1795873649899})
        result = asyncio.run(
            broker_clock.query_server_time(session, "https://api.example/", now_ms=1795873649831.0)
        )
        self.assertAlmostEqual(result.server_ms, 1795873649899.0)
        self.assertAlmostEqual(result.diff_ms, 68.0)

    def test_offset_uses_server_timestamp_minus_client_midpoint(self):
        captured = []
        session = make_session({"diff": 68, "serverTimestamp": 1795873649899}, capture=captured)
        result = asyncio.run(
            broker_clock.query_server_time(session, "https://api.example", now_ms=1795873649831.0, rtt_ms=73.0)
        )
        # server offset seconds = (serverTimestamp - (sent + rtt/2)) / 1000
        self.assertAlmostEqual(result.offset_seconds, (1795873649899 - (1795873649831 + 36.5)) / 1000.0)
        self.assertAlmostEqual(result.rtt_seconds, 0.073)

    def test_request_shape_url_and_auth_header(self):
        captured = []
        session = make_session({"diff": 0, "serverTimestamp": 1000}, capture=captured)
        asyncio.run(
            broker_clock.query_server_time(
                session, "https://api-mts.orbis.easytrader.ir/", token="Bearer X", now_ms=1000.0
            )
        )
        url, kwargs = captured[0]
        self.assertEqual(url, "https://api-mts.orbis.easytrader.ir/easy/api/account/server-time/1000")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer X")

    def test_token_already_prefixed_not_doubled(self):
        captured = []
        session = make_session({"diff": 0, "serverTimestamp": 1}, capture=captured)
        asyncio.run(broker_clock.query_server_time(session, "https://x", token="Bearer X", now_ms=0.0))
        self.assertEqual(captured[0][1]["headers"]["Authorization"], "Bearer X")

    def test_non_200_raises(self):
        session = make_session({}, status=401)
        with self.assertRaises(OSError):
            asyncio.run(broker_clock.query_server_time(session, "https://x", now_ms=0.0))

    def test_malformed_body_raises(self):
        session = make_session({"nope": True})
        with self.assertRaises((ValueError, KeyError, TypeError)):
            asyncio.run(broker_clock.query_server_time(session, "https://x", now_ms=0.0))

    def test_malformed_json_raises_oserror(self):
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(side_effect=ValueError("bad json"))
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=resp)
        cm.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=cm)
        with self.assertRaises(OSError):
            asyncio.run(broker_clock.query_server_time(session, "https://x", now_ms=0.0))

    def test_server_timestamp_string_coerced(self):
        session = make_session({"diff": "68", "serverTimestamp": "1795873649899"})
        result = asyncio.run(broker_clock.query_server_time(session, "https://x", now_ms=1795873649831.0))
        self.assertAlmostEqual(result.server_ms, 1795873649899.0)


class TestClockOffsetPreference(unittest.TestCase):
    def test_server_time_preferred_over_ntp_and_http(self):
        session = make_session({"diff": 10, "serverTimestamp": 100_010})
        result = asyncio.run(
            broker_clock.get_clock_offset(
                session=session,
                url="https://api.example",
                base_url="https://api.example",
                prefer_ntp=True,
            )
        )
        offset, rtt, source = result
        self.assertTrue(source.startswith("server-time"), source)

    def test_falls_back_to_ntp_then_http_when_server_time_fails(self):
        session = make_session({}, status=500)
        with unittest.mock.patch(
            "broker.clock.query_ntp_pools", return_value=(0.25, 0.001, "pool.ntp.org")
        ), unittest.mock.patch(
            "broker.clock.query_http_date", new=AsyncMock(return_value=(9.0, 0.01))
        ):
            offset, rtt, source = asyncio.run(
                broker_clock.get_clock_offset(
                    session=session, url="https://x", base_url="https://api.example", prefer_ntp=True
                )
            )
        self.assertAlmostEqual(offset, 0.25)
        self.assertEqual(source, "ntp:pool.ntp.org")


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
