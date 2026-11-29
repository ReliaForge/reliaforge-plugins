"""Pure-Python Hubble Relay HTTP/2 gRPC client, Cilium protobuf codecs, and flow map builder."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import re
import ssl
import struct
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

import h2.config
import h2.connection
import h2.events
import h2.exceptions
from pydantic import BaseModel, ConfigDict

FlowMapSource = Literal["hubble", "k8s_tempo", "none"]
FlowNodeRole = Literal["ingress", "service", "external"]
FlowEdgeHealth = Literal["healthy", "warning", "dropped"]
FlowVerdict = Literal[
    "FORWARDED",
    "DROPPED",
    "ERROR",
    "AUDIT",
    "REDIRECTED",
    "TRACED",
    "TRANSLATED",
    "UNKNOWN",
]

_VERDICT_NAMES: dict[int, FlowVerdict] = {
    0: "UNKNOWN",
    1: "FORWARDED",
    2: "DROPPED",
    3: "ERROR",
    4: "AUDIT",
    5: "REDIRECTED",
    6: "TRACED",
    7: "TRANSLATED",
}

_TRAFFIC_DIRECTIONS: dict[int, str] = {
    0: "UNKNOWN",
    1: "INGRESS",
    2: "EGRESS",
}

_L7_TYPES: dict[int, str] = {
    0: "UNKNOWN",
    1: "REQUEST",
    2: "RESPONSE",
    3: "SAMPLE",
}

_DROP_REASON_DESC: dict[int, str] = {
    133: "POLICY_DENIED",
    134: "INVALID_PACKET_DROPPED",
    136: "CT_MISSING_TCP_ACK_FLAG",
    151: "STALE_OR_UNROUTABLE_IP",
    158: "SERVICE_BACKEND_NOT_FOUND",
    163: "UNKNOWN_CONNECTION_TRACKING_STATE",
    169: "FIB_LOOKUP_FAILED",
    171: "INVALID_IDENTITY",
    181: "POLICY_DENY",
    196: "TTL_EXCEEDED",
    198: "DROP_RATE_LIMITED",
}

_DNS_RCODE_NAMES: dict[int, str] = {
    0: "NOERROR",
    1: "FORMERR",
    2: "SERVFAIL",
    3: "NXDOMAIN",
    4: "NOTIMP",
    5: "REFUSED",
}

_TLS_HUBBLE_SCHEMES = frozenset({"grpcs", "https"})
_SYSTEM_NAMESPACES = frozenset({"kube-system", "monitoring"})
_SYSTEM_NOISE_TOKENS = (
    "prometheus",
    "kube-state-metrics",
    "node-exporter",
    "hubble-relay",
    "hubble-ui",
    "cilium",
    "metrics-server",
    "kube-apiserver",
)
_INGRESS_TOKENS = (
    "world",
    "gateway",
    "ingress",
    "traefik",
    "envoy",
    "cilium-ingress",
)
_EXTERNAL_INFRA_TOKENS = (
    "coredns",
    "kube-dns",
    "postgres",
    "postgresql",
    "redis",
    "valkey",
    "mysql",
    "mariadb",
    "mongo",
    "loki",
    "prometheus",
    "tempo",
    "alertmanager",
    "kube-apiserver",
)
_POD_REPLICA_HASH_RE = re.compile(r"^(.+)-[a-f0-9]{6,10}-[a-z0-9]{5}$")
_POD_ORDINAL_RE = re.compile(r"^(.+)-\d+$")
_POD_HASH_RE = re.compile(r"^(.+)-[a-z0-9]{5}$")
_TCP_FLAG_NAMES: tuple[tuple[int, str], ...] = (
    (1, "FIN"),
    (2, "SYN"),
    (3, "RST"),
    (4, "PSH"),
    (5, "ACK"),
    (6, "URG"),
)
_MAX_RECENT_FLOWS = 200
_MAX_NODE_PODS = 50


class FlowMapSummary(BaseModel):
    """Aggregate flow map metrics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total_flows: int
    forwarded: int
    dropped: int
    error: int
    anomalies: int
    services_count: int
    edges_count: int
    hidden_noise_flows: int


class FlowMapNode(BaseModel):
    """Service, ingress, or external node in the service flow graph."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    namespace: str
    workload: str | None
    role: FlowNodeRole
    ports: list[int]
    total_flows: int
    forwarded: int
    dropped: int
    error: int
    anomalies: int
    pod_names: list[str]
    is_system: bool


class FlowMapEdge(BaseModel):
    """Directed edge aggregated across observed flows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    source: str
    target: str
    protocol: str
    ports: list[int]
    total_flows: int
    forwarded: int
    dropped: int
    error: int
    anomalies: int
    health: FlowEdgeHealth
    top_drop_reason: str | None
    l7_protocols: list[str]


class FlowRecord(BaseModel):
    """Individual observed network flow record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    timestamp: str
    source_id: str
    source_label: str
    source_namespace: str
    source_pod: str | None
    dest_id: str
    dest_label: str
    dest_namespace: str
    dest_pod: str | None
    dest_port: int | None
    protocol: str
    tcp_flags: list[str]
    verdict: FlowVerdict
    drop_reason: str | None
    l7_summary: str | None
    is_anomaly: bool
    is_system_noise: bool


class ServiceFlowMapResponse(BaseModel):
    """Unified Service Flow Map payload from Hubble eBPF or K8s+Tempo fallback."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    source: FlowMapSource
    namespaces: list[str]
    summary: FlowMapSummary
    nodes: list[FlowMapNode]
    edges: list[FlowMapEdge]
    recent_flows: list[FlowRecord]
    error: str | None = None


@dataclass(frozen=True)
class HubbleServerStatus:
    """Decoded observer.ServerStatusResponse fields."""

    num_flows: int = 0
    max_flows: int = 0
    version: str = ""


@dataclass(frozen=True)
class HubbleEndpoint:
    """Decoded flow.Endpoint fields."""

    id: int = 0
    identity: int = 0
    namespace: str = ""
    labels: list[str] = field(default_factory=list)
    pod_name: str = ""
    workloads: list[tuple[str, str]] = field(default_factory=list)
    cluster_name: str = ""


@dataclass(frozen=True)
class ParsedHubbleFlow:
    """Decoded flow.Flow record ready for service graph aggregation."""

    uuid: str
    timestamp: str
    verdict: FlowVerdict
    drop_reason: str | None
    ip_source: str
    ip_destination: str
    protocol: str
    source_port: int | None
    dest_port: int | None
    tcp_flags: list[str]
    source: HubbleEndpoint
    destination: HubbleEndpoint
    source_service: tuple[str, str] | None
    destination_service: tuple[str, str] | None
    source_names: list[str]
    destination_names: list[str]
    node_name: str
    traffic_direction: str
    is_reply: bool | None
    l7_type: str | None
    l7_protocol: str | None
    l7_summary: str | None
    http_code: int | None
    dns_rcode: int | None


@runtime_checkable
class HubbleClientProtocol(Protocol):
    """Protocol satisfied by HubbleRelayClient and test doubles."""

    async def check_health(self) -> bool: ...

    async def get_flows(self, limit: int = 1500) -> list[ParsedHubbleFlow]: ...


class HubbleClientError(Exception):
    """Raised when a Hubble Relay gRPC over HTTP/2 request fails."""


def encode_varint(value: int) -> bytes:
    """Encode an integer as a little-endian base-128 protobuf varint."""

    remaining = value & 0xFFFFFFFFFFFFFFFF if value < 0 else value
    out = bytearray()
    while True:
        byte = remaining & 0x7F
        remaining >>= 7
        if remaining:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Decode a protobuf varint starting at offset, returning (value, next_offset)."""

    result = 0
    shift = 0
    pos = offset
    end = len(data)
    while pos < end:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise ValueError("Protobuf varint exceeds 64-bit bounds")
    raise ValueError("Truncated protobuf varint")


def encode_zigzag(value: int) -> int:
    """Encode a signed integer with protobuf zigzag mapping."""

    return (value << 1) ^ (value >> 63)


def decode_zigzag(value: int) -> int:
    """Decode a protobuf zigzag-encoded unsigned integer."""

    return (value >> 1) ^ -(value & 1)


def encode_tag(field_number: int, wire_type: int) -> bytes:
    """Encode a protobuf field tag."""

    return encode_varint((field_number << 3) | wire_type)


def encode_uint64_field(field_number: int, value: int) -> bytes:
    """Encode a proto3 uint64 field (omitted if zero)."""

    if value == 0:
        return b""
    return encode_tag(field_number, 0) + encode_varint(value)


def encode_bool_field(field_number: int, value: bool) -> bytes:
    """Encode a proto3 bool field (omitted if False)."""

    if not value:
        return b""
    return encode_tag(field_number, 0) + b"\x01"


def encode_bytes_field(field_number: int, value: bytes) -> bytes:
    """Encode a length-delimited bytes or submessage field."""

    return encode_tag(field_number, 2) + encode_varint(len(value)) + value


def encode_string_field(field_number: int, value: str) -> bytes:
    """Encode a UTF-8 string field (omitted if empty)."""

    if not value:
        return b""
    return encode_bytes_field(field_number, value.encode("utf-8"))


def iter_proto_fields(data: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """Iterate (field_number, wire_type, payload) tuples from raw protobuf wire bytes."""

    pos = 0
    end = len(data)
    while pos < end:
        tag, pos = decode_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num <= 0:
            raise ValueError("Invalid protobuf field number 0")
        if wire_type == 0:
            val, pos = decode_varint(data, pos)
            yield field_num, wire_type, val
        elif wire_type == 1:
            if pos + 8 > end:
                raise ValueError("Truncated 64-bit protobuf field")
            yield field_num, wire_type, data[pos : pos + 8]
            pos += 8
        elif wire_type == 2:
            length, pos = decode_varint(data, pos)
            if pos + length > end:
                raise ValueError("Truncated length-delimited protobuf field")
            yield field_num, wire_type, data[pos : pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > end:
                raise ValueError("Truncated 32-bit protobuf field")
            yield field_num, wire_type, data[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")


def _expect_int(val: int | bytes) -> int:
    if isinstance(val, int):
        return val
    raise ValueError("Expected protobuf varint value")


def _expect_bytes(val: int | bytes) -> bytes:
    if isinstance(val, bytes):
        return val
    raise ValueError("Expected protobuf length-delimited value")


def _expect_str(val: int | bytes) -> str:
    return _expect_bytes(val).decode("utf-8", errors="replace")


def encode_server_status_request() -> bytes:
    """Encode observer.ServerStatusRequest (empty message)."""

    return b""


def encode_get_flows_request(
    number: int = 1500,
    *,
    follow: bool = False,
    first: bool = False,
) -> bytes:
    """Encode observer.GetFlowsRequest (number=1, follow=3, first=9)."""

    parts = [
        encode_uint64_field(1, max(0, number)),
        encode_bool_field(3, follow),
        encode_bool_field(9, first),
    ]
    return b"".join(parts)


def decode_server_status_response(data: bytes) -> HubbleServerStatus:
    """Decode observer.ServerStatusResponse."""

    num_flows = 0
    max_flows = 0
    version = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            num_flows = _expect_int(raw)
        elif field_num == 2 and wire_type == 0:
            max_flows = _expect_int(raw)
        elif field_num == 8 and wire_type == 2:
            version = _expect_str(raw)
    return HubbleServerStatus(num_flows=num_flows, max_flows=max_flows, version=version)


def _decode_timestamp_proto(data: bytes) -> str:
    seconds = 0
    nanos = 0
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            seconds = _expect_int(raw)
        elif field_num == 2 and wire_type == 0:
            nanos = _expect_int(raw)
    if seconds <= 0 and nanos <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(seconds, tz=UTC).replace(
            microsecond=(nanos // 1000) % 1_000_000
        )
    except (OSError, OverflowError, ValueError):
        return ""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _decode_ip_proto(data: bytes) -> tuple[str, str]:
    source = ""
    destination = ""
    source_xlated = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if wire_type != 2:
            continue
        if field_num == 1:
            source = _expect_str(raw)
        elif field_num == 2:
            destination = _expect_str(raw)
        elif field_num == 5:
            source_xlated = _expect_str(raw)
    return source or source_xlated, destination


def _decode_tcp_flags(data: bytes) -> list[str]:
    active: set[int] = set()
    for field_num, wire_type, raw in iter_proto_fields(data):
        if wire_type == 0 and _expect_int(raw) != 0:
            active.add(field_num)
    return [name for bit, name in _TCP_FLAG_NAMES if bit in active]


def _decode_port_pair(data: bytes) -> tuple[int | None, int | None, list[str]]:
    src_port: int | None = None
    dst_port: int | None = None
    flags: list[str] = []
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            src_port = _expect_int(raw)
        elif field_num == 2 and wire_type == 0:
            dst_port = _expect_int(raw)
        elif field_num == 3 and wire_type == 2:
            flags = _decode_tcp_flags(_expect_bytes(raw))
    return src_port, dst_port, flags


def _decode_layer4_proto(data: bytes) -> tuple[str, int | None, int | None, list[str]]:
    for field_num, wire_type, raw in iter_proto_fields(data):
        if wire_type != 2:
            continue
        if field_num == 1:
            src_port, dst_port, flags = _decode_port_pair(_expect_bytes(raw))
            return "TCP", src_port, dst_port, flags
        if field_num == 2:
            src_port, dst_port, _ = _decode_port_pair(_expect_bytes(raw))
            return "UDP", src_port, dst_port, []
        if field_num == 3:
            return "ICMPv4", None, None, []
        if field_num == 4:
            return "ICMPv6", None, None, []
    return "UNKNOWN", None, None, []


def _decode_workload_proto(data: bytes) -> tuple[str, str]:
    name = ""
    kind = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if wire_type != 2:
            continue
        if field_num == 1:
            name = _expect_str(raw)
        elif field_num == 2:
            kind = _expect_str(raw)
    return name, kind


def _decode_endpoint_proto(data: bytes) -> HubbleEndpoint:
    ep_id = 0
    identity = 0
    namespace = ""
    labels: list[str] = []
    pod_name = ""
    workloads: list[tuple[str, str]] = []
    cluster_name = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            ep_id = _expect_int(raw)
        elif field_num == 2 and wire_type == 0:
            identity = _expect_int(raw)
        elif field_num == 3 and wire_type == 2:
            namespace = _expect_str(raw)
        elif field_num == 4 and wire_type == 2:
            labels.append(_expect_str(raw))
        elif field_num == 5 and wire_type == 2:
            pod_name = _expect_str(raw)
        elif field_num == 6 and wire_type == 2:
            wk_name, wk_kind = _decode_workload_proto(_expect_bytes(raw))
            if wk_name or wk_kind:
                workloads.append((wk_name, wk_kind))
        elif field_num == 7 and wire_type == 2:
            cluster_name = _expect_str(raw)
    return HubbleEndpoint(
        id=ep_id,
        identity=identity,
        namespace=namespace,
        labels=labels,
        pod_name=pod_name,
        workloads=workloads,
        cluster_name=cluster_name,
    )


def _decode_service_proto(data: bytes) -> tuple[str, str] | None:
    name = ""
    namespace = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if wire_type != 2:
            continue
        if field_num == 1:
            name = _expect_str(raw)
        elif field_num == 2:
            namespace = _expect_str(raw)
    if not name and not namespace:
        return None
    return (namespace, name)


def _decode_dns_proto(data: bytes) -> tuple[str, int]:
    query = ""
    rcode = 0
    qtypes: list[str] = []
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 2:
            query = _expect_str(raw)
        elif field_num == 6 and wire_type == 0:
            rcode = _expect_int(raw)
        elif field_num == 7 and wire_type == 2:
            qtypes.append(_expect_str(raw))
    qtype_text = f" {','.join(qtypes)}" if qtypes else ""
    rcode_name = _DNS_RCODE_NAMES.get(rcode, f"RCODE_{rcode}")
    target = query.rstrip(".") if query else "query"
    return f"DNS{qtype_text} {target} ({rcode_name})", rcode


def _decode_http_proto(data: bytes) -> tuple[str, int | None]:
    code = 0
    method = ""
    url = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            code = _expect_int(raw)
        elif field_num == 2 and wire_type == 2:
            method = _expect_str(raw)
        elif field_num == 3 and wire_type == 2:
            url = _expect_str(raw)
    parts = [part for part in (method, url) if part]
    base = f"HTTP {' '.join(parts)}".strip()
    if code > 0:
        return f"{base} -> {code}".strip(), code
    return base or "HTTP", None


def _decode_layer7_proto(
    data: bytes,
) -> tuple[str | None, str | None, str | None, int | None, int | None]:
    l7_type: str | None = None
    l7_protocol: str | None = None
    l7_summary: str | None = None
    http_code: int | None = None
    dns_rcode: int | None = None
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            l7_type = _L7_TYPES.get(_expect_int(raw), "UNKNOWN")
        elif field_num == 100 and wire_type == 2:
            l7_protocol = "DNS"
            l7_summary, dns_rcode = _decode_dns_proto(_expect_bytes(raw))
        elif field_num == 101 and wire_type == 2:
            l7_protocol = "HTTP"
            l7_summary, http_code = _decode_http_proto(_expect_bytes(raw))
    return l7_type, l7_protocol, l7_summary, http_code, dns_rcode


def _decode_bool_value_proto(data: bytes) -> bool:
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 0:
            return _expect_int(raw) != 0
    return False


def _resolve_drop_reason(
    verdict: FlowVerdict,
    drop_reason_code: int,
    drop_reason_desc: int,
    ext_drop_reason: str,
) -> str | None:
    if drop_reason_desc != 0:
        return _DROP_REASON_DESC.get(drop_reason_desc, f"DROP_REASON_{drop_reason_desc}")
    if ext_drop_reason:
        return ext_drop_reason
    if drop_reason_code != 0:
        return _DROP_REASON_DESC.get(drop_reason_code, f"DROP_CODE_{drop_reason_code}")
    if verdict in {"DROPPED", "ERROR"}:
        return None
    return None


@dataclass
class _FlowBuilder:
    timestamp: str = ""
    verdict: FlowVerdict = "UNKNOWN"
    drop_reason_code: int = 0
    drop_reason_desc: int = 0
    ext_drop_reason: str = ""
    ip_source: str = ""
    ip_destination: str = ""
    protocol: str = "UNKNOWN"
    source_port: int | None = None
    dest_port: int | None = None
    tcp_flags: list[str] = field(default_factory=list)
    source: HubbleEndpoint = field(default_factory=HubbleEndpoint)
    destination: HubbleEndpoint = field(default_factory=HubbleEndpoint)
    source_service: tuple[str, str] | None = None
    destination_service: tuple[str, str] | None = None
    source_names: list[str] = field(default_factory=list)
    destination_names: list[str] = field(default_factory=list)
    node_name: str = ""
    traffic_direction: str = "UNKNOWN"
    is_reply: bool | None = None
    l7_type: str | None = None
    l7_protocol: str | None = None
    l7_summary: str | None = None
    http_code: int | None = None
    dns_rcode: int | None = None
    uuid: str = ""


def _apply_flow_varint(
    builder: _FlowBuilder,
    field_num: int,
    raw: int | bytes,
) -> bool:
    code = _expect_int(raw)
    if field_num == 2:
        builder.verdict = _VERDICT_NAMES.get(code, "UNKNOWN")
    elif field_num == 3:
        builder.drop_reason_code = code
    elif field_num == 22:
        builder.traffic_direction = _TRAFFIC_DIRECTIONS.get(code, "UNKNOWN")
    elif field_num == 25:
        builder.drop_reason_desc = code
    elif field_num == 43 and code != 0:
        builder.ext_drop_reason = _DROP_REASON_DESC.get(code, f"EXT_DROP_{code}")
    else:
        return field_num == 43
    return True


def _apply_flow_text(
    builder: _FlowBuilder,
    field_num: int,
    raw: int | bytes,
) -> bool:
    text = _expect_str(raw)
    if field_num == 11:
        builder.node_name = text
    elif field_num == 13:
        builder.source_names.append(text)
    elif field_num == 14:
        builder.destination_names.append(text)
    elif field_num == 34:
        builder.uuid = text
    elif field_num == 43:
        builder.ext_drop_reason = text
    else:
        return False
    return True


def _apply_flow_scalar_or_text(
    builder: _FlowBuilder,
    field_num: int,
    wire_type: int,
    raw: int | bytes,
) -> bool:
    if wire_type == 0:
        return _apply_flow_varint(builder, field_num, raw)
    if wire_type == 2 and field_num in {11, 13, 14, 34, 43}:
        return _apply_flow_text(builder, field_num, raw)
    return False


def _apply_flow_submessage(builder: _FlowBuilder, field_num: int, payload: bytes) -> None:
    if field_num == 1:
        builder.timestamp = _decode_timestamp_proto(payload)
    elif field_num == 5:
        builder.ip_source, builder.ip_destination = _decode_ip_proto(payload)
    elif field_num == 6:
        (
            builder.protocol,
            builder.source_port,
            builder.dest_port,
            builder.tcp_flags,
        ) = _decode_layer4_proto(payload)
    elif field_num == 8:
        builder.source = _decode_endpoint_proto(payload)
    elif field_num == 9:
        builder.destination = _decode_endpoint_proto(payload)
    elif field_num == 15:
        (
            builder.l7_type,
            builder.l7_protocol,
            builder.l7_summary,
            builder.http_code,
            builder.dns_rcode,
        ) = _decode_layer7_proto(payload)
    elif field_num == 20:
        builder.source_service = _decode_service_proto(payload)
    elif field_num == 21:
        builder.destination_service = _decode_service_proto(payload)
    elif field_num == 26:
        builder.is_reply = _decode_bool_value_proto(payload)


def decode_flow(
    data: bytes,
    *,
    fallback_node_name: str = "",
    fallback_timestamp: str = "",
) -> ParsedHubbleFlow:
    """Decode a Cilium flow.Flow protobuf message."""

    builder = _FlowBuilder()
    for field_num, wire_type, raw in iter_proto_fields(data):
        if _apply_flow_scalar_or_text(builder, field_num, wire_type, raw):
            continue
        if wire_type == 2 and field_num in {1, 5, 6, 8, 9, 15, 20, 21, 26}:
            _apply_flow_submessage(builder, field_num, _expect_bytes(raw))

    drop_reason = _resolve_drop_reason(
        builder.verdict,
        builder.drop_reason_code,
        builder.drop_reason_desc,
        builder.ext_drop_reason,
    )
    return ParsedHubbleFlow(
        uuid=builder.uuid,
        timestamp=builder.timestamp or fallback_timestamp,
        verdict=builder.verdict,
        drop_reason=drop_reason,
        ip_source=builder.ip_source,
        ip_destination=builder.ip_destination,
        protocol=builder.protocol,
        source_port=builder.source_port,
        dest_port=builder.dest_port,
        tcp_flags=builder.tcp_flags,
        source=builder.source,
        destination=builder.destination,
        source_service=builder.source_service,
        destination_service=builder.destination_service,
        source_names=builder.source_names,
        destination_names=builder.destination_names,
        node_name=builder.node_name or fallback_node_name,
        traffic_direction=builder.traffic_direction,
        is_reply=builder.is_reply,
        l7_type=builder.l7_type,
        l7_protocol=builder.l7_protocol,
        l7_summary=builder.l7_summary,
        http_code=builder.http_code,
        dns_rcode=builder.dns_rcode,
    )


def decode_get_flows_response(data: bytes) -> ParsedHubbleFlow | None:
    """Decode observer.GetFlowsResponse, returning None for non-flow notifications."""

    flow_bytes: bytes | None = None
    node_name = ""
    fallback_ts = ""
    for field_num, wire_type, raw in iter_proto_fields(data):
        if field_num == 1 and wire_type == 2:
            flow_bytes = _expect_bytes(raw)
        elif field_num == 1000 and wire_type == 2:
            node_name = _expect_str(raw)
        elif field_num == 1001 and wire_type == 2:
            fallback_ts = _decode_timestamp_proto(_expect_bytes(raw))
    if flow_bytes is None:
        return None
    return decode_flow(
        flow_bytes,
        fallback_node_name=node_name,
        fallback_timestamp=fallback_ts,
    )


def parse_hubble_relay_target(url: str) -> tuple[str, int, bool]:
    """Parse normalized Hubble Relay URL into (host, port, use_tls)."""

    cleaned = url.strip().rstrip("/")
    has_scheme = "://" in cleaned
    candidate = cleaned if has_scheme else f"grpc://{cleaned}"
    parsed = urlsplit(candidate)
    host = parsed.hostname or ""
    port = parsed.port
    if not host or port is None:
        raise ValueError("Invalid Hubble Relay target")
    use_tls = has_scheme and parsed.scheme.lower() in _TLS_HUBBLE_SCHEMES
    return host, port, use_tls


def _build_h2_ssl_context(verify_tls: bool, ca_bundle_path: str | None) -> ssl.SSLContext:
    if verify_tls:
        ctx = ssl.create_default_context(cafile=ca_bundle_path)
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ctx.set_alpn_protocols(["h2"])
    return ctx


def _frame_grpc_message(payload: bytes) -> bytes:
    return struct.pack(">BI", 0, len(payload)) + payload


def _unpack_grpc_frames(raw_body: bytes) -> list[bytes]:
    frames: list[bytes] = []
    offset = 0
    total = len(raw_body)
    while offset + 5 <= total:
        compressed, length = struct.unpack_from(">BI", raw_body, offset)
        offset += 5
        if offset + length > total:
            raise HubbleClientError("Truncated gRPC response frame")
        chunk = raw_body[offset : offset + length]
        offset += length
        if compressed == 0:
            frames.append(chunk)
        elif compressed == 1:
            frames.append(gzip.decompress(chunk))
        else:
            raise HubbleClientError(f"Unsupported gRPC compression flag: {compressed}")
    if offset != total:
        raise HubbleClientError("Trailing incomplete gRPC frame header")
    return frames


def _headers_to_dict(raw_headers: Sequence[tuple[bytes | str, bytes | str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_k, raw_v in raw_headers:
        k = raw_k.decode("utf-8", errors="replace") if isinstance(raw_k, bytes) else str(raw_k)
        v = raw_v.decode("utf-8", errors="replace") if isinstance(raw_v, bytes) else str(raw_v)
        out[k.lower()] = v
    return out


class HubbleRelayClient:
    """Async HTTP/2 gRPC client for Cilium Hubble Relay."""

    def __init__(
        self,
        target_url: str,
        *,
        timeout: float = 4.0,
        verify_tls: bool = True,
        ca_bundle_path: str | None = None,
    ) -> None:
        self._host, self._port, self._use_tls = parse_hubble_relay_target(target_url)
        self._timeout = timeout
        self._verify_tls = verify_tls
        self._ca_bundle_path = ca_bundle_path

    async def check_health(self) -> bool:
        """Probe /observer.Observer/ServerStatus and return True when reachable."""

        try:
            frames = await self._grpc_call(
                "/observer.Observer/ServerStatus",
                encode_server_status_request(),
            )
            if frames:
                decode_server_status_response(frames[0])
            return True
        except Exception:
            return False

    async def get_flows(self, limit: int = 1500) -> list[ParsedHubbleFlow]:
        """Fetch up to `limit` buffered flows via /observer.Observer/GetFlows."""

        clamped_limit = max(1, min(5000, limit))
        req_bytes = encode_get_flows_request(number=clamped_limit, follow=False)
        frames = await self._grpc_call("/observer.Observer/GetFlows", req_bytes)
        flows: list[ParsedHubbleFlow] = []
        for frame in frames:
            parsed = decode_get_flows_response(frame)
            if parsed is not None:
                flows.append(parsed)
        return flows

    async def _grpc_call(self, path: str, request_payload: bytes) -> list[bytes]:
        ssl_ctx = (
            _build_h2_ssl_context(self._verify_tls, self._ca_bundle_path) if self._use_tls else None
        )
        async with asyncio.timeout(self._timeout):
            reader, writer = await asyncio.open_connection(
                self._host,
                self._port,
                ssl=ssl_ctx,
            )
            try:
                raw_body = await self._run_h2_exchange(reader, writer, path, request_payload)
            finally:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
        return _unpack_grpc_frames(raw_body)

    async def _run_h2_exchange(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        path: str,
        request_payload: bytes,
    ) -> bytes:
        conn = h2.connection.H2Connection(
            config=h2.config.H2Configuration(client_side=True, header_encoding="utf-8")
        )
        conn.initiate_connection()
        stream_id = conn.get_next_available_stream_id()
        host_header = f"[{self._host}]" if ":" in self._host else self._host
        headers = [
            (":method", "POST"),
            (":path", path),
            (":scheme", "https" if self._use_tls else "http"),
            (":authority", f"{host_header}:{self._port}"),
            ("content-type", "application/grpc"),
            ("te", "trailers"),
            ("grpc-encoding", "identity"),
            ("user-agent", "reliaforge-hubble/1.0"),
        ]
        conn.send_headers(stream_id, headers)
        conn.send_data(stream_id, _frame_grpc_message(request_payload), end_stream=True)
        writer.write(conn.data_to_send())
        await writer.drain()
        return await self._read_h2_response(reader, writer, conn, stream_id)

    async def _read_h2_response(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        conn: h2.connection.H2Connection,
        stream_id: int,
    ) -> bytes:
        body = bytearray()
        meta: dict[str, str] = {}
        stream_ended = False
        while not stream_ended:
            chunk = await reader.read(65536)
            if not chunk:
                break
            events = conn.receive_data(chunk)
            stream_ended = self._process_h2_events(conn, events, stream_id, body, meta)
            outbound = conn.data_to_send()
            if outbound:
                writer.write(outbound)
                await writer.drain()
        self._validate_grpc_status(meta)
        return bytes(body)

    @staticmethod
    def _process_h2_events(
        conn: h2.connection.H2Connection,
        events: list[h2.events.Event],
        stream_id: int,
        body: bytearray,
        meta: dict[str, str],
    ) -> bool:
        ended = False
        for event in events:
            if isinstance(event, h2.events.ResponseReceived) and event.stream_id == stream_id:
                meta.update(_headers_to_dict(event.headers))
            elif isinstance(event, h2.events.DataReceived) and event.stream_id == stream_id:
                body.extend(event.data)
                if event.flow_controlled_length > 0:
                    conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            elif isinstance(event, h2.events.TrailersReceived) and event.stream_id == stream_id:
                meta.update(_headers_to_dict(event.headers))
            elif isinstance(event, h2.events.StreamEnded) and event.stream_id == stream_id:
                ended = True
            elif isinstance(event, h2.events.StreamReset) and event.stream_id == stream_id:
                raise HubbleClientError(f"gRPC stream reset (code={event.error_code})")
            elif isinstance(event, h2.events.ConnectionTerminated):
                if not ended:
                    raise HubbleClientError(f"HTTP/2 connection closed (code={event.error_code})")
        return ended

    @staticmethod
    def _validate_grpc_status(meta: Mapping[str, str]) -> None:
        http_status = meta.get(":status")
        if http_status and http_status != "200":
            raise HubbleClientError(f"Hubble Relay returned HTTP {http_status}")
        grpc_status = meta.get("grpc-status")
        if grpc_status is not None and grpc_status != "0":
            msg = meta.get("grpc-message", "")
            detail = f"grpc-status={grpc_status}" + (f" ({msg})" if msg else "")
            raise HubbleClientError(detail)


@dataclass(frozen=True)
class _EndpointIdentity:
    node_id: str
    label: str
    namespace: str
    workload: str | None
    pod: str | None
    is_external_ref: bool


def _label_value(labels: Sequence[str], keys: tuple[str, ...]) -> str:
    for item in labels:
        if "=" not in item:
            continue
        raw_k, raw_v = item.split("=", 1)
        clean_k = raw_k.removeprefix("k8s:")
        if clean_k in keys and raw_v.strip():
            return raw_v.strip()
    return ""


def _infer_workload_from_pod(pod_name: str) -> str:
    if not pod_name:
        return ""
    for pattern in (_POD_REPLICA_HASH_RE, _POD_ORDINAL_RE, _POD_HASH_RE):
        matched = pattern.match(pod_name)
        if matched:
            return matched.group(1)
    return pod_name


def _resolve_endpoint_identity(
    ep: HubbleEndpoint,
    *,
    service: tuple[str, str] | None,
    names: Sequence[str],
    ip: str,
    node_name: str,
    is_source: bool,
) -> _EndpointIdentity:
    label_set = set(ep.labels)
    if "reserved:kube-apiserver" in label_set or ep.identity == 7:
        return _EndpointIdentity(
            node_id="kube-system/kube-apiserver",
            label="kube-apiserver",
            namespace="kube-system",
            workload="kube-apiserver",
            pod=None,
            is_external_ref=False,
        )
    if "reserved:ingress" in label_set or ep.identity == 8:
        return _EndpointIdentity(
            node_id="kube-system/cilium-ingress",
            label="cilium-ingress",
            namespace="kube-system",
            workload="cilium-ingress",
            pod=ep.pod_name or None,
            is_external_ref=False,
        )
    if "reserved:host" in label_set or ep.identity == 1:
        host_label = node_name or "host"
        return _EndpointIdentity(
            node_id=f"host/{host_label}",
            label=host_label,
            namespace="host",
            workload=None,
            pod=None,
            is_external_ref=False,
        )
    if (
        "reserved:world" in label_set
        or ep.identity == 2
        or (not ep.namespace and not ep.pod_name and not ep.workloads and service is None)
    ):
        return _resolve_world_identity(names=names, ip=ip, is_source=is_source)

    ns = ep.namespace or (service[0] if service else "") or "default"
    wk_name = ep.workloads[0][0] if ep.workloads else ""
    if not wk_name and service is not None and service[1]:
        wk_name = service[1]
    if not wk_name:
        wk_name = _label_value(
            ep.labels,
            ("app.kubernetes.io/name", "app", "k8s-app"),
        )
    if not wk_name:
        wk_name = _infer_workload_from_pod(ep.pod_name) or ip or "unknown"
    return _EndpointIdentity(
        node_id=f"{ns}/{wk_name}",
        label=wk_name,
        namespace=ns,
        workload=wk_name,
        pod=ep.pod_name or None,
        is_external_ref=False,
    )


def _resolve_world_identity(
    *,
    names: Sequence[str],
    ip: str,
    is_source: bool,
) -> _EndpointIdentity:
    if is_source and not names:
        return _EndpointIdentity(
            node_id="ext:world",
            label="World / Internet",
            namespace="external",
            workload=None,
            pod=None,
            is_external_ref=True,
        )
    target = (names[0].rstrip(".") if names else "") or ip or "world"
    return _EndpointIdentity(
        node_id=f"ext:{target}",
        label=target,
        namespace="external",
        workload=None,
        pod=None,
        is_external_ref=True,
    )


def _is_system_actor(ep: _EndpointIdentity) -> bool:
    if ep.namespace in _SYSTEM_NAMESPACES or ep.namespace == "host":
        return True
    lower = ep.label.lower()
    return any(token in lower for token in _SYSTEM_NOISE_TOKENS)


def _is_flow_system_noise(
    src: _EndpointIdentity,
    dst: _EndpointIdentity,
    verdict: FlowVerdict,
) -> bool:
    if verdict in {"DROPPED", "ERROR"}:
        return False
    if src.namespace in _SYSTEM_NAMESPACES and dst.namespace in _SYSTEM_NAMESPACES:
        return True
    if src.namespace == "host" or dst.namespace == "host":
        return True
    src_lower = src.label.lower()
    if any(token in src_lower for token in _SYSTEM_NOISE_TOKENS):
        return True
    return dst.namespace in _SYSTEM_NAMESPACES and any(
        token in dst.label.lower()
        for token in ("hubble-relay", "cilium", "metrics-server", "kube-state-metrics")
    )


def _is_flow_anomaly(flow: ParsedHubbleFlow) -> bool:
    return (
        flow.verdict in {"DROPPED", "ERROR"}
        or "RST" in flow.tcp_flags
        or (flow.dns_rcode is not None and flow.dns_rcode != 0)
        or (flow.http_code is not None and flow.http_code >= 500)
    )


def _classify_node_role(
    ident: _EndpointIdentity,
    *,
    seen_as_source: bool,
    seen_as_dest: bool,
) -> FlowNodeRole:
    lower = ident.label.lower()
    if ident.node_id == "ext:world":
        return "ingress"
    if ident.is_external_ref:
        return "external" if seen_as_dest else "ingress"
    if seen_as_source and any(token in lower for token in _INGRESS_TOKENS):
        return "ingress"
    if (seen_as_dest or "coredns" in lower or "kube-dns" in lower) and any(
        token in lower for token in _EXTERNAL_INFRA_TOKENS
    ):
        return "external"
    return "service"


@dataclass
class _NodeAcc:
    ident: _EndpointIdentity
    ports: set[int] = field(default_factory=set)
    pod_names: set[str] = field(default_factory=set)
    total_flows: int = 0
    forwarded: int = 0
    dropped: int = 0
    error: int = 0
    anomalies: int = 0
    seen_as_source: bool = False
    seen_as_dest: bool = False


@dataclass
class _EdgeAcc:
    source: str
    target: str
    protocol: str
    ports: set[int] = field(default_factory=set)
    total_flows: int = 0
    forwarded: int = 0
    dropped: int = 0
    error: int = 0
    anomalies: int = 0
    drop_reasons: Counter[str] = field(default_factory=Counter)
    l7_protocols: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _NormalizedFlow:
    record: FlowRecord
    src_ident: _EndpointIdentity
    dst_ident: _EndpointIdentity
    l7_protocol: str | None


def _normalize_single_flow(index: int, flow: ParsedHubbleFlow) -> _NormalizedFlow:
    if flow.is_reply is True:
        src_ident = _resolve_endpoint_identity(
            flow.destination,
            service=flow.destination_service,
            names=flow.destination_names,
            ip=flow.ip_destination,
            node_name=flow.node_name,
            is_source=True,
        )
        dst_ident = _resolve_endpoint_identity(
            flow.source,
            service=flow.source_service,
            names=flow.source_names,
            ip=flow.ip_source,
            node_name=flow.node_name,
            is_source=False,
        )
        effective_port = (
            flow.source_port if (flow.source_port and flow.source_port > 0) else flow.dest_port
        )
    else:
        src_ident = _resolve_endpoint_identity(
            flow.source,
            service=flow.source_service,
            names=flow.source_names,
            ip=flow.ip_source,
            node_name=flow.node_name,
            is_source=True,
        )
        dst_ident = _resolve_endpoint_identity(
            flow.destination,
            service=flow.destination_service,
            names=flow.destination_names,
            ip=flow.ip_destination,
            node_name=flow.node_name,
            is_source=False,
        )
        effective_port = flow.dest_port if (flow.dest_port and flow.dest_port > 0) else None

    anomaly = _is_flow_anomaly(flow)
    noise = _is_flow_system_noise(src_ident, dst_ident, flow.verdict)
    record = FlowRecord(
        id=flow.uuid or f"flow-{index:05d}",
        timestamp=flow.timestamp,
        source_id=src_ident.node_id,
        source_label=src_ident.label,
        source_namespace=src_ident.namespace,
        source_pod=src_ident.pod,
        dest_id=dst_ident.node_id,
        dest_label=dst_ident.label,
        dest_namespace=dst_ident.namespace,
        dest_pod=dst_ident.pod,
        dest_port=effective_port,
        protocol=flow.protocol,
        tcp_flags=list(flow.tcp_flags),
        verdict=flow.verdict,
        drop_reason=flow.drop_reason,
        l7_summary=flow.l7_summary,
        is_anomaly=anomaly,
        is_system_noise=noise,
    )
    return _NormalizedFlow(
        record=record,
        src_ident=src_ident,
        dst_ident=dst_ident,
        l7_protocol=flow.l7_protocol,
    )


def _increment_verdict_counts(acc: _NodeAcc | _EdgeAcc, rec: FlowRecord) -> None:
    acc.total_flows += 1
    if rec.verdict == "FORWARDED":
        acc.forwarded += 1
    elif rec.verdict == "DROPPED":
        acc.dropped += 1
    elif rec.verdict == "ERROR":
        acc.error += 1
    if rec.is_anomaly:
        acc.anomalies += 1


def _edge_health(edge: _EdgeAcc) -> FlowEdgeHealth:
    if edge.dropped > 0 or edge.error > 0:
        return "dropped"
    if edge.anomalies > 0:
        return "warning"
    return "healthy"


def _record_flow_into_accumulators(
    item: _NormalizedFlow,
    node_map: dict[str, _NodeAcc],
    edge_map: dict[tuple[str, str, str], _EdgeAcc],
) -> None:
    rec = item.record
    src_acc = node_map.setdefault(rec.source_id, _NodeAcc(ident=item.src_ident))
    dst_acc = node_map.setdefault(rec.dest_id, _NodeAcc(ident=item.dst_ident))
    src_acc.seen_as_source = True
    dst_acc.seen_as_dest = True
    _increment_verdict_counts(src_acc, rec)
    _increment_verdict_counts(dst_acc, rec)
    if rec.source_pod and len(src_acc.pod_names) < _MAX_NODE_PODS:
        src_acc.pod_names.add(rec.source_pod)
    if rec.dest_pod and len(dst_acc.pod_names) < _MAX_NODE_PODS:
        dst_acc.pod_names.add(rec.dest_pod)
    if rec.dest_port is not None:
        dst_acc.ports.add(rec.dest_port)

    edge_key = (rec.source_id, rec.dest_id, rec.protocol)
    edge_acc = edge_map.setdefault(
        edge_key,
        _EdgeAcc(source=rec.source_id, target=rec.dest_id, protocol=rec.protocol),
    )
    _increment_verdict_counts(edge_acc, rec)
    if rec.dest_port is not None:
        edge_acc.ports.add(rec.dest_port)
    if rec.drop_reason:
        edge_acc.drop_reasons[rec.drop_reason] += 1
    if item.l7_protocol:
        edge_acc.l7_protocols.add(item.l7_protocol)


def _build_flow_map_nodes(node_map: Mapping[str, _NodeAcc]) -> list[FlowMapNode]:
    nodes = [
        FlowMapNode(
            id=acc.ident.node_id,
            label=acc.ident.label,
            namespace=acc.ident.namespace,
            workload=acc.ident.workload,
            role=_classify_node_role(
                acc.ident,
                seen_as_source=acc.seen_as_source,
                seen_as_dest=acc.seen_as_dest,
            ),
            ports=sorted(acc.ports),
            total_flows=acc.total_flows,
            forwarded=acc.forwarded,
            dropped=acc.dropped,
            error=acc.error,
            anomalies=acc.anomalies,
            pod_names=sorted(acc.pod_names),
            is_system=_is_system_actor(acc.ident),
        )
        for acc in node_map.values()
    ]
    nodes.sort(key=lambda n: (-n.anomalies, -n.total_flows, n.id))
    return nodes


def _build_flow_map_edges(edge_map: Mapping[tuple[str, str, str], _EdgeAcc]) -> list[FlowMapEdge]:
    edges = [
        FlowMapEdge(
            id=f"{acc.source}->{acc.target}:{acc.protocol}",
            source=acc.source,
            target=acc.target,
            protocol=acc.protocol,
            ports=sorted(acc.ports),
            total_flows=acc.total_flows,
            forwarded=acc.forwarded,
            dropped=acc.dropped,
            error=acc.error,
            anomalies=acc.anomalies,
            health=_edge_health(acc),
            top_drop_reason=(acc.drop_reasons.most_common(1)[0][0] if acc.drop_reasons else None),
            l7_protocols=sorted(acc.l7_protocols),
        )
        for acc in edge_map.values()
    ]
    edges.sort(key=lambda e: (-e.anomalies, -e.total_flows, e.id))
    return edges


def _aggregate_normalized_flows(
    visible: Sequence[_NormalizedFlow],
    *,
    namespaces: list[str],
    hidden_noise_flows: int,
    source: FlowMapSource,
) -> ServiceFlowMapResponse:
    node_map: dict[str, _NodeAcc] = {}
    edge_map: dict[tuple[str, str, str], _EdgeAcc] = {}
    for item in visible:
        _record_flow_into_accumulators(item, node_map, edge_map)

    nodes = _build_flow_map_nodes(node_map)
    edges = _build_flow_map_edges(edge_map)
    forwarded_total = sum(1 for item in visible if item.record.verdict == "FORWARDED")
    dropped_total = sum(1 for item in visible if item.record.verdict == "DROPPED")
    error_total = sum(1 for item in visible if item.record.verdict == "ERROR")
    anomalies_total = sum(1 for item in visible if item.record.is_anomaly)
    recent = [item.record for item in reversed(visible[-_MAX_RECENT_FLOWS:])]
    return ServiceFlowMapResponse(
        configured=True,
        source=source,
        namespaces=namespaces,
        summary=FlowMapSummary(
            total_flows=len(visible),
            forwarded=forwarded_total,
            dropped=dropped_total,
            error=error_total,
            anomalies=anomalies_total,
            services_count=len(nodes),
            edges_count=len(edges),
            hidden_noise_flows=hidden_noise_flows,
        ),
        nodes=nodes,
        edges=edges,
        recent_flows=recent,
        error=None,
    )


def build_hubble_flow_map(
    flows: Sequence[ParsedHubbleFlow],
    *,
    namespace: str | None = None,
    verdict: Literal["all", "dropped", "anomaly"] = "all",
    hide_system_noise: bool = True,
) -> ServiceFlowMapResponse:
    """Aggregate decoded Hubble flows into a 3-tier Service Flow Map response."""

    normalized = [_normalize_single_flow(idx, flow) for idx, flow in enumerate(flows)]
    all_namespaces = sorted(
        {
            ns
            for item in normalized
            for ns in (item.record.source_namespace, item.record.dest_namespace)
            if ns and ns not in {"external", "host"}
        }
    )
    clean_ns = namespace.strip() if namespace else ""
    scoped = [
        item
        for item in normalized
        if not clean_ns
        or item.record.source_namespace == clean_ns
        or item.record.dest_namespace == clean_ns
    ]
    if verdict == "dropped":
        scoped = [item for item in scoped if item.record.verdict == "DROPPED"]
    elif verdict == "anomaly":
        scoped = [item for item in scoped if item.record.is_anomaly]

    hidden_noise = (
        sum(1 for item in scoped if item.record.is_system_noise) if hide_system_noise else 0
    )
    visible = (
        [item for item in scoped if not item.record.is_system_noise]
        if hide_system_noise
        else scoped
    )
    return _aggregate_normalized_flows(
        visible,
        namespaces=all_namespaces,
        hidden_noise_flows=hidden_noise,
        source="hubble",
    )


def _obj_to_dict(obj: object) -> dict[str, Any]:
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, Mapping):
        return dict(obj)
    return {}


def _extract_list_field(raw: object, key: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, BaseModel):
        raw = raw.model_dump()
    if isinstance(raw, Mapping):
        items = raw.get(key)
        return [_obj_to_dict(item) for item in items] if isinstance(items, list) else []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [_obj_to_dict(item) for item in raw]
    return []


def _parse_kube_port(raw_port: object) -> int | None:
    text = str(raw_port or "").split("/", 1)[0].strip()
    if not text:
        return None
    try:
        port = int(text)
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


@dataclass
class _FallbackNode:
    id: str
    label: str
    namespace: str
    workload: str | None
    role: FlowNodeRole
    ports: set[int] = field(default_factory=set)
    anomalies: int = 0
    error: int = 0
    total_flows: int = 0
    is_system: bool = False


@dataclass
class _FallbackEdge:
    source: str
    target: str
    ports: set[int] = field(default_factory=set)
    total_flows: int = 0
    anomalies: int = 0
    error: int = 0
    l7_protocols: set[str] = field(default_factory=set)


def _match_workload_for_name(
    nodes: Mapping[str, _FallbackNode],
    *,
    namespace: str,
    candidate_name: str,
) -> str | None:
    exact = f"{namespace}/{candidate_name}"
    if exact in nodes:
        return exact
    lower_cand = candidate_name.lower()
    for nid, node in nodes.items():
        if node.namespace != namespace or node.role == "ingress":
            continue
        if node.label.lower() in lower_cand or lower_cand in node.label.lower():
            return nid
    return None


def _ingest_k8s_workloads(
    workloads_list: list[dict[str, Any]],
    nodes: dict[str, _FallbackNode],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    for item in workloads_list:
        ns = str(item.get("namespace") or "default")
        name = str(item.get("name") or "")
        if not name:
            continue
        namespaces.add(ns)
        if clean_ns and ns != clean_ns:
            continue
        status_val = str(item.get("status") or "healthy").lower()
        anomalies = 1 if status_val in {"degraded", "progressing"} else 0
        errors = 1 if status_val == "degraded" else 0
        lower = name.lower()
        role: FlowNodeRole = (
            "external"
            if any(tok in lower for tok in _EXTERNAL_INFRA_TOKENS)
            else ("ingress" if any(tok in lower for tok in _INGRESS_TOKENS) else "service")
        )
        nid = f"{ns}/{name}"
        nodes[nid] = _FallbackNode(
            id=nid,
            label=name,
            namespace=ns,
            workload=name,
            role=role,
            anomalies=anomalies,
            error=errors,
            total_flows=max(1, anomalies),
            is_system=ns in _SYSTEM_NAMESPACES,
        )


def _ingest_k8s_services(
    services: list[dict[str, Any]],
    nodes: dict[str, _FallbackNode],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    for svc in services:
        ns = str(svc.get("namespace") or "default")
        name = str(svc.get("name") or "")
        if not name:
            continue
        namespaces.add(ns)
        if clean_ns and ns != clean_ns:
            continue
        ports = {p for raw in (svc.get("ports") or []) if (p := _parse_kube_port(raw)) is not None}
        matched = _match_workload_for_name(nodes, namespace=ns, candidate_name=name)
        if matched is not None:
            nodes[matched].ports.update(ports)
            continue
        nid = f"{ns}/{name}"
        lower = name.lower()
        role: FlowNodeRole = (
            "external" if any(tok in lower for tok in _EXTERNAL_INFRA_TOKENS) else "service"
        )
        nodes[nid] = _FallbackNode(
            id=nid,
            label=name,
            namespace=ns,
            workload=name,
            role=role,
            ports=ports,
            total_flows=1,
            is_system=ns in _SYSTEM_NAMESPACES,
        )


def _find_route_target(
    nodes: Mapping[str, _FallbackNode],
    *,
    namespace: str,
    route_name: str,
    hosts: Sequence[str],
) -> str | None:
    target_id = _match_workload_for_name(nodes, namespace=namespace, candidate_name=route_name)
    if target_id is not None:
        return target_id
    for host in hosts:
        target_id = _match_workload_for_name(
            nodes,
            namespace=namespace,
            candidate_name=host.split(".", 1)[0],
        )
        if target_id is not None:
            return target_id
    return None


def _ingest_k8s_http_routes(
    routes: list[dict[str, Any]],
    nodes: dict[str, _FallbackNode],
    edges: dict[tuple[str, str], _FallbackEdge],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    for route in routes:
        ns = str(route.get("namespace") or "default")
        name = str(route.get("name") or "")
        if not name:
            continue
        namespaces.add(ns)
        if clean_ns and ns != clean_ns:
            continue
        hosts = [str(h) for h in (route.get("hostnames") or []) if h]
        accepted = bool(route.get("accepted", True))
        ing_id = f"ingress:{ns}/{name}"
        nodes[ing_id] = _FallbackNode(
            id=ing_id,
            label=hosts[0] if hosts else name,
            namespace=ns,
            workload=name,
            role="ingress",
            anomalies=0 if accepted else 1,
            total_flows=1,
            is_system=False,
        )
        target_id = _find_route_target(nodes, namespace=ns, route_name=name, hosts=hosts)
        if target_id is None:
            continue
        edge = edges.setdefault(
            (ing_id, target_id),
            _FallbackEdge(source=ing_id, target=target_id),
        )
        edge.total_flows += 1
        edge.l7_protocols.add("HTTP")
        if not accepted:
            edge.anomalies += 1


def _ingest_k8s_network(
    network_map: Mapping[str, Any],
    nodes: dict[str, _FallbackNode],
    edges: dict[tuple[str, str], _FallbackEdge],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    _ingest_k8s_services(
        _extract_list_field(network_map, "services"),
        nodes,
        namespaces,
        clean_ns=clean_ns,
    )
    _ingest_k8s_http_routes(
        _extract_list_field(network_map, "http_routes"),
        nodes,
        edges,
        namespaces,
        clean_ns=clean_ns,
    )


def _ensure_trace_node(
    nodes: dict[str, _FallbackNode],
    *,
    service_name: str,
    k8s_namespace: str | None,
    clean_ns: str,
) -> str | None:
    if k8s_namespace and f"{k8s_namespace}/{service_name}" in nodes:
        return f"{k8s_namespace}/{service_name}"
    for nid, node in nodes.items():
        if node.label == service_name:
            return nid
    ns = k8s_namespace or clean_ns or "default"
    if clean_ns and ns != clean_ns:
        return None
    nid = f"{ns}/{service_name}"
    lower = service_name.lower()
    role: FlowNodeRole = (
        "external" if any(tok in lower for tok in _EXTERNAL_INFRA_TOKENS) else "service"
    )
    nodes[nid] = _FallbackNode(
        id=nid,
        label=service_name,
        namespace=ns,
        workload=service_name,
        role=role,
        is_system=ns in _SYSTEM_NAMESPACES,
    )
    return nid


def _ingest_single_trace_span(
    span: Mapping[str, Any],
    by_span_id: Mapping[str, Mapping[str, Any]],
    nodes: dict[str, _FallbackNode],
    edges: dict[tuple[str, str], _FallbackEdge],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    svc = str(span.get("service_name") or "").strip()
    if not svc:
        return
    span_ns = str(span.get("k8s_namespace") or "").strip() or None
    if span_ns:
        namespaces.add(span_ns)
    dst_id = _ensure_trace_node(
        nodes,
        service_name=svc,
        k8s_namespace=span_ns,
        clean_ns=clean_ns,
    )
    if dst_id is None:
        return
    is_err = str(span.get("status") or "").lower() == "error"
    nodes[dst_id].total_flows += 1
    if is_err:
        nodes[dst_id].error += 1
        nodes[dst_id].anomalies += 1
    parent = by_span_id.get(str(span.get("parent_span_id") or ""))
    if parent is None:
        return
    parent_svc = str(parent.get("service_name") or "").strip()
    if not parent_svc or parent_svc == svc:
        return
    parent_ns = str(parent.get("k8s_namespace") or "").strip() or None
    src_id = _ensure_trace_node(
        nodes,
        service_name=parent_svc,
        k8s_namespace=parent_ns,
        clean_ns=clean_ns,
    )
    if src_id is None or src_id == dst_id:
        return
    edge = edges.setdefault((src_id, dst_id), _FallbackEdge(source=src_id, target=dst_id))
    edge.total_flows += 1
    edge.l7_protocols.add("OTLP")
    if is_err:
        edge.error += 1
        edge.anomalies += 1


def _ingest_tempo_traces(
    traces: Sequence[Any],
    nodes: dict[str, _FallbackNode],
    edges: dict[tuple[str, str], _FallbackEdge],
    namespaces: set[str],
    *,
    clean_ns: str,
) -> None:
    for raw_trace in traces:
        trace_map = _obj_to_dict(raw_trace)
        spans = _extract_list_field(trace_map, "spans")
        if not spans:
            root_svc = str(trace_map.get("root_service") or "").strip()
            if root_svc:
                nid = _ensure_trace_node(
                    nodes,
                    service_name=root_svc,
                    k8s_namespace=None,
                    clean_ns=clean_ns,
                )
                if nid is not None:
                    nodes[nid].total_flows += 1
            continue
        by_span_id = {str(s.get("span_id") or ""): s for s in spans if s.get("span_id")}
        for span in spans:
            _ingest_single_trace_span(
                span,
                by_span_id,
                nodes,
                edges,
                namespaces,
                clean_ns=clean_ns,
            )


def build_k8s_tempo_flow_map(
    workloads: Any,
    network: Any,
    traces: Sequence[Any] | None = None,
    *,
    namespace: str | None = None,
    hide_system_noise: bool = True,
) -> ServiceFlowMapResponse:
    """Synthesize a fallback Service Flow Map from Kubernetes inventory and Tempo traces."""

    clean_ns = namespace.strip() if namespace else ""
    nodes: dict[str, _FallbackNode] = {}
    edges: dict[tuple[str, str], _FallbackEdge] = {}
    namespaces: set[str] = set()

    workloads_list = _extract_list_field(workloads, "workloads")
    _ingest_k8s_workloads(workloads_list, nodes, namespaces, clean_ns=clean_ns)
    _ingest_k8s_network(_obj_to_dict(network), nodes, edges, namespaces, clean_ns=clean_ns)
    if traces:
        _ingest_tempo_traces(traces, nodes, edges, namespaces, clean_ns=clean_ns)

    hidden_noise = 0
    if hide_system_noise:
        kept_nodes: dict[str, _FallbackNode] = {}
        for nid, node in nodes.items():
            if node.is_system and node.anomalies == 0 and node.error == 0:
                hidden_noise += max(1, node.total_flows)
            else:
                kept_nodes[nid] = node
        nodes = kept_nodes
        edges = {
            key: edge
            for key, edge in edges.items()
            if edge.source in nodes and edge.target in nodes
        }

    if not nodes and not edges and hidden_noise == 0:
        return ServiceFlowMapResponse(
            configured=False,
            source="none",
            namespaces=sorted(namespaces),
            summary=FlowMapSummary(
                total_flows=0,
                forwarded=0,
                dropped=0,
                error=0,
                anomalies=0,
                services_count=0,
                edges_count=0,
                hidden_noise_flows=0,
            ),
            nodes=[],
            edges=[],
            recent_flows=[],
            error=None,
        )

    out_nodes = [
        FlowMapNode(
            id=n.id,
            label=n.label,
            namespace=n.namespace,
            workload=n.workload,
            role=n.role,
            ports=sorted(n.ports),
            total_flows=n.total_flows,
            forwarded=max(0, n.total_flows - n.error),
            dropped=0,
            error=n.error,
            anomalies=n.anomalies,
            pod_names=[],
            is_system=n.is_system,
        )
        for n in nodes.values()
    ]
    out_nodes.sort(key=lambda n: (-n.anomalies, -n.total_flows, n.id))

    out_edges = [
        FlowMapEdge(
            id=f"{e.source}->{e.target}:TCP",
            source=e.source,
            target=e.target,
            protocol="TCP",
            ports=sorted(e.ports),
            total_flows=e.total_flows,
            forwarded=max(0, e.total_flows - e.error),
            dropped=0,
            error=e.error,
            anomalies=e.anomalies,
            health="dropped" if e.error > 0 else ("warning" if e.anomalies > 0 else "healthy"),
            top_drop_reason=None,
            l7_protocols=sorted(e.l7_protocols),
        )
        for e in edges.values()
    ]
    out_edges.sort(key=lambda e: (-e.anomalies, -e.total_flows, e.id))

    total_flows = sum(e.total_flows for e in out_edges) or sum(n.total_flows for n in out_nodes)
    error_count = sum(n.error for n in out_nodes)
    anomaly_count = sum(n.anomalies for n in out_nodes)
    return ServiceFlowMapResponse(
        configured=True,
        source="k8s_tempo",
        namespaces=sorted(namespaces),
        summary=FlowMapSummary(
            total_flows=total_flows,
            forwarded=max(0, total_flows - error_count),
            dropped=0,
            error=error_count,
            anomalies=anomaly_count,
            services_count=len(out_nodes),
            edges_count=len(out_edges),
            hidden_noise_flows=hidden_noise,
        ),
        nodes=out_nodes,
        edges=out_edges,
        recent_flows=[],
        error=None,
    )
