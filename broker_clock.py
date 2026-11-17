"""Clock synchronization helpers: NTP (SNTP) and HTTP Date offset estimation.

Allows sub-millisecond local-to-network/broker clock alignment so scheduled
order bursts land on the exact server-side market open.
"""

import asyncio
from datetime import datetime, timezone
import email.utils
import socket
import struct
import time
from typing import Any

NTP_DELTA = 2208988800  # seconds between 1900-01-01 and 1970-01-01
DEFAULT_NTP_HOSTS = ("time.google.com", "pool.ntp.org", "ir.pool.ntp.org")


def query_sntp(host: str, port: int = 123, timeout: float = 1.5) -> tuple[float, float]:
    """Query an NTP server using SNTP (RFC 4330). Pure stdlib socket + struct.

    Returns:
        (offset_seconds, rtt_seconds) where offset = ntp_time - local_time.
        Positive offset means local clock is behind NTP server.
    """
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(timeout)
    # Resolve host IP before timing the UDP round trip so DNS resolution
    # latency is not misattributed to clock offset (SCHED-4).
    ip = socket.gethostbyname(host)
    # 48-byte request packet: LI=0, VN=3, Mode=3 (client) -> 0x1b, rest 0
    pkt = b"\x1b" + 47 * b"\0"
    t0 = time.time()
    t0_perf = time.perf_counter()
    try:
        client.sendto(pkt, (ip, port))
        resp, _ = client.recvfrom(1024)
        rtt = time.perf_counter() - t0_perf
        t1 = t0 + rtt
    finally:
        client.close()

    if len(resp) < 48:
        raise ValueError(f"Truncated NTP response ({len(resp)} bytes)")

    # Validate the NTP header before trusting the transmit timestamp.
    # First byte: leap indicator (2 bits) | version (3 bits) | mode (3 bits).
    first = resp[0]
    li = (first >> 6) & 0x3
    vn = (first >> 3) & 0x7
    mode = first & 0x7
    stratum = resp[1]
    if li == 3:
        raise ValueError(f"NTP alarm condition (LI=3) from {host}")
    if stratum == 0:
        raise ValueError(f"NTP unsynchronized (stratum=0, Kiss-o'-Death) from {host}")
    if mode != 4:
        raise ValueError(f"NTP unexpected mode={mode} from {host}")
    if vn < 3 or vn > 4:
        raise ValueError(f"NTP unsupported version={vn} from {host}")

    # Transmit timestamp is 8 bytes at offset 40: uint32 seconds, uint32 fraction.
    secs, frac = struct.unpack("!II", resp[40:48])
    if secs == 0 and frac == 0:
        raise ValueError(f"NTP zero transmit timestamp from {host}")

    ntp_ts = (secs - NTP_DELTA) + (frac / 2**32)
    estimated_local_mid = (t0 + t1) / 2.0
    offset = ntp_ts - estimated_local_mid
    return offset, rtt


def query_ntp_pools(
    hosts: tuple[str, ...] = DEFAULT_NTP_HOSTS,
    port: int = 123,
    timeout: float = 1.5,
) -> tuple[float, float, str]:
    """Try a series of NTP servers; returns the first successful (offset, rtt, host)."""
    last_err: Exception | None = None
    for host in hosts:
        try:
            offset, rtt = query_sntp(host, port=port, timeout=timeout)
            return offset, rtt, host
        except Exception as e:
            last_err = e
            continue
    raise OSError(f"All NTP servers failed (last error: {last_err})")


def parse_http_date(date_str: str) -> float:
    """Parse RFC 2822 / 1123 HTTP Date header to epoch timestamp."""
    parsed = email.utils.parsedate_to_datetime(date_str)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


async def query_http_date(session: Any, url: str, timeout: float = 2.0) -> tuple[float, float]:
    """Estimate clock offset from HTTP Date response header.

    Note: HTTP Date header has 1-second resolution, so precision is ~±0.5s.
    Returns:
        (offset_seconds, rtt_seconds) where offset = server_time - local_time.
    """
    t0_perf = time.perf_counter()
    wall_t0 = time.time()
    date_header = None

    try:
        async with session.head(url, timeout=timeout) as resp:
            date_header = resp.headers.get("Date")
    except Exception:
        async with session.get(url, timeout=timeout) as resp:
            date_header = resp.headers.get("Date")

    rtt = time.perf_counter() - t0_perf
    if not date_header:
        raise ValueError(f"No Date header in response from {url}")

    server_sec = parse_http_date(date_header)
    # Mid-flight estimation
    estimated_server_at_arrival = server_sec + (rtt / 2.0)
    local_arrival = wall_t0 + rtt
    offset = estimated_server_at_arrival - local_arrival
    return offset, rtt


async def get_clock_offset(
    session: Any = None,
    url: str | None = None,
    prefer_ntp: bool = True,
    ntp_hosts: tuple[str, ...] = DEFAULT_NTP_HOSTS,
) -> tuple[float, float, str]:
    """Determine best clock offset using NTP first, falling back to HTTP Date.

    Returns:
        (offset_seconds, rtt_seconds, source_description)
    """
    if prefer_ntp:
        try:
            offset, rtt, host = await asyncio.to_thread(query_ntp_pools, hosts=ntp_hosts)
            return offset, rtt, f"ntp:{host}"
        except Exception:
            pass  # Fall back to HTTP below

    if session is not None and url:
        try:
            offset, rtt = await query_http_date(session, url)
            return offset, rtt, f"http:{url}"
        except Exception as e:
            raise OSError(f"Clock offset detection failed (HTTP error: {e})") from e

    raise OSError("Clock offset detection failed: no NTP source succeeded and no HTTP session/url provided")
