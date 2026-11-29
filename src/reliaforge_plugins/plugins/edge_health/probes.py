"""Async HTTP, TCP, TLS certificate, and DNS probers for edge_health."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import math
import secrets
import socket
import ssl
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from .models import DnsCheckResult, EndpointProbeResult, TlsCertResult
from .settings import DnsCheckConfig, EdgeTargetConfig, TlsDomainConfig

HttpProbeFn = Callable[[EdgeTargetConfig], Awaitable[EndpointProbeResult]]
TcpProbeFn = Callable[[EdgeTargetConfig], Awaitable[EndpointProbeResult]]
TlsProbeFn = Callable[[TlsDomainConfig], Awaitable[TlsCertResult]]
DnsProbeFn = Callable[[DnsCheckConfig], Awaitable[DnsCheckResult]]

_SLOW_LATENCY_RATIO = 0.80
_DNS_QTYPE_CODES: dict[str, int] = {"A": 1, "CNAME": 5, "AAAA": 28}


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _elapsed_ms(start: float) -> float:
    return round(max(0.0, (time.perf_counter() - start) * 1000.0), 2)


def _effective_timeout(config_timeout: float | None, default_timeout: float) -> float:
    return config_timeout if config_timeout and config_timeout > 0 else default_timeout


def _classify_http_status(
    *,
    status_code: int,
    expected_status: int,
    latency_ms: float,
    timeout_seconds: float,
) -> tuple[Literal["healthy", "degraded", "down"], str]:
    slow_threshold_ms = timeout_seconds * 1000.0 * _SLOW_LATENCY_RATIO
    if status_code == expected_status:
        if latency_ms >= slow_threshold_ms:
            return "degraded", f"Slow HTTP {status_code} response ({latency_ms:.1f} ms)"
        return "healthy", f"HTTP {status_code} matched expected {expected_status}"
    if 200 <= status_code < 400:
        return "degraded", f"Unexpected HTTP {status_code} (expected {expected_status})"
    return "down", f"HTTP {status_code} (expected {expected_status})"


class DefaultHttpProber:
    """Async HTTP endpoint prober reusing bounded httpx.AsyncClient instances."""

    def __init__(
        self,
        *,
        default_timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._default_timeout = default_timeout_seconds
        self._transport = transport
        self._clients: dict[bool, httpx.AsyncClient] = {}

    def _get_client(self, verify_tls: bool) -> httpx.AsyncClient:
        client = self._clients.get(verify_tls)
        if client is None:
            client = httpx.AsyncClient(
                verify=verify_tls,
                follow_redirects=False,
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                transport=self._transport,
            )
            self._clients[verify_tls] = client
        return client

    async def probe(self, target: EdgeTargetConfig) -> EndpointProbeResult:
        """Probe an HTTP/HTTPS endpoint and classify status and latency."""

        url = target.url or ""
        timeout = _effective_timeout(target.timeout_seconds, self._default_timeout)
        start = time.perf_counter()
        try:
            client = self._get_client(target.verify_tls)
            response = await client.get(url, timeout=timeout)
        except httpx.HTTPError as exc:
            return EndpointProbeResult(
                id=target.id,
                name=target.name,
                kind="http",
                target=url,
                status="down",
                status_code=None,
                latency_ms=_elapsed_ms(start),
                latency_history_ms=[],
                detail=f"HTTP probe failed ({type(exc).__name__})",
                checked_at=_now_utc(),
            )
        latency_ms = _elapsed_ms(start)
        status, detail = _classify_http_status(
            status_code=response.status_code,
            expected_status=target.expected_status,
            latency_ms=latency_ms,
            timeout_seconds=timeout,
        )
        return EndpointProbeResult(
            id=target.id,
            name=target.name,
            kind="http",
            target=url,
            status=status,
            status_code=response.status_code,
            latency_ms=latency_ms,
            latency_history_ms=[],
            detail=detail,
            checked_at=_now_utc(),
        )

    async def aclose(self) -> None:
        """Close underlying httpx.AsyncClient instances."""

        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()


async def probe_tcp_endpoint(
    target: EdgeTargetConfig,
    *,
    default_timeout_seconds: float = 5.0,
) -> EndpointProbeResult:
    """Probe TCP port reachability and connection handshake latency."""

    host = target.host or ""
    port = target.port or 0
    endpoint = f"{host}:{port}"
    timeout = _effective_timeout(target.timeout_seconds, default_timeout_seconds)
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, TimeoutError) as exc:
        return EndpointProbeResult(
            id=target.id,
            name=target.name,
            kind="tcp",
            target=endpoint,
            status="down",
            status_code=None,
            latency_ms=_elapsed_ms(start),
            latency_history_ms=[],
            detail=f"TCP probe failed ({type(exc).__name__})",
            checked_at=_now_utc(),
        )
    latency_ms = _elapsed_ms(start)
    writer.close()
    with contextlib.suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
    slow_threshold_ms = timeout * 1000.0 * _SLOW_LATENCY_RATIO
    status: Literal["healthy", "degraded"] = (
        "degraded" if latency_ms >= slow_threshold_ms else "healthy"
    )
    detail = (
        f"Slow TCP connect ({latency_ms:.1f} ms)"
        if status == "degraded"
        else f"TCP connect succeeded ({latency_ms:.1f} ms)"
    )
    return EndpointProbeResult(
        id=target.id,
        name=target.name,
        kind="tcp",
        target=endpoint,
        status=status,
        status_code=None,
        latency_ms=latency_ms,
        latency_history_ms=[],
        detail=detail,
        checked_at=_now_utc(),
    )


def _iter_rdn_pairs(rdn_sequence: object) -> list[tuple[str, str]]:
    if not isinstance(rdn_sequence, (tuple, list)):
        return []
    pairs: list[tuple[str, str]] = []
    for rdn in rdn_sequence:
        if not isinstance(rdn, (tuple, list)):
            continue
        for pair in rdn:
            if isinstance(pair, (tuple, list)) and len(pair) == 2:
                key = str(pair[0]).strip()
                val = str(pair[1]).strip()
                if key and val:
                    pairs.append((key, val))
    return pairs


def _rdn_attr_map(pairs: list[tuple[str, str]]) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for key, val in pairs:
        attrs.setdefault(key, val)
    return attrs


def _format_issuer(rdn_sequence: object) -> str:
    pairs = _iter_rdn_pairs(rdn_sequence)
    if not pairs:
        return ""
    attrs = _rdn_attr_map(pairs)
    org = attrs.get("organizationName") or attrs.get("O") or ""
    cn = attrs.get("commonName") or attrs.get("CN") or ""
    if org and cn and org != cn:
        return f"{org} ({cn})"
    if cn or org:
        return cn or org
    return ", ".join(f"{key}={val}" for key, val in pairs)


def _format_subject(rdn_sequence: object) -> str:
    pairs = _iter_rdn_pairs(rdn_sequence)
    if not pairs:
        return ""
    attrs = _rdn_attr_map(pairs)
    cn = attrs.get("commonName") or attrs.get("CN") or ""
    if cn:
        return cn
    org = attrs.get("organizationName") or attrs.get("O") or ""
    if org:
        return org
    return ", ".join(f"{key}={val}" for key, val in pairs)


def _extract_sans(raw_sans: object) -> list[str]:
    if not isinstance(raw_sans, (tuple, list)):
        return []
    values: list[str] = []
    for item in raw_sans:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            values.append(str(item[1]))
    return values


def _parse_not_after(not_after_raw: object) -> datetime | None:
    if not isinstance(not_after_raw, str) or not not_after_raw.strip():
        return None
    epoch = ssl.cert_time_to_seconds(not_after_raw)
    return datetime.fromtimestamp(epoch, tz=UTC)


def _classify_tls_expiry(
    days_remaining: int,
    warn_days: int,
) -> tuple[Literal["healthy", "expiring_soon", "expired"], str]:
    if days_remaining <= 0:
        return "expired", f"Certificate expired ({days_remaining}d remaining)"
    if days_remaining <= warn_days:
        return "expiring_soon", f"Certificate expires in {days_remaining} day(s)"
    return "healthy", f"Valid for {days_remaining} day(s)"


async def probe_tls_certificate(
    config: TlsDomainConfig,
    *,
    timeout_seconds: float = 5.0,
) -> TlsCertResult:
    """Perform an async TLS handshake and inspect certificate expiry and SANs."""

    checked_at = _now_utc()
    context = ssl.create_default_context()
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(
                config.host,
                config.port,
                ssl=context,
                server_hostname=config.host,
            ),
            timeout=timeout_seconds,
        )
    except ssl.SSLCertVerificationError as exc:
        msg = str(exc)
        status: Literal["expired", "error"] = "expired" if "expired" in msg.lower() else "error"
        return TlsCertResult(
            id=config.id,
            host=config.host,
            port=config.port,
            status=status,
            days_remaining=0 if status == "expired" else None,
            not_after=None,
            issuer="",
            subject="",
            sans=[],
            detail=f"TLS verification failed: {exc.verify_message or type(exc).__name__}",
            checked_at=checked_at,
        )
    except (OSError, TimeoutError, ssl.SSLError) as exc:
        return TlsCertResult(
            id=config.id,
            host=config.host,
            port=config.port,
            status="error",
            days_remaining=None,
            not_after=None,
            issuer="",
            subject="",
            sans=[],
            detail=f"TLS handshake failed ({type(exc).__name__})",
            checked_at=checked_at,
        )

    try:
        ssl_obj: Any = writer.get_extra_info("ssl_object")
        cert = ssl_obj.getpeercert() if ssl_obj is not None else None
    finally:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)

    if not isinstance(cert, dict) or not cert:
        return TlsCertResult(
            id=config.id,
            host=config.host,
            port=config.port,
            status="error",
            days_remaining=None,
            not_after=None,
            issuer="",
            subject="",
            sans=[],
            detail="Peer certificate metadata unavailable",
            checked_at=checked_at,
        )

    not_after = _parse_not_after(cert.get("notAfter"))
    days_remaining = (
        math.ceil((not_after - checked_at).total_seconds() / 86400.0)
        if not_after is not None
        else None
    )
    if days_remaining is None:
        cert_status: Literal["healthy", "expiring_soon", "expired", "error"] = "error"
        detail = "Certificate missing notAfter field"
    else:
        cert_status, detail = _classify_tls_expiry(days_remaining, config.warn_days)

    return TlsCertResult(
        id=config.id,
        host=config.host,
        port=config.port,
        status=cert_status,
        days_remaining=days_remaining,
        not_after=not_after,
        issuer=_format_issuer(cert.get("issuer")),
        subject=_format_subject(cert.get("subject")),
        sans=_extract_sans(cert.get("subjectAltName")),
        detail=detail,
        checked_at=checked_at,
    )


def build_dns_query(hostname: str, record_type: Literal["A", "AAAA", "CNAME"]) -> tuple[int, bytes]:
    """Encode a standard recursive UDP DNS wire query packet."""

    txid = secrets.randbits(16)
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    labels = hostname.strip().rstrip(".").split(".")
    encoded_name = b"".join(_encode_dns_label(label) for label in labels if label) + b"\x00"
    qtype = _DNS_QTYPE_CODES[record_type]
    question = encoded_name + struct.pack("!HH", qtype, 1)
    return txid, header + question


def _encode_dns_label(label: str) -> bytes:
    raw = label.encode("idna")
    if not raw or len(raw) > 63:
        raise ValueError(f"invalid DNS label length: {label}")
    return bytes((len(raw),)) + raw


def _follow_dns_pointer(packet: bytes, pos: int, length: int) -> int:
    if pos + 1 >= len(packet):
        raise ValueError("Truncated DNS compression pointer")
    pointer = ((length & 0x3F) << 8) | packet[pos + 1]
    if pointer >= len(packet):
        raise ValueError("Out-of-bounds DNS compression pointer")
    return pointer


def read_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    """Decode a DNS wire domain name with compression pointer loop protection."""

    labels: list[str] = []
    pos = offset
    next_offset: int | None = None
    visited: set[int] = set()
    packet_len = len(packet)

    while pos < packet_len:
        if pos in visited:
            raise ValueError("DNS compression pointer loop detected")
        visited.add(pos)
        length = packet[pos]
        if length == 0:
            return ".".join(labels), (pos + 1 if next_offset is None else next_offset)
        if (length & 0xC0) == 0xC0:
            if next_offset is None:
                next_offset = pos + 2
            pos = _follow_dns_pointer(packet, pos, length)
            continue
        if (length & 0xC0) != 0:
            raise ValueError("Unsupported DNS label type")
        end = pos + 1 + length
        if end > packet_len:
            raise ValueError("Truncated DNS label")
        labels.append(packet[pos + 1 : end].decode("utf-8", errors="replace"))
        pos = end
    raise ValueError("Unterminated DNS name")


def parse_dns_response(
    packet: bytes,
    *,
    expected_txid: int,
    record_type: Literal["A", "AAAA", "CNAME"],
) -> list[str]:
    """Parse a UDP DNS wire response packet for matching A, AAAA, or CNAME answers."""

    if len(packet) < 12:
        raise ValueError("DNS response packet is too short")
    txid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if txid != expected_txid:
        raise ValueError("DNS transaction ID mismatch")
    rcode = flags & 0x0F
    if rcode != 0:
        raise ValueError(f"DNS server returned error RCODE {rcode}")

    offset = 12
    for _ in range(qdcount):
        _, offset = read_dns_name(packet, offset)
        if offset + 4 > len(packet):
            raise ValueError("Truncated DNS question section")
        offset += 4

    target_qtype = _DNS_QTYPE_CODES[record_type]
    records: list[str] = []
    for _ in range(ancount):
        _, offset = read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("Truncated DNS resource record header")
        rtype, _, _, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        rdata_offset = offset + 10
        offset = rdata_offset + rdlength
        if offset > len(packet):
            raise ValueError("Truncated DNS resource record payload")
        decoded = _decode_dns_rdata(packet, rtype, rdata_offset, rdlength)
        if rtype == target_qtype and decoded is not None:
            records.append(decoded)
    return _dedupe_sorted(records)


def _decode_dns_rdata(
    packet: bytes,
    rtype: int,
    rdata_offset: int,
    rdlength: int,
) -> str | None:
    rdata = packet[rdata_offset : rdata_offset + rdlength]
    if rtype == 1 and rdlength == 4:
        return str(ipaddress.IPv4Address(rdata))
    if rtype == 28 and rdlength == 16:
        return str(ipaddress.IPv6Address(rdata))
    if rtype == 5:
        cname, _ = read_dns_name(packet, rdata_offset)
        return cname.rstrip(".")
    return None


def _dedupe_sorted(values: list[str]) -> list[str]:
    return sorted({value for value in values if value})


class _DnsUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, future: asyncio.Future[bytes]) -> None:
        self._future = future

    def datagram_received(
        self,
        data: bytes,
        addr: tuple[str, int] | tuple[str, int, int, int],
    ) -> None:
        _ = addr
        if not self._future.done():
            self._future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self._future.done():
            self._future.set_exception(exc)


def _split_resolver_host_port(resolver: str) -> tuple[str, int]:
    cleaned = resolver.strip()
    if cleaned.startswith("["):
        end_idx = cleaned.index("]")
        host = cleaned[1:end_idx]
        rest = cleaned[end_idx + 1 :]
        port = int(rest[1:]) if rest.startswith(":") else 53
        return host, port
    if cleaned.count(":") == 1:
        host, port_str = cleaned.split(":", 1)
        return host.strip(), int(port_str)
    return cleaned, 53


async def _query_udp_dns(
    hostname: str,
    record_type: Literal["A", "AAAA", "CNAME"],
    resolver: str,
    timeout_seconds: float,
) -> list[str]:
    host, port = _split_resolver_host_port(resolver)
    txid, packet = build_dns_query(hostname, record_type)
    loop = asyncio.get_running_loop()
    future: asyncio.Future[bytes] = loop.create_future()
    transport, _ = await asyncio.wait_for(
        loop.create_datagram_endpoint(
            lambda: _DnsUdpProtocol(future),
            remote_addr=(host, port),
        ),
        timeout=timeout_seconds,
    )
    try:
        transport.sendto(packet)
        response = await asyncio.wait_for(future, timeout=timeout_seconds)
    finally:
        transport.close()
    return parse_dns_response(response, expected_txid=txid, record_type=record_type)


async def _query_system_dns(
    hostname: str,
    record_type: Literal["A", "AAAA", "CNAME"],
    timeout_seconds: float,
) -> list[str]:
    loop = asyncio.get_running_loop()
    if record_type == "CNAME":
        infos = await asyncio.wait_for(
            loop.getaddrinfo(hostname, None, flags=socket.AI_CANONNAME),
            timeout=timeout_seconds,
        )
        target_norm = hostname.strip().rstrip(".").lower()
        cnames = [
            info[3].rstrip(".")
            for info in infos
            if info[3] and info[3].rstrip(".").lower() != target_norm
        ]
        return _dedupe_sorted(cnames)
    family = socket.AF_INET if record_type == "A" else socket.AF_INET6
    infos = await asyncio.wait_for(
        loop.getaddrinfo(hostname, None, family=family, type=socket.SOCK_STREAM),
        timeout=timeout_seconds,
    )
    ips = [str(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])) for info in infos]
    return _dedupe_sorted(ips)


def _normalize_dns_value(value: str, record_type: Literal["A", "AAAA", "CNAME"]) -> str:
    cleaned = value.strip()
    if record_type in {"A", "AAAA"}:
        with contextlib.suppress(ValueError):
            return str(ipaddress.ip_address(cleaned))
    return cleaned.rstrip(".").lower()


async def probe_dns_record(
    config: DnsCheckConfig,
    *,
    timeout_seconds: float = 5.0,
) -> DnsCheckResult:
    """Verify DNS resolution via system getaddrinfo or UDP wire query to a custom resolver."""

    resolver_label = config.resolver or "system"
    checked_at = _now_utc()
    start = time.perf_counter()
    try:
        if config.resolver is not None:
            resolved = await _query_udp_dns(
                config.hostname,
                config.record_type,
                config.resolver,
                timeout_seconds,
            )
        else:
            resolved = await _query_system_dns(
                config.hostname,
                config.record_type,
                timeout_seconds,
            )
    except (OSError, TimeoutError, ValueError) as exc:
        return DnsCheckResult(
            id=config.id,
            hostname=config.hostname,
            record_type=config.record_type,
            resolver=resolver_label,
            status="error",
            expected_values=list(config.expected_values),
            resolved_values=[],
            latency_ms=_elapsed_ms(start),
            detail=f"DNS resolution failed: {exc}",
            checked_at=checked_at,
        )

    latency_ms = _elapsed_ms(start)
    if not resolved:
        return DnsCheckResult(
            id=config.id,
            hostname=config.hostname,
            record_type=config.record_type,
            resolver=resolver_label,
            status="error",
            expected_values=list(config.expected_values),
            resolved_values=[],
            latency_ms=latency_ms,
            detail=f"No {config.record_type} records resolved",
            checked_at=checked_at,
        )

    if config.expected_values:
        expected_set = {
            _normalize_dns_value(val, config.record_type) for val in config.expected_values
        }
        resolved_set = {_normalize_dns_value(val, config.record_type) for val in resolved}
        if expected_set != resolved_set:
            return DnsCheckResult(
                id=config.id,
                hostname=config.hostname,
                record_type=config.record_type,
                resolver=resolver_label,
                status="mismatch",
                expected_values=list(config.expected_values),
                resolved_values=resolved,
                latency_ms=latency_ms,
                detail=f"Expected {', '.join(config.expected_values)}; got {', '.join(resolved)}",
                checked_at=checked_at,
            )

    return DnsCheckResult(
        id=config.id,
        hostname=config.hostname,
        record_type=config.record_type,
        resolver=resolver_label,
        status="healthy",
        expected_values=list(config.expected_values),
        resolved_values=resolved,
        latency_ms=latency_ms,
        detail=f"Resolved {len(resolved)} {config.record_type} record(s)",
        checked_at=checked_at,
    )


@dataclass
class EdgeProbers:
    """Injectable prober bundle used by EdgeHealthService."""

    http_probe: HttpProbeFn
    tcp_probe: TcpProbeFn
    tls_probe: TlsProbeFn
    dns_probe: DnsProbeFn
    close_fn: Callable[[], Awaitable[None]] | None = None

    async def aclose(self) -> None:
        if self.close_fn is not None:
            await self.close_fn()


def build_default_probers(
    *,
    default_timeout_seconds: float = 5.0,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> EdgeProbers:
    """Construct the default async HTTP, TCP, TLS, and DNS prober bundle."""

    http_prober = DefaultHttpProber(
        default_timeout_seconds=default_timeout_seconds,
        transport=http_transport,
    )

    async def _tcp(target: EdgeTargetConfig) -> EndpointProbeResult:
        return await probe_tcp_endpoint(target, default_timeout_seconds=default_timeout_seconds)

    async def _tls(domain: TlsDomainConfig) -> TlsCertResult:
        return await probe_tls_certificate(domain, timeout_seconds=default_timeout_seconds)

    async def _dns(check: DnsCheckConfig) -> DnsCheckResult:
        return await probe_dns_record(check, timeout_seconds=default_timeout_seconds)

    return EdgeProbers(
        http_probe=http_prober.probe,
        tcp_probe=_tcp,
        tls_probe=_tls,
        dns_probe=_dns,
        close_fn=http_prober.aclose,
    )
