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


class TestBestOffset(unittest.TestCase):
    def test_empty_samples_raises_value_error(self):
        with self.assertRaises(ValueError):
            broker_clock.best_offset([])

    def test_single_sample_returns_zero_spread(self):
        offset, rtt, spread = broker_clock.best_offset([(0.15, 0.05)])
        self.assertAlmostEqual(offset, 0.15)
        self.assertAlmostEqual(rtt, 0.05)
        self.assertAlmostEqual(spread, 0.0)

    def test_selects_sample_with_min_rtt_and_computes_spread(self):
        samples = [
            (0.180, 0.240),  # cold / slow
            (0.045, 0.035),  # fast / warm - lowest RTT
            (0.060, 0.080),  # medium
        ]
        offset, rtt, spread = broker_clock.best_offset(samples)
        self.assertAlmostEqual(offset, 0.045)
        self.assertAlmostEqual(rtt, 0.035)
        self.assertAlmostEqual(spread, 0.180 - 0.045)


class TestSampleServerTime(unittest.IsolatedAsyncioTestCase):
    async def test_discards_first_warmup_and_samples_n_times(self):
        queries = []

        async def fake_query(session, base_url, token=None, **kwargs):
            queries.append(len(queries))
            idx = len(queries)
            return broker_clock.ServerTime(
                server_ms=1000.0 + idx,
                diff_ms=10.0,
                offset_seconds=0.05 + idx * 0.001,
                rtt_seconds=0.20 if idx == 1 else 0.04,
            )

        with unittest.mock.patch("broker.clock.query_server_time", side_effect=fake_query):
            samples = await broker_clock.sample_server_time(None, "https://x", n=4, spacing=0.0)

        # 1 discard + 4 samples = 5 queries
        self.assertEqual(len(queries), 5)
        self.assertEqual(len(samples), 4)
        # Verify the first call (rtt=0.20) was discarded
        self.assertAlmostEqual(samples[0][1], 0.04)

    async def test_tolerates_failures_and_returns_available(self):
        calls = 0

        async def fake_query(session, base_url, token=None, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("socket closed")
            return broker_clock.ServerTime(
                server_ms=1000.0,
                diff_ms=10.0,
                offset_seconds=0.05,
                rtt_seconds=0.04,
            )

        with unittest.mock.patch("broker.clock.query_server_time", side_effect=fake_query):
            samples = await broker_clock.sample_server_time(None, "https://x", n=3, spacing=0.0)

        self.assertEqual(len(samples), 2)

    async def test_preserves_partial_samples_on_deadline(self):
        """Review: Timeout/deadline preserves partial samples collected so far rather than failing."""
        calls = 0

        async def fake_query(session, base_url, token=None, **kwargs):
            nonlocal calls
            calls += 1
            if calls >= 3:
                await asyncio.sleep(1.0)
            return broker_clock.ServerTime(
                server_ms=1000.0,
                diff_ms=10.0,
                offset_seconds=0.05,
                rtt_seconds=0.04,
            )

        with unittest.mock.patch("broker.clock.query_server_time", side_effect=fake_query):
            # 1 discard + 1 sample succeed fast; sample 2 hangs past deadline
            t0 = asyncio.get_event_loop().time()
            samples = await broker_clock.sample_server_time(
                None, "https://x", n=4, spacing=0.0, timeout=0.1
            )

        self.assertGreaterEqual(len(samples), 1)

    async def test_all_failures_returns_empty_list(self):
        with unittest.mock.patch("broker.clock.query_server_time", side_effect=OSError("down")):
            samples = await broker_clock.sample_server_time(None, "https://x", n=3, spacing=0.0)
        self.assertEqual(samples, [])


class TestClockSyncResultNamedTuple(unittest.TestCase):
    def test_named_tuple_structure_and_unpacking(self):
        res = broker_clock.ClockSyncResult(
            offset_seconds=0.123,
            rtt_seconds=0.045,
            source="server-time:x",
            samples=8,
            best_rtt_ms=45.0,
            spread_ms=12.0,
        )
        self.assertIsInstance(res, tuple)
        self.assertEqual(len(res), 3)
        off, rtt, src = res
        self.assertAlmostEqual(off, 0.123)
        self.assertAlmostEqual(rtt, 0.045)
        self.assertEqual(src, "server-time:x")
        self.assertEqual(res.samples, 8)
        self.assertEqual(res.best_rtt_ms, 45.0)
        self.assertEqual(res.spread_ms, 12.0)


class TestClockSpreadHandling(unittest.TestCase):
    def test_spread_exceeds_threshold_logs_warning_and_falls_back_to_ntp(self):
        samples = [
            (0.100, 0.030),
            (0.200, 0.035),  # 100ms spread > 40ms threshold
        ]
        with (
            unittest.mock.patch("broker.clock.sample_server_time", new=AsyncMock(return_value=samples)),
            unittest.mock.patch("broker.clock.query_ntp_pools", return_value=(0.050, 0.010, "pool.ntp.org")),
            unittest.mock.patch("builtins.print") as mock_print,
        ):
            res = asyncio.run(
                broker_clock.get_clock_offset(
                    session=MagicMock(),
                    base_url="https://api.example",
                    max_spread_seconds=0.040,
                    prefer_ntp=True,
                )
            )
        self.assertEqual(res.source, "ntp:pool.ntp.org")
        mock_print.assert_any_call(
            "[clock] Warning: server-time sample spread (100.0ms) exceeds threshold (40.0ms)."
        )

    def test_spread_exceeds_threshold_returns_server_time_with_warning_when_prefer_ntp_false(self):
        samples = [
            (0.100, 0.030),
            (0.200, 0.035),
        ]
        with (
            unittest.mock.patch("broker.clock.sample_server_time", new=AsyncMock(return_value=samples)),
            unittest.mock.patch("builtins.print") as mock_print,
        ):
            res = asyncio.run(
                broker_clock.get_clock_offset(
                    session=MagicMock(),
                    base_url="https://api.example",
                    max_spread_seconds=0.040,
                    prefer_ntp=False,
                )
            )
        self.assertTrue(res.source.startswith("server-time"))
        mock_print.assert_any_call(
            "[clock] Warning: server-time sample spread (100.0ms) exceeds threshold (40.0ms)."
        )


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
