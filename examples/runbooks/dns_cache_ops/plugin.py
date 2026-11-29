"""Single-file schema-driven runbook plugin for live DNS diagnostics."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import re
import secrets
import socket
import struct
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest
from reliaforge.runbooks import (
    RunbookContext,
    RunbookPreviewDetails,
    RunbookRegistry,
    create_runbook_router,
)

DnsLookupFn = Callable[[str, int | None, int, int], Any]
DnsWireQueryFn = Callable[
    [str, Literal["A", "AAAA", "CNAME"], str, int, Literal["udp", "tcp"], float],
    Any,
]

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*\.?$"
)
_DNS_QTYPE_CODES: dict[str, int] = {"A": 1, "CNAME": 5, "AAAA": 28}
_RCODE_NAMES: dict[int, str] = {
    0: "NOERROR",
    1: "FORMERR",
    2: "SERVFAIL",
    3: "NXDOMAIN",
    4: "NOTIMP",
    5: "REFUSED",
}
_DEFAULT_RESOLVERS: tuple[str, ...] = ("1.1.1.1", "8.8.8.8", "9.9.9.9")


def _elapsed_ms(start: float) -> float:
    return round(max(0.0, (time.perf_counter() - start) * 1000.0), 2)


def _validate_dns_name(value: str, *, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not _HOSTNAME_RE.fullmatch(cleaned):
        raise ValueError(f"{field_name} must be a valid DNS hostname")
    return cleaned.rstrip(".").lower()


def _validate_host_or_ip(value: str, *, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned) or "/" in cleaned:
        raise ValueError(f"{field_name} must be a valid IP address or hostname")
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return _validate_dns_name(cleaned, field_name=field_name)


def _split_resolver_host_port(resolver: str) -> tuple[str, int]:
    cleaned = resolver.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned) or "/" in cleaned:
        raise ValueError("resolver must be an IP address or host[:port]")
    if cleaned.startswith("["):
        if "]" not in cleaned:
            raise ValueError("invalid bracketed IPv6 resolver")
        end_idx = cleaned.index("]")
        host_raw = cleaned[1:end_idx]
        rest = cleaned[end_idx + 1 :]
        if rest and not rest.startswith(":"):
            raise ValueError("invalid resolver port syntax")
        port = _parse_port(rest[1:]) if rest else 53
        host = str(ipaddress.ip_address(host_raw))
        return host, port
    try:
        return str(ipaddress.ip_address(cleaned)), 53
    except ValueError:
        pass
    if cleaned.count(":") == 1:
        host_raw, port_raw = cleaned.split(":", 1)
        host = _validate_host_or_ip(host_raw, field_name="resolver")
        return host, _parse_port(port_raw)
    return _validate_dns_name(cleaned, field_name="resolver"), 53


def _parse_port(raw_port: str) -> int:
    if not raw_port.isdigit():
        raise ValueError("resolver port must be an integer between 1 and 65535")
    port = int(raw_port)
    if port < 1 or port > 65535:
        raise ValueError("resolver port must be between 1 and 65535")
    return port


def _normalize_resolver_spec(resolver: str) -> str:
    host, port = _split_resolver_host_port(resolver)
    if port == 53:
        return host
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


class DnsLookupCompareParams(BaseModel):
    """Parameters for comparing system DNS resolution against expected IPs."""

    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(
        min_length=1,
        max_length=253,
        title="Hostname",
        description="DNS hostname to resolve via the system resolver.",
        json_schema_extra={
            "title_zh": "主机名",
            "description_zh": "要通过系统解析器查询的 DNS 主机名。",
            "placeholder": "api.example.com",
            "placeholder_zh": "api.example.com",
        },
    )
    expected_ips: list[str] = Field(
        default_factory=list,
        title="Expected IPs",
        description="Optional list of expected IPv4 or IPv6 addresses to match.",
        json_schema_extra={
            "title_zh": "预期 IP 列表",
            "description_zh": "可选的预期 IPv4 或 IPv6 地址列表, 用于与解析结果比对。",
        },
    )
    record_type: Literal["A", "AAAA"] = Field(
        default="A",
        title="Record Type",
        description="Address record type to resolve (A or AAAA).",
        json_schema_extra={
            "title_zh": "记录类型",
            "description_zh": "要查询的地址记录类型 (A 或 AAAA)。",
        },
    )

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, value: str) -> str:
        return _validate_dns_name(value, field_name="hostname")

    @field_validator("expected_ips")
    @classmethod
    def validate_expected_ips(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in values:
            cleaned = item.strip()
            if not cleaned:
                raise ValueError("expected_ips entries must be non-empty")
            addr = str(ipaddress.ip_address(cleaned))
            if addr not in seen:
                seen.add(addr)
                normalized.append(addr)
        return normalized


class DnsMultiResolverCompareParams(BaseModel):
    """Parameters for parallel UDP DNS comparison across multiple resolvers."""

    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(
        min_length=1,
        max_length=253,
        title="Hostname",
        description="DNS hostname to query in parallel across resolvers.",
        json_schema_extra={
            "title_zh": "主机名",
            "description_zh": "要在多个解析器间并行查询比对的 DNS 主机名。",
            "placeholder": "api.example.com",
            "placeholder_zh": "api.example.com",
        },
    )
    record_type: Literal["A", "AAAA", "CNAME"] = Field(
        default="A",
        title="Record Type",
        description="DNS record type to query across all resolvers (A, AAAA, or CNAME).",
        json_schema_extra={
            "title_zh": "记录类型",
            "description_zh": "要对比查询的 DNS 记录类型 (A、AAAA 或 CNAME)。",
        },
    )
    resolvers: list[str] = Field(
        default_factory=lambda: list(_DEFAULT_RESOLVERS),
        min_length=1,
        max_length=10,
        title="Resolvers",
        description="List of DNS resolver IP addresses or host:port targets to query.",
        json_schema_extra={
            "title_zh": "解析器列表",
            "description_zh": "要并行查询的 DNS 解析器 IP 或 host:port 地址列表。",
        },
    )
    timeout_seconds: float = Field(
        default=3.0,
        gt=0.0,
        le=15.0,
        title="Timeout (seconds)",
        description="Per-resolver UDP DNS query timeout in seconds.",
        json_schema_extra={
            "title_zh": "超时时间 (秒)",
            "description_zh": "单个解析器 UDP 查询的超时时间 (秒)。",
        },
    )

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, value: str) -> str:
        return _validate_dns_name(value, field_name="hostname")

    @field_validator("resolvers")
    @classmethod
    def validate_resolvers(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("resolvers must contain at least one entry")
        normalized: list[str] = []
        seen: set[str] = set()
        for item in values:
            spec = _normalize_resolver_spec(item)
            if spec not in seen:
                seen.add(spec)
                normalized.append(spec)
        return normalized


class DnsAuthoritativeLatencyParams(BaseModel):
    """Parameters for measuring direct UDP or TCP DNS latency and response flags."""

    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(
        min_length=1,
        max_length=253,
        title="Hostname",
        description="DNS hostname to query against the target nameserver.",
        json_schema_extra={
            "title_zh": "主机名",
            "description_zh": "要向目标域名服务器发起查询的 DNS 主机名。",
            "placeholder": "example.com",
            "placeholder_zh": "example.com",
        },
    )
    nameserver: str = Field(
        default="1.1.1.1",
        min_length=1,
        max_length=253,
        title="Nameserver",
        description="Target authoritative or recursive nameserver IP or hostname.",
        json_schema_extra={
            "title_zh": "域名服务器",
            "description_zh": "目标权威或递归域名服务器的 IP 地址或主机名。",
        },
    )
    port: int = Field(
        default=53,
        ge=1,
        le=65535,
        title="Port",
        description="Target DNS service port (default 53).",
        json_schema_extra={
            "title_zh": "端口",
            "description_zh": "目标 DNS 服务端口号 (默认 53)。",
        },
    )
    record_type: Literal["A", "AAAA", "CNAME"] = Field(
        default="A",
        title="Record Type",
        description="DNS record type to query (A, AAAA, or CNAME).",
        json_schema_extra={
            "title_zh": "记录类型",
            "description_zh": "要查询的 DNS 记录类型 (A、AAAA 或 CNAME)。",
        },
    )
    transport: Literal["udp", "tcp"] = Field(
        default="udp",
        title="Transport Protocol",
        description="Wire transport protocol for direct DNS queries (udp or tcp).",
        json_schema_extra={
            "title_zh": "传输协议",
            "description_zh": "直连 DNS 报文查询所使用的传输协议 (udp 或 tcp)。",
        },
    )
    attempts: int = Field(
        default=3,
        ge=1,
        le=20,
        title="Attempts",
        description="Number of sequential DNS queries to measure min/avg/max RTT.",
        json_schema_extra={
            "title_zh": "探测次数",
            "description_zh": "连续发起 DNS 查询以统计最小/平均/最大 RTT 的次数。",
        },
    )
    timeout_seconds: float = Field(
        default=3.0,
        gt=0.0,
        le=15.0,
        title="Timeout (seconds)",
        description="Per-attempt DNS query timeout in seconds.",
        json_schema_extra={
            "title_zh": "单次超时 (秒)",
            "description_zh": "单次 DNS 查询尝试的超时时间 (秒)。",
        },
    )

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, value: str) -> str:
        return _validate_dns_name(value, field_name="hostname")

    @field_validator("nameserver")
    @classmethod
    def validate_nameserver(cls, value: str) -> str:
        return _validate_host_or_ip(value, field_name="nameserver")


def _preview_lookup_compare(params: DnsLookupCompareParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.hostname,
        summary=f"Resolve {params.record_type} records for {params.hostname} via system resolver",
    )


def _preview_multi_resolver(params: DnsMultiResolverCompareParams) -> RunbookPreviewDetails:
    return RunbookPreviewDetails(
        target=params.hostname,
        summary=(
            f"Compare {params.record_type} resolution for {params.hostname} "
            f"across {len(params.resolvers)} resolver(s)"
        ),
    )


def _preview_authoritative_latency(params: DnsAuthoritativeLatencyParams) -> RunbookPreviewDetails:
    target = f"{params.nameserver}:{params.port}"
    return RunbookPreviewDetails(
        target=target,
        summary=(
            f"Measure {params.transport.upper()} DNS RTT to {target} "
            f"for {params.hostname} ({params.record_type}, {params.attempts}x)"
        ),
    )


def _encode_dns_label(label: str) -> bytes:
    raw = label.encode("idna")
    if not raw or len(raw) > 63:
        raise ValueError(f"invalid DNS label length: {label}")
    return bytes((len(raw),)) + raw


def build_dns_query(
    hostname: str,
    record_type: Literal["A", "AAAA", "CNAME"],
) -> tuple[int, bytes]:
    """Build an RFC 1035 recursive DNS wire query packet."""

    txid = secrets.randbits(16)
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    labels = hostname.strip().rstrip(".").split(".")
    encoded_name = b"".join(_encode_dns_label(label) for label in labels if label) + b"\x00"
    question = encoded_name + struct.pack("!HH", _DNS_QTYPE_CODES[record_type], 1)
    return txid, header + question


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
        return cname.rstrip(".").lower()
    return None


def _skip_dns_questions(packet: bytes, qdcount: int, offset: int) -> int:
    for _ in range(qdcount):
        _, offset = read_dns_name(packet, offset)
        if offset + 4 > len(packet):
            raise ValueError("Truncated DNS question section")
        offset += 4
    return offset


def parse_dns_response(
    packet: bytes,
    *,
    expected_txid: int,
    record_type: Literal["A", "AAAA", "CNAME"],
) -> dict[str, Any]:
    """Parse an RFC 1035 DNS wire response into records, TTLs, flags, and RCODE."""

    if len(packet) < 12:
        raise ValueError("DNS response packet is too short")
    txid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if txid != expected_txid:
        raise ValueError("DNS transaction ID mismatch")

    rcode = flags & 0x0F
    offset = _skip_dns_questions(packet, qdcount, 12)
    target_qtype = _DNS_QTYPE_CODES[record_type]
    records_by_val: dict[str, int] = {}

    for _ in range(ancount):
        _, offset = read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("Truncated DNS resource record header")
        rtype, _, ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        rdata_offset = offset + 10
        offset = rdata_offset + rdlength
        if offset > len(packet):
            raise ValueError("Truncated DNS resource record payload")
        decoded = _decode_dns_rdata(packet, rtype, rdata_offset, rdlength)
        if rtype == target_qtype and decoded:
            existing_ttl = records_by_val.get(decoded)
            if existing_ttl is None or ttl < existing_ttl:
                records_by_val[decoded] = ttl

    sorted_records = sorted(records_by_val)
    ttls = [records_by_val[item] for item in sorted_records]
    return {
        "ok": rcode in {0, 3},
        "rcode": rcode,
        "rcode_name": _RCODE_NAMES.get(rcode, f"RCODE_{rcode}"),
        "flags": {
            "AA": bool(flags & 0x0400),
            "TC": bool(flags & 0x0200),
            "RA": bool(flags & 0x0080),
        },
        "answer_count": ancount,
        "records": sorted_records,
        "ttls": ttls,
        "min_ttl": min(ttls) if ttls else None,
        "error": None if rcode in {0, 3} else f"DNS RCODE {_RCODE_NAMES.get(rcode, rcode)}",
    }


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


async def _send_udp_dns(
    packet: bytes,
    nameserver: str,
    port: int,
    timeout_seconds: float,
) -> bytes:
    loop = asyncio.get_running_loop()
    future: asyncio.Future[bytes] = loop.create_future()
    transport, _ = await asyncio.wait_for(
        loop.create_datagram_endpoint(
            lambda: _DnsUdpProtocol(future),
            remote_addr=(nameserver, port),
        ),
        timeout=timeout_seconds,
    )
    try:
        transport.sendto(packet)
        return await asyncio.wait_for(future, timeout=timeout_seconds)
    finally:
        transport.close()


async def _send_tcp_dns(
    packet: bytes,
    nameserver: str,
    port: int,
    timeout_seconds: float,
) -> bytes:
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(nameserver, port),
        timeout=timeout_seconds,
    )
    try:
        writer.write(struct.pack("!H", len(packet)) + packet)
        await asyncio.wait_for(writer.drain(), timeout=timeout_seconds)
        raw_len = await asyncio.wait_for(reader.readexactly(2), timeout=timeout_seconds)
        (resp_len,) = struct.unpack("!H", raw_len)
        return await asyncio.wait_for(reader.readexactly(resp_len), timeout=timeout_seconds)
    finally:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)


async def _default_dns_wire_query(
    hostname: str,
    record_type: Literal["A", "AAAA", "CNAME"],
    nameserver: str,
    port: int,
    transport: Literal["udp", "tcp"],
    timeout_seconds: float,
) -> dict[str, Any]:
    txid, packet = build_dns_query(hostname, record_type)
    start = time.perf_counter()
    if transport == "tcp":
        raw_response = await _send_tcp_dns(packet, nameserver, port, timeout_seconds)
    else:
        raw_response = await _send_udp_dns(packet, nameserver, port, timeout_seconds)
    latency_ms = _elapsed_ms(start)
    parsed = parse_dns_response(raw_response, expected_txid=txid, record_type=record_type)
    parsed["nameserver"] = nameserver
    parsed["port"] = port
    parsed["transport"] = transport
    parsed["latency_ms"] = latency_ms
    return parsed


async def _invoke_wire_query(
    query_fn: DnsWireQueryFn,
    hostname: str,
    record_type: Literal["A", "AAAA", "CNAME"],
    nameserver: str,
    port: int,
    transport: Literal["udp", "tcp"],
    timeout_seconds: float,
) -> dict[str, Any]:
    raw = query_fn(hostname, record_type, nameserver, port, transport, timeout_seconds)
    if inspect.isawaitable(raw):
        raw = await raw
    if isinstance(raw, Mapping):
        return dict(raw)
    raise TypeError("dns_wire_query_fn must return a mapping")


async def _resolve_ips(
    lookup_fn: DnsLookupFn,
    hostname: str,
    record_type: Literal["A", "AAAA"],
) -> list[str]:
    family = socket.AF_INET if record_type == "A" else socket.AF_INET6
    if inspect.iscoroutinefunction(lookup_fn):
        raw = await lookup_fn(hostname, None, family, socket.SOCK_STREAM)
    else:
        raw = await asyncio.to_thread(lookup_fn, hostname, None, family, socket.SOCK_STREAM)
    resolved: set[str] = set()
    for entry in raw:
        raw_ip = str(entry[4][0]).split("%", 1)[0]
        resolved.add(str(ipaddress.ip_address(raw_ip)))
    return sorted(resolved)


def _compare_lookup_ips(
    params: DnsLookupCompareParams,
    resolved_ips: list[str],
    latency_ms: float,
    ctx: RunbookContext,
) -> dict[str, object]:
    resolved_set = set(resolved_ips)
    expected_set = set(params.expected_ips)
    if params.expected_ips:
        missing = sorted(expected_set - resolved_set)
        unexpected = sorted(resolved_set - expected_set)
        matched = not missing and not unexpected
        status = "matched" if matched else "mismatch"
        summary = (
            f"{params.hostname} ({params.record_type}) matched expected {len(resolved_ips)} IP(s) "
            f"in {latency_ms} ms"
            if matched
            else f"{params.hostname} ({params.record_type}) mismatch: resolved={resolved_ips}"
        )
        ctx.log(summary, level="INFO" if matched else "WARNING")
    else:
        missing = []
        unexpected = []
        matched = bool(resolved_ips)
        status = "resolved" if matched else "empty"
        summary = (
            f"{params.hostname} ({params.record_type}) resolved {len(resolved_ips)} IP(s) "
            f"in {latency_ms} ms"
        )
        ctx.log(summary, level="INFO" if matched else "WARNING")

    return {
        "hostname": params.hostname,
        "record_type": params.record_type,
        "resolved_ips": resolved_ips,
        "expected_ips": params.expected_ips,
        "matched": matched,
        "missing_ips": missing,
        "unexpected_ips": unexpected,
        "latency_ms": latency_ms,
        "error": None,
        "status": status,
        "summary": summary,
    }


def _lookup_error_result(
    params: DnsLookupCompareParams,
    latency_ms: float,
    exc: OSError,
    ctx: RunbookContext,
) -> dict[str, object]:
    error_text = str(exc) or type(exc).__name__
    summary = f"{params.hostname} ({params.record_type}) resolution error ({type(exc).__name__})"
    ctx.log(f"{summary}: {error_text}", level="ERROR")
    return {
        "hostname": params.hostname,
        "record_type": params.record_type,
        "resolved_ips": [],
        "expected_ips": params.expected_ips,
        "matched": False,
        "missing_ips": list(params.expected_ips),
        "unexpected_ips": [],
        "latency_ms": latency_ms,
        "error": error_text,
        "status": "error",
        "summary": summary,
    }


def _normalize_record_value(value: str, record_type: Literal["A", "AAAA", "CNAME"]) -> str:
    cleaned = value.strip()
    if record_type in {"A", "AAAA"}:
        with contextlib.suppress(ValueError):
            return str(ipaddress.ip_address(cleaned))
    return cleaned.rstrip(".").lower()


def _normalize_resolver_entry(
    resolver_label: str,
    nameserver: str,
    port: int,
    raw: Mapping[str, Any],
    record_type: Literal["A", "AAAA", "CNAME"],
) -> dict[str, Any]:
    raw_records = raw.get("records") if raw.get("records") is not None else raw.get("ips", [])
    records = sorted(
        {
            _normalize_record_value(str(item), record_type)
            for item in (raw_records or [])
            if str(item).strip()
        }
    )
    raw_ttls = [int(t) for t in (raw.get("ttls") or []) if isinstance(t, int | float)]
    min_ttl_raw = raw.get("min_ttl")
    min_ttl = (
        int(min_ttl_raw)
        if isinstance(min_ttl_raw, int | float)
        else (min(raw_ttls) if raw_ttls else None)
    )
    rcode = int(raw["rcode"]) if isinstance(raw.get("rcode"), int | float) else 0
    rcode_name = str(raw.get("rcode_name") or _RCODE_NAMES.get(rcode, f"RCODE_{rcode}"))
    ok = bool(raw.get("ok", rcode in {0, 3}))
    return {
        "resolver": resolver_label,
        "nameserver": nameserver,
        "port": port,
        "ok": ok,
        "ips": records,
        "records": records,
        "ttls": raw_ttls,
        "min_ttl": min_ttl,
        "latency_ms": raw.get("latency_ms"),
        "rcode": rcode,
        "rcode_name": rcode_name,
        "answer_count": int(raw.get("answer_count", len(records))),
        "error": raw.get("error"),
    }


def _resolver_error_entry(
    resolver_label: str,
    nameserver: str,
    port: int,
    latency_ms: float,
    exc: Exception,
) -> dict[str, Any]:
    return {
        "resolver": resolver_label,
        "nameserver": nameserver,
        "port": port,
        "ok": False,
        "ips": [],
        "records": [],
        "ttls": [],
        "min_ttl": None,
        "latency_ms": latency_ms,
        "rcode": None,
        "rcode_name": None,
        "answer_count": 0,
        "error": str(exc) or type(exc).__name__,
    }


async def _query_single_resolver(
    query_fn: DnsWireQueryFn,
    params: DnsMultiResolverCompareParams,
    resolver_label: str,
) -> dict[str, Any]:
    nameserver, port = _split_resolver_host_port(resolver_label)
    start = time.perf_counter()
    try:
        raw = await _invoke_wire_query(
            query_fn,
            params.hostname,
            params.record_type,
            nameserver,
            port,
            "udp",
            params.timeout_seconds,
        )
    except (OSError, TimeoutError, ValueError, TypeError) as exc:
        return _resolver_error_entry(resolver_label, nameserver, port, _elapsed_ms(start), exc)
    if raw.get("latency_ms") is None:
        raw["latency_ms"] = _elapsed_ms(start)
    return _normalize_resolver_entry(resolver_label, nameserver, port, raw, params.record_type)


def _summarize_multi_resolver(
    params: DnsMultiResolverCompareParams,
    entries: list[dict[str, Any]],
    ctx: RunbookContext,
) -> dict[str, object]:
    succeeded = [item for item in entries if item["ok"]]
    failed = [item for item in entries if not item["ok"]]
    answer_sets = {tuple(item["records"]) for item in succeeded}
    non_empty_sets = {tuple(item["records"]) for item in succeeded if item["records"]}

    for item in entries:
        if item["ok"]:
            ctx.log(
                f"Resolver {item['resolver']}: records={item['records']} "
                f"min_ttl={item['min_ttl']} rtt={item['latency_ms']}ms"
            )
        else:
            ctx.log(f"Resolver {item['resolver']} failed: {item['error']}", level="WARNING")

    consistent = not failed and len(answer_sets) == 1
    drift_detected = len(answer_sets) > 1
    if failed and not succeeded:
        status = "error"
    elif drift_detected or (failed and succeeded):
        status = "drift" if drift_detected else "partial_error"
    elif not non_empty_sets:
        status = "empty"
    else:
        status = "consistent"

    summary = (
        f"{params.hostname} ({params.record_type}) consistent across "
        f"{len(succeeded)}/{len(entries)} resolver(s)"
        if consistent
        else f"{params.hostname} ({params.record_type}) status={status} across "
        f"{len(succeeded)}/{len(entries)} resolver(s)"
    )
    ctx.log(summary, level="INFO" if consistent else "WARNING")
    return {
        "hostname": params.hostname,
        "record_type": params.record_type,
        "resolvers": params.resolvers,
        "consistent": consistent,
        "drift_detected": drift_detected,
        "succeeded": len(succeeded),
        "failed": len(failed),
        "unique_answer_sets": [list(item) for item in sorted(answer_sets)],
        "results": entries,
        "status": status,
        "summary": summary,
    }


def _summarize_latency_probe(
    params: DnsAuthoritativeLatencyParams,
    latencies: list[float],
    errors: list[str],
    last_response: Mapping[str, Any] | None,
    ctx: RunbookContext,
) -> dict[str, object]:
    succeeded = len(latencies)
    failed = len(errors)
    min_ms = round(min(latencies), 2) if latencies else None
    avg_ms = round(sum(latencies) / len(latencies), 2) if latencies else None
    max_ms = round(max(latencies), 2) if latencies else None

    flags: dict[str, bool] | None = None
    rcode: int | None = None
    rcode_name: str | None = None
    answer_count = 0
    records: list[str] = []

    if last_response is not None:
        raw_flags = last_response.get("flags")
        if isinstance(raw_flags, Mapping):
            flags = {
                "AA": bool(raw_flags.get("AA", raw_flags.get("aa", False))),
                "TC": bool(raw_flags.get("TC", raw_flags.get("tc", False))),
                "RA": bool(raw_flags.get("RA", raw_flags.get("ra", False))),
            }
        rcode = (
            int(last_response["rcode"])
            if isinstance(last_response.get("rcode"), int | float)
            else None
        )
        rcode_name = (
            str(last_response.get("rcode_name"))
            if last_response.get("rcode_name") is not None
            else (_RCODE_NAMES.get(rcode, f"RCODE_{rcode}") if rcode is not None else None)
        )
        answer_count = int(last_response.get("answer_count") or 0)
        records = [str(item) for item in (last_response.get("records") or [])]

    if succeeded == 0:
        status = "unreachable"
    elif failed == 0 and rcode == 0:
        status = "healthy"
    else:
        status = "degraded"

    summary = (
        f"DNS {params.transport.upper()} {params.nameserver}:{params.port} "
        f"avg={avg_ms}ms rcode={rcode_name} answers={answer_count}"
        if succeeded > 0
        else f"DNS {params.transport.upper()} {params.nameserver}:{params.port} unreachable"
    )
    ctx.log(summary, level="INFO" if status == "healthy" else "WARNING")
    return {
        "hostname": params.hostname,
        "nameserver": params.nameserver,
        "port": params.port,
        "record_type": params.record_type,
        "transport": params.transport,
        "attempts": params.attempts,
        "succeeded": succeeded,
        "failed": failed,
        "min_ms": min_ms,
        "avg_ms": avg_ms,
        "max_ms": max_ms,
        "samples_ms": latencies,
        "flags": flags,
        "rcode": rcode,
        "rcode_name": rcode_name,
        "answer_count": answer_count,
        "records": records,
        "errors": errors,
        "status": status,
        "summary": summary,
    }


class Plugin(BasePlugin):
    """Single-file schema-driven runbook plugin for live DNS diagnostics."""

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._running = False
        self.lookup_fn: DnsLookupFn = socket.getaddrinfo
        self.dns_wire_query_fn: DnsWireQueryFn = _default_dns_wire_query
        self.registry = self._build_registry()
        self.router = create_runbook_router(self, self.registry)

    def _build_registry(self) -> RunbookRegistry:
        registry = RunbookRegistry(
            title="DNS Diagnostics",
            title_zh="DNS 诊断与核验",
            description=(
                "Compare system DNS resolution, detect multi-resolver propagation drift, "
                "and measure authoritative UDP/TCP DNS latency."
            ),
            description_zh=(
                "比对系统 DNS 解析结果、检测多解析器传播一致性漂移并测量权威 DNS 的 UDP/TCP 延迟。"
            ),
        )
        self._register_lookup_action(registry)
        self._register_multi_resolver_action(registry)
        self._register_authoritative_latency_action(registry)
        return registry

    def _register_lookup_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "dns.lookup_compare",
            "Compare DNS Resolution",
            title_zh="DNS 解析对比",
            description=(
                "Resolve A or AAAA records via the system resolver, measure RTT latency, "
                "and compare against expected IPs."
            ),
            description_zh="通过系统解析器查询 A 或 AAAA 记录、测量耗时并与预期 IP 列表进行比对。",
            risk="safe",
            minimum_role="viewer",
            confirm=False,
            preview_builder=_preview_lookup_compare,
        )
        async def lookup_compare(
            params: DnsLookupCompareParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(f"Querying {params.record_type} records for {params.hostname}")
            start = time.perf_counter()
            try:
                resolved_ips = await _resolve_ips(
                    self.lookup_fn,
                    params.hostname,
                    params.record_type,
                )
            except OSError as exc:
                return _lookup_error_result(params, _elapsed_ms(start), exc, ctx)
            latency_ms = _elapsed_ms(start)
            ctx.log(f"Resolved addresses: {', '.join(resolved_ips) or 'none'} ({latency_ms} ms)")
            return _compare_lookup_ips(params, resolved_ips, latency_ms, ctx)

    def _register_multi_resolver_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "dns.multi_resolver_compare",
            "Compare Multiple Resolvers",
            title_zh="多解析器传播对比",
            description=(
                "Query A, AAAA, or CNAME records in parallel across multiple resolvers "
                "to detect propagation drift."
            ),
            description_zh=(
                "并行向多个 DNS 解析器发起 UDP 查询, 对比记录与 TTL 以检测传播一致性漂移。"
            ),
            risk="safe",
            minimum_role="operator",
            confirm=False,
            preview_builder=_preview_multi_resolver,
        )
        async def multi_resolver_compare(
            params: DnsMultiResolverCompareParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(
                f"Querying {params.record_type} for {params.hostname} across "
                f"{', '.join(params.resolvers)}"
            )
            entries = await asyncio.gather(
                *[
                    _query_single_resolver(self.dns_wire_query_fn, params, resolver)
                    for resolver in params.resolvers
                ]
            )
            return _summarize_multi_resolver(params, list(entries), ctx)

    def _register_authoritative_latency_action(self, registry: RunbookRegistry) -> None:
        @registry.action(
            "dns.authoritative_latency",
            "Authoritative DNS Latency",
            title_zh="权威 DNS 延迟探测",
            description=(
                "Send direct UDP or TCP DNS queries to measure min/avg/max RTT, "
                "response flags (AA/TC/RA), RCODE, and answer count."
            ),
            description_zh="向指定域名服务器直连发起 UDP 或 TCP DNS 查询, 统计延迟与响应标志位。",
            risk="safe",
            minimum_role="operator",
            confirm=False,
            preview_builder=_preview_authoritative_latency,
        )
        async def authoritative_latency(
            params: DnsAuthoritativeLatencyParams,
            ctx: RunbookContext,
        ) -> dict[str, object]:
            ctx.log(
                f"Probing {params.nameserver}:{params.port} via {params.transport.upper()} "
                f"({params.hostname} {params.record_type}, attempts={params.attempts})"
            )
            latencies: list[float] = []
            errors: list[str] = []
            last_response: Mapping[str, Any] | None = None
            for attempt in range(1, params.attempts + 1):
                start = time.perf_counter()
                try:
                    resp = await _invoke_wire_query(
                        self.dns_wire_query_fn,
                        params.hostname,
                        params.record_type,
                        params.nameserver,
                        params.port,
                        params.transport,
                        params.timeout_seconds,
                    )
                except (OSError, TimeoutError, ValueError, TypeError) as exc:
                    err = f"attempt {attempt}: {exc or type(exc).__name__}"
                    errors.append(err)
                    ctx.log(f"Probe attempt {attempt} failed: {exc}", level="WARNING")
                    continue
                rtt_ms = (
                    round(float(resp["latency_ms"]), 2)
                    if isinstance(resp.get("latency_ms"), int | float)
                    else _elapsed_ms(start)
                )
                latencies.append(rtt_ms)
                last_response = resp
                ctx.log(
                    f"Attempt {attempt}: {rtt_ms} ms rcode={resp.get('rcode_name')} "
                    f"answers={resp.get('answer_count', 0)}"
                )
            return _summarize_latency_probe(params, latencies, errors, last_response, ctx)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")

    async def _on_start(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        self._running = True

    async def _on_stop(self) -> None:
        self._running = False

    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(
            status=HealthStatus.HEALTHY if self._running else HealthStatus.DEGRADED,
            details={"running": self._running},
        )
