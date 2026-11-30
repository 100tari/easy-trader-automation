"""Clock synchronization helpers: NTP (SNTP) and HTTP Date offset estimation.

Allows sub-millisecond local-to-network/broker clock alignment so scheduled
order bursts land on the exact server-side market open.
"""

import asyncio
from datetime import datetime, timezone
from dataclasses import dataclass
import email.utils
import socket
import struct
import time
from typing import Any, NamedTuple

NTP_DELTA = 2208988800  # seconds between 1900-01-01 and 1970-01-01
DEFAULT_NTP_HOSTS = ("time.google.com", "pool.ntp.org", "ir.pool.ntp.org")


@dataclass(frozen=True)
class ServerTime:
    """Broker server-time sync result."""

    server_ms: float          # broker epoch milliseconds at response construction
    diff_ms: float            # server_ms - client-sent ms (as reported by broker)
    offset_seconds: float     # estimated server - local offset, RTT-corrected
    rtt_seconds: float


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


async def query_server_time(
    session: Any,
    base_url: str,
    token: str | None = None,
    timeout: float = 2.0,
    now_ms: float | None = None,
    rtt_ms: float | None = None,
) -> ServerTime:
    """Broker-native millisecond clock sync (EasyTrader).

    GET {base}/easy/api/account/server-time/{clientEpochMs}
      -> {"diff": <server - client ms>, "serverTimestamp": <server epoch ms>}

    Verified live 2026-11-28: diff == serverTimestamp - clientSentMs.
    Offset seconds = (serverTimestamp - (sent + rtt/2)) / 1000, matching the
    mid-flight estimation used by query_http_date/query_sntp.
    """
    sent_ms = time.time() * 1000.0 if now_ms is None else float(now_ms)
    url = base_url.rstrip("/") + "/easy/api/account/server-time/" + str(int(sent_ms))

    headers: dict[str, str] = {}
    if token:
        tok = token.strip()
        headers["Authorization"] = tok if tok.lower().startswith("bearer ") else f"Bearer {tok}"

    t0_perf = time.perf_counter()
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                raise OSError(f"server-time returned HTTP {resp.status} from {url}")
            try:
                data = await resp.json()
            except Exception as e:
                raise OSError(f"server-time returned non-JSON body from {url}: {e}") from e
    except OSError:
        raise
    except Exception as e:
        raise OSError(f"server-time request failed for {url}: {e}") from e
    measured_rtt_ms = (time.perf_counter() - t0_perf) * 1000.0
    rtt = measured_rtt_ms if rtt_ms is None else float(rtt_ms)

    if not isinstance(data, dict):
        raise ValueError(f"server-time body not an object: {data!r}")
    try:
        server_ms = float(data["serverTimestamp"])
        diff_ms = float(data["diff"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"server-time body missing numeric serverTimestamp/diff: {data!r}") from e

    offset_seconds = (diff_ms - rtt / 2.0) / 1000.0
    return ServerTime(
        server_ms=server_ms,
        diff_ms=diff_ms,
        offset_seconds=offset_seconds,
        rtt_seconds=rtt / 1000.0,
    )


def mts_base_from_order_url(order_url: str) -> str:
    """Derive mtsPath base from an order endpoint URL."""
    for marker in ("/core/api", "/easy/api", "/ms/api"):
        idx = order_url.find(marker)
        if idx != -1:
            return order_url[:idx]
    return order_url.rstrip("/")


def best_offset(samples: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Choose sample with minimum RTT and compute offset spread across lowest-RTT samples.

    Returns:
        (offset_seconds, rtt_seconds, spread_seconds)
    """
    if not samples:
        raise ValueError("No clock offset samples")
    if len(samples) == 1:
        return samples[0][0], samples[0][1], 0.0

    best = min(samples, key=lambda s: s[1])
    # Compute spread on the lowest-RTT samples (up to 3 best) to avoid outlier distortion
    top_samples = sorted(samples, key=lambda s: s[1])[:min(len(samples), 3)]
    spread = max(s[0] for s in top_samples) - min(s[0] for s in top_samples)
    return best[0], best[1], spread


async def sample_server_time(
    session: Any,
    base_url: str,
    token: str | None = None,
    n: int = 8,
    spacing: float = 0.15,
    timeout: float | None = None,
) -> list[tuple[float, float]]:
    """Sample broker server-time repeatedly after a warm-up throwaway query.

    Returns:
        List of (offset_seconds, rtt_seconds) for each successful query.
    """
    deadline = (time.monotonic() + timeout) if timeout is not None else None

    # Discard cold warm-up query
    try:
        query_timeout = 1.0
        if deadline is not None:
            query_timeout = max(0.05, min(1.0, deadline - time.monotonic()))
        await query_server_time(session, base_url, token=token, timeout=query_timeout)
    except Exception:
        pass

    samples = []
    for i in range(n):
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            query_timeout = 1.0
            if deadline is not None:
                query_timeout = max(0.05, min(1.0, deadline - time.monotonic()))
            st = await query_server_time(session, base_url, token=token, timeout=query_timeout)
            samples.append((st.offset_seconds, st.rtt_seconds))
        except Exception:
            pass
        if spacing > 0 and i < n - 1:
            if deadline is not None and time.monotonic() + spacing >= deadline:
                break
            await asyncio.sleep(spacing)
    return samples


class ClockSyncResult(tuple):
    """3-tuple (offset_seconds, rtt_seconds, source) with optional extra stats."""

    offset_seconds: float
    rtt_seconds: float
    source: str
    samples: int | None
    best_rtt_ms: float | None
    spread_ms: float | None

    def __new__(
        cls,
        offset_seconds: float,
        rtt_seconds: float,
        source: str,
        samples: int | None = None,
        best_rtt_ms: float | None = None,
        spread_ms: float | None = None,
    ) -> "ClockSyncResult":
        inst = super().__new__(cls, (offset_seconds, rtt_seconds, source))
        inst.offset_seconds = offset_seconds
        inst.rtt_seconds = rtt_seconds
        inst.source = source
        inst.samples = samples
        inst.best_rtt_ms = best_rtt_ms
        inst.spread_ms = spread_ms
        return inst


async def get_clock_offset(
    session: Any = None,
    url: str | None = None,
    prefer_ntp: bool = True,
    ntp_hosts: tuple[str, ...] = DEFAULT_NTP_HOSTS,
    base_url: str | None = None,
    token: str | None = None,
    sample_count: int = 8,
    max_spread_seconds: float = 0.040,
    sample_spacing: float = 0.15,
    timeout: float | None = None,
) -> ClockSyncResult:
    """Determine best clock offset.

    Preference order: broker server-time (ms, multi-sample warm) -> NTP -> HTTP Date.
    Returns ClockSyncResult (unpacks as offset_seconds, rtt_seconds, source_description).
    """
    server_time_fallback = None
    if session is not None and base_url:
        try:
            samples = await sample_server_time(
                session,
                base_url,
                token=token,
                n=sample_count,
                spacing=sample_spacing,
                timeout=timeout,
            )
            if samples:
                best_off, best_rtt, spread = best_offset(samples)
                res = ClockSyncResult(
                    best_off,
                    best_rtt,
                    f"server-time:{base_url}",
                    samples=len(samples),
                    best_rtt_ms=best_rtt * 1000.0,
                    spread_ms=spread * 1000.0,
                )
                if spread > max_spread_seconds:
                    print(
                        f"[clock] Warning: server-time sample spread ({spread*1000:.1f}ms) "
                        f"exceeds threshold ({max_spread_seconds*1000:.1f}ms)."
                    )
                if spread <= max_spread_seconds or not prefer_ntp:
                    return res
                server_time_fallback = res
        except Exception:
            pass  # Fall back to NTP/HTTP below

    if prefer_ntp:
        try:
            offset, rtt, host = await asyncio.to_thread(query_ntp_pools, hosts=ntp_hosts)
            return ClockSyncResult(offset, rtt, f"ntp:{host}")
        except Exception:
            pass  # Fall back to HTTP below

    if server_time_fallback is not None:
        return server_time_fallback

    if session is not None and url:
        try:
            offset, rtt = await query_http_date(session, url)
            return ClockSyncResult(offset, rtt, f"http:{url}")
        except Exception as e:
            raise OSError(f"Clock offset detection failed (HTTP error: {e})") from e

    raise OSError("Clock offset detection failed: no NTP source succeeded and no HTTP session/url provided")
