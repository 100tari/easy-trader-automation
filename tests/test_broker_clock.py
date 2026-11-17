import asyncio
from datetime import datetime, timezone
import struct
import unittest
from unittest.mock import MagicMock, patch

from broker import clock as broker_clock


class TestParseHttpDate(unittest.TestCase):
    def test_parses_gmt_date(self):
        date_str = "Mon, 16 Nov 2026 20:26:16 GMT"
        ts = broker_clock.parse_http_date(date_str)
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 11)
        self.assertEqual(dt.day, 16)
        self.assertEqual(dt.hour, 20)
        self.assertEqual(dt.minute, 26)
        self.assertEqual(dt.second, 16)


class TestSntpUnpacking(unittest.TestCase):
    @patch("socket.gethostbyname", return_value="1.2.3.4")
    @patch("socket.socket")
    def test_query_sntp_mock_packet(self, mock_socket_cls, mock_gethostbyname):
        mock_sock = MagicMock()
        mock_socket_cls.return_value = mock_sock

        # Construct a synthetic 48-byte NTP response
        # Seconds since 1900 for epoch 1700000000
        epoch_ts = 1700000000.5
        secs = int(epoch_ts) + broker_clock.NTP_DELTA
        frac = int(0.5 * (2**32))
        pkt = bytearray(48)
        pkt[0] = 0x1C  # LI=0, VN=3, Mode=4 (server)
        pkt[1] = 1  # stratum=1 (synchronized server, not Kiss-o'-Death)
        pkt[40:48] = struct.pack("!II", secs, frac)
        mock_sock.recvfrom.return_value = (bytes(pkt), ("1.2.3.4", 123))

        with patch("time.time", side_effect=[1700000000.0, 1700000000.2]):
            with patch("time.perf_counter", side_effect=[10.0, 10.02]):
                offset, rtt = broker_clock.query_sntp("fake.ntp.server")

        self.assertAlmostEqual(offset, 0.49, places=2)
        self.assertAlmostEqual(rtt, 0.02, places=3)

    @patch("socket.gethostbyname", return_value="192.0.2.1")
    @patch("socket.socket")
    def test_query_sntp_resolves_hostname_before_send(self, mock_socket_cls, mock_gethostbyname):
        # SCHED-4: DNS resolution must happen before recording the send time
        # so DNS lookup latency is not misattributed to clock offset.
        mock_sock = MagicMock()
        mock_socket_cls.return_value = mock_sock

        epoch_ts = 1700000000.5
        secs = int(epoch_ts) + broker_clock.NTP_DELTA
        pkt = bytearray(48)
        pkt[0] = 0x1C
        pkt[1] = 1
        pkt[40:48] = struct.pack("!II", secs, 0)
        mock_sock.recvfrom.return_value = (bytes(pkt), ("192.0.2.1", 123))

        broker_clock.query_sntp("time.google.com")
        mock_gethostbyname.assert_called_once_with("time.google.com")
        dest_addr = mock_sock.sendto.call_args[0][1]
        self.assertEqual(dest_addr, ("192.0.2.1", 123))


class TestQueryNtpPools(unittest.TestCase):
    @patch("broker.clock.query_sntp")
    def test_fallback_to_second_host(self, mock_sntp):
        mock_sntp.side_effect = [OSError("timeout"), (0.15, 0.03)]
        offset, rtt, host = broker_clock.query_ntp_pools(hosts=("bad.host", "good.host"))
        self.assertEqual(host, "good.host")
        self.assertAlmostEqual(offset, 0.15)
        self.assertAlmostEqual(rtt, 0.03)

    @patch("broker.clock.query_sntp")
    def test_all_failing_raises_oserror(self, mock_sntp):
        mock_sntp.side_effect = OSError("network unreachable")
        with self.assertRaises(OSError):
            broker_clock.query_ntp_pools(hosts=("h1", "h2"))


class _FakeHttpResponse:
    def __init__(self, headers):
        self.headers = headers


class _FakeHttpCtx:
    def __init__(self, headers):
        self.headers = headers

    async def __aenter__(self):
        return _FakeHttpResponse(self.headers)

    async def __aexit__(self, *exc):
        return False


class _FakeHttpSession:
    def __init__(self, headers):
        self.headers = headers

    def head(self, url, timeout=2.0):
        return _FakeHttpCtx(self.headers)


class TestQueryHttpDate(unittest.TestCase):
    def test_query_http_date_success(self):
        date_str = "Mon, 16 Nov 2026 20:00:00 GMT"
        session = _FakeHttpSession({"Date": date_str})
        expected_epoch = broker_clock.parse_http_date(date_str)

        with patch("time.time", return_value=expected_epoch):
            with patch("time.perf_counter", side_effect=[100.0, 100.04]):
                offset, rtt = asyncio.run(
                    broker_clock.query_http_date(session, "https://example.com")
                )

        # local_arrival = expected_epoch + 0.04
        # estimated_server = expected_epoch + 0.02
        # offset = -0.02
        self.assertAlmostEqual(offset, -0.02, places=3)
        self.assertAlmostEqual(rtt, 0.04, places=3)


class TestGetClockOffset(unittest.TestCase):
    @patch("broker.clock.query_ntp_pools")
    def test_get_clock_offset_prefers_ntp(self, mock_ntp):
        mock_ntp.return_value = (0.05, 0.02, "time.google.com")
        offset, rtt, src = asyncio.run(broker_clock.get_clock_offset(prefer_ntp=True))
        self.assertEqual(src, "ntp:time.google.com")
        self.assertAlmostEqual(offset, 0.05)

    @patch("broker.clock.query_ntp_pools", side_effect=OSError("NTP down"))
    def test_get_clock_offset_fallback_to_http(self, mock_ntp):
        session = _FakeHttpSession({"Date": "Mon, 16 Nov 2026 20:00:00 GMT"})
        offset, rtt, src = asyncio.run(
            broker_clock.get_clock_offset(session, "https://example.com", prefer_ntp=True)
        )
        self.assertTrue(src.startswith("http:"))

    @patch("broker.clock.query_ntp_pools")
    def test_get_clock_offset_times_out_without_blocking_loop(self, mock_ntp):
        # SCHED-8: Synchronous NTP socket queries must not block the async event
        # loop, allowing asyncio.wait_for to enforce a strict timeout.
        import time as _t

        def slow_ntp(*args, **kwargs):
            _t.sleep(0.3)
            return (0.0, 0.01, "slow.ntp")

        mock_ntp.side_effect = slow_ntp

        async def _run():
            t0 = _t.perf_counter()
            timeout_at = None
            try:
                await asyncio.wait_for(broker_clock.get_clock_offset(prefer_ntp=True), timeout=0.05)
            except asyncio.TimeoutError:
                timeout_at = _t.perf_counter()
            self.assertIsNotNone(timeout_at, "TimeoutError was not raised")
            elapsed = timeout_at - t0
            self.assertLess(elapsed, 0.15, f"wait_for took {elapsed:.3f}s; loop was blocked by synchronous NTP")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
