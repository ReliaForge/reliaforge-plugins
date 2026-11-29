"""Tests for the edge_health plugin: settings, probers, service, RBAC, audit, and routes."""

from __future__ import annotations

import asyncio
import json
import ssl
import struct
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Protocol, runtime_checkable
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.auth import current_principal
from reliaforge.config import AppSettings
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.plugins.contract import HealthStatus, PluginManifest
from reliaforge.plugins.settings import load_plugin_settings
from reliaforge.services import ServiceContainer

from reliaforge_plugins.plugins.edge_health.models import (
    DnsCheckResult,
    EdgeHealthSummaryResponse,
    EndpointProbeResult,
    TlsCertResult,
)
from reliaforge_plugins.plugins.edge_health.plugin import Plugin as EdgeHealthPlugin
from reliaforge_plugins.plugins.edge_health.probes import (
    DefaultHttpProber,
    EdgeProbers,
    build_dns_query,
    parse_dns_response,
    probe_dns_record,
    probe_tcp_endpoint,
    probe_tls_certificate,
    read_dns_name,
)
from reliaforge_plugins.plugins.edge_health.service import EdgeHealthService
from reliaforge_plugins.plugins.edge_health.settings import (
    DnsCheckConfig,
    EdgeHealthSettings,
    EdgeTargetConfig,
    TlsDomainConfig,
)

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _encode_qname(name: str) -> bytes:
    labels = [part.encode("ascii") for part in name.strip(".").split(".") if part]
    return b"".join(bytes((len(lbl),)) + lbl for lbl in labels) + b"\x00"


def _build_dns_reply(
    query_packet: bytes,
    *,
    rcode: int = 0,
    answers: list[tuple[int, bytes]] | None = None,
) -> bytes:
    txid, _qflags, _, _, _, _ = struct.unpack("!HHHHHH", query_packet[:12])
    _, q_end = read_dns_name(query_packet, 12)
    question = query_packet[12 : q_end + 4]
    ans_list = answers or []
    flags = 0x8180 | (rcode & 0x0F)
    header = struct.pack("!HHHHHH", txid, flags, 1, len(ans_list), 0, 0)
    ans_bytes = b""
    for rtype, rdata in ans_list:
        # Use DNS compression pointer 0xC00C back to question QNAME at offset 12
        ans_bytes += struct.pack("!HHHIH", 0xC00C, rtype, 1, 60, len(rdata)) + rdata
    return header + question + ans_bytes


class _StubDnsServerProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        responder: Callable[[bytes], bytes],
    ) -> None:
        self._responder = responder
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(
        self,
        data: bytes,
        addr: tuple[str, int] | tuple[str, int, int, int],
    ) -> None:
        if self._transport is not None:
            self._transport.sendto(self._responder(data), addr)


def test_edge_health_settings_validation() -> None:
    empty = EdgeHealthSettings()
    assert empty.is_configured is False
    assert empty.parsed_targets() == []
    assert empty.parsed_tls_domains() == []
    assert empty.parsed_dns_checks() == []

    blank = EdgeHealthSettings(targets_json="  ", tls_domains_json="", dns_checks_json=" ")
    assert blank.is_configured is False

    with pytest.raises(ValidationError):
        EdgeHealthSettings(targets_json="not-json")
    with pytest.raises(ValidationError):
        EdgeHealthSettings(targets_json='{"id": "x"}')
    with pytest.raises(ValidationError):
        EdgeHealthSettings(
            targets_json=json.dumps(
                [
                    {"id": "dup", "name": "A", "kind": "http", "url": "https://edge.example.net"},
                    {"id": "dup", "name": "B", "kind": "http", "url": "https://api.example.com"},
                ]
            )
        )
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id=" ", name="Bad", kind="http", url="https://edge.example.net")
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id="t1", name=" ", kind="http", url="https://edge.example.net")
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id="t1", name="Missing URL", kind="http")
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id="t1", name="Bad Scheme", kind="http", url="ftp://edge.example.net")
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id="t2", name="Missing Port", kind="tcp", host="198.51.100.10")
    with pytest.raises(ValidationError):
        EdgeTargetConfig(id="t2", name="Bad Port", kind="tcp", host="198.51.100.10", port=70000)

    with pytest.raises(ValidationError):
        TlsDomainConfig(id="tls1", host="edge.example.net", warn_days=10, critical_days=10)
    with pytest.raises(ValidationError):
        TlsDomainConfig(id="tls1", host="  ")

    with pytest.raises(ValidationError):
        DnsCheckConfig(id="d1", hostname=" ", record_type="A")
    with pytest.raises(ValidationError):
        DnsCheckConfig(id="d1", hostname="edge.example.net", expected_values=[" "])
    with pytest.raises(ValidationError):
        DnsCheckConfig(id="d1", hostname="edge.example.net", resolver="198.51.100.53:99999")
    with pytest.raises(ValidationError):
        DnsCheckConfig(id="d1", hostname="edge.example.net", resolver="[2001:db8::53")
    with pytest.raises(ValidationError):
        DnsCheckConfig(id="d1", hostname="edge.example.net", resolver="[2001:db8::53]:bad")

    valid_dns = DnsCheckConfig(
        id="d-v6",
        hostname="edge.example.net",
        record_type="AAAA",
        resolver=" [2001:db8::53]:5353 ",
        expected_values=[" 2001:db8::10 "],
    )
    assert valid_dns.resolver == "[2001:db8::53]:5353"
    assert valid_dns.expected_values == ["2001:db8::10"]
    assert (
        DnsCheckConfig(id="d-bare", hostname="edge.example.net", resolver="2001:db8::53").resolver
        == "2001:db8::53"
    )

    configured = EdgeHealthSettings(
        targets_json=json.dumps(
            [{"id": "web", "name": "Gateway", "kind": "http", "url": "https://edge.example.net"}]
        )
    )
    assert configured.is_configured is True


async def test_default_http_prober_statuses_and_errors() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/ok":
            return httpx.Response(200, text="ok")
        if path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://edge.example.net/login"})
        if path == "/missing":
            return httpx.Response(404, text="not found")
        if path == "/err":
            return httpx.Response(503, text="unavailable")
        raise httpx.ConnectError("connection refused", request=request)

    prober = DefaultHttpProber(
        default_timeout_seconds=5.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        res_ok = await prober.probe(
            EdgeTargetConfig(
                id="http-ok",
                name="Edge OK",
                kind="http",
                url="https://edge.example.net/ok",
                expected_status=200,
            )
        )
        assert res_ok.status == "healthy"
        assert res_ok.status_code == 200

        res_redir = await prober.probe(
            EdgeTargetConfig(
                id="http-redir",
                name="Edge Redirect",
                kind="http",
                url="https://edge.example.net/redirect",
                expected_status=200,
                verify_tls=False,
            )
        )
        assert res_redir.status == "degraded"
        assert res_redir.status_code == 302

        res_404 = await prober.probe(
            EdgeTargetConfig(
                id="http-404",
                name="Edge 404",
                kind="http",
                url="https://edge.example.net/missing",
                expected_status=200,
            )
        )
        assert res_404.status == "down"
        assert res_404.status_code == 404

        res_503 = await prober.probe(
            EdgeTargetConfig(
                id="http-503",
                name="Edge 503",
                kind="http",
                url="https://edge.example.net/err",
                expected_status=200,
            )
        )
        assert res_503.status == "down"

        res_conn = await prober.probe(
            EdgeTargetConfig(
                id="http-conn",
                name="Edge Down",
                kind="http",
                url="https://edge.example.net/boom",
                expected_status=200,
            )
        )
        assert res_conn.status == "down"
        assert res_conn.status_code is None
        assert "ConnectError" in res_conn.detail

        # Slow matching response degrades
        with patch(
            "reliaforge_plugins.plugins.edge_health.probes._elapsed_ms",
            return_value=4500.0,
        ):
            res_slow = await prober.probe(
                EdgeTargetConfig(
                    id="http-slow",
                    name="Edge Slow",
                    kind="http",
                    url="https://edge.example.net/ok",
                    expected_status=200,
                    timeout_seconds=5.0,
                )
            )
        assert res_slow.status == "degraded"
        assert "Slow" in res_slow.detail
    finally:
        await prober.aclose()


async def test_default_tcp_prober_success_slow_and_failure() -> None:
    async def handle_client(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    try:
        res_ok = await probe_tcp_endpoint(
            EdgeTargetConfig(
                id="tcp-ok",
                name="TCP Gateway",
                kind="tcp",
                host="127.0.0.1",
                port=port,
                timeout_seconds=2.0,
            )
        )
        assert res_ok.status == "healthy"
        assert res_ok.target == f"127.0.0.1:{port}"
        assert res_ok.latency_ms is not None

        with patch(
            "reliaforge_plugins.plugins.edge_health.probes._elapsed_ms",
            return_value=1800.0,
        ):
            res_slow = await probe_tcp_endpoint(
                EdgeTargetConfig(
                    id="tcp-slow",
                    name="TCP Slow",
                    kind="tcp",
                    host="127.0.0.1",
                    port=port,
                    timeout_seconds=2.0,
                )
            )
        assert res_slow.status == "degraded"
    finally:
        server.close()
        await server.wait_closed()

    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=TimeoutError("timed out"),
    ):
        res_down = await probe_tcp_endpoint(
            EdgeTargetConfig(
                id="tcp-down",
                name="TCP Down",
                kind="tcp",
                host="198.51.100.10",
                port=8443,
                timeout_seconds=1.0,
            )
        )
    assert res_down.status == "down"
    assert "TimeoutError" in res_down.detail


def _make_fake_tls_writer(cert: dict[str, Any] | None) -> Any:
    class _FakeSsl:
        def getpeercert(self) -> dict[str, Any] | None:
            return cert

    class _FakeWriter:
        def get_extra_info(self, name: str) -> Any:
            return _FakeSsl() if name == "ssl_object" else None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    return _FakeWriter()


async def test_default_tls_prober_expiry_sans_and_errors() -> None:
    now = datetime.now(UTC)

    def _fmt_cert_time(dt: datetime) -> str:
        return dt.strftime("%b %d %H:%M:%S %Y GMT")

    def _open_conn(cert: dict[str, Any] | None) -> Any:
        async def _fake_open(*_args: Any, **_kwargs: Any) -> tuple[None, Any]:
            return None, _make_fake_tls_writer(cert)

        return _fake_open

    healthy_cert = {
        "notAfter": _fmt_cert_time(now + timedelta(days=45)),
        "issuer": (
            (("countryName", "US"),),
            (("organizationName", "Example CA"),),
            (("commonName", "Example TLS"),),
        ),
        "subject": ((("organizationName", "Example Corp"),), (("commonName", "edge.example.net"),)),
        "subjectAltName": (("DNS", "edge.example.net"), ("DNS", "*.edge.example.net")),
    }
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn(healthy_cert),
    ):
        res = await probe_tls_certificate(
            TlsDomainConfig(id="tls-ok", host="edge.example.net", warn_days=21, critical_days=7)
        )
    assert res.status == "healthy"
    assert res.days_remaining in {45, 46}
    assert res.issuer == "Example CA (Example TLS)"
    assert res.subject == "edge.example.net"
    assert res.sans == ["edge.example.net", "*.edge.example.net"]

    same_org_cn_cert = {
        "notAfter": _fmt_cert_time(now + timedelta(days=60)),
        "issuer": ((("organizationName", "Example CA"),), (("commonName", "Example CA"),)),
        "subject": ((("organizationName", "Example Corp"),),),
    }
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn(same_org_cn_cert),
    ):
        same_res = await probe_tls_certificate(
            TlsDomainConfig(id="tls-same", host="edge.example.net")
        )
    assert same_res.issuer == "Example CA"
    assert same_res.subject == "Example Corp"

    fallback_rdn_cert = {
        "notAfter": _fmt_cert_time(now + timedelta(days=60)),
        "issuer": ((("countryName", "US"),), (("organizationalUnitName", "Edge CA"),)),
        "subject": ((("countryName", "US"),),),
    }
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn(fallback_rdn_cert),
    ):
        fallback_res = await probe_tls_certificate(
            TlsDomainConfig(id="tls-fallback", host="edge.example.net")
        )
    assert fallback_res.issuer == "countryName=US, organizationalUnitName=Edge CA"
    assert fallback_res.subject == "countryName=US"

    soon_cert = {
        "notAfter": _fmt_cert_time(now + timedelta(days=5)),
        "issuer": ((("commonName", "Example CA"),),),
        "subject": ((("commonName", "api.example.com"),),),
        "subjectAltName": (("DNS", "api.example.com"),),
    }
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn(soon_cert),
    ):
        soon = await probe_tls_certificate(
            TlsDomainConfig(id="tls-soon", host="api.example.com", warn_days=21, critical_days=7)
        )
    assert soon.status == "expiring_soon"
    assert soon.days_remaining in {5, 6}

    past_cert = {"notAfter": _fmt_cert_time(now - timedelta(days=3))}
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn(past_cert),
    ):
        expired = await probe_tls_certificate(
            TlsDomainConfig(id="tls-past", host="expired.example.net")
        )
    assert expired.status == "expired"
    assert expired.days_remaining is not None and expired.days_remaining <= 0

    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn({}),
    ):
        empty_res = await probe_tls_certificate(
            TlsDomainConfig(id="tls-empty", host="edge.example.net")
        )
    assert empty_res.status == "error"

    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=_open_conn({"issuer": ()}),
    ):
        no_date = await probe_tls_certificate(
            TlsDomainConfig(id="tls-nodate", host="edge.example.net")
        )
    assert no_date.status == "error"

    verify_expired = ssl.SSLCertVerificationError("certificate has expired")
    verify_expired.verify_message = "certificate has expired"
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=verify_expired,
    ):
        ver_exp_res = await probe_tls_certificate(
            TlsDomainConfig(id="tls-vexp", host="edge.example.net")
        )
    assert ver_exp_res.status == "expired"

    verify_untrusted = ssl.SSLCertVerificationError("self-signed certificate")
    verify_untrusted.verify_message = "self-signed certificate"
    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=verify_untrusted,
    ):
        ver_err = await probe_tls_certificate(
            TlsDomainConfig(id="tls-verr", host="edge.example.net")
        )
    assert ver_err.status == "error"

    with patch(
        "reliaforge_plugins.plugins.edge_health.probes.asyncio.open_connection",
        side_effect=OSError("unreachable"),
    ):
        net_err = await probe_tls_certificate(
            TlsDomainConfig(id="tls-net", host="edge.example.net")
        )
    assert net_err.status == "error"


async def test_default_dns_prober_udp_wire_and_parser() -> None:
    def _responder(query: bytes) -> bytes:
        _, q_end = read_dns_name(query, 12)
        qtype = struct.unpack("!H", query[q_end : q_end + 2])[0]
        qname, _ = read_dns_name(query, 12)
        if qname == "nxdomain.example.net":
            return _build_dns_reply(query, rcode=3)
        if qname == "empty.example.net":
            return _build_dns_reply(query, rcode=0, answers=[])
        if qtype == 1:
            return _build_dns_reply(query, answers=[(1, b"\xc6\x33\x64\x0a")])  # 198.51.100.10
        if qtype == 28:
            # 2001:db8::10
            v6 = bytes.fromhex("20010db8000000000000000000000010")
            return _build_dns_reply(query, answers=[(28, v6)])
        if qtype == 5:
            return _build_dns_reply(query, answers=[(5, _encode_qname("cdn.example.net"))])
        return _build_dns_reply(query, rcode=4)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _StubDnsServerProtocol(_responder),
        local_addr=("127.0.0.1", 0),
    )
    sockname = transport.get_extra_info("sockname")
    resolver_addr = f"127.0.0.1:{sockname[1]}"
    try:
        res_a = await probe_dns_record(
            DnsCheckConfig(
                id="dns-a",
                hostname="edge.example.net",
                record_type="A",
                resolver=resolver_addr,
                expected_values=["198.51.100.10"],
            )
        )
        assert res_a.status == "healthy"
        assert res_a.resolved_values == ["198.51.100.10"]

        res_mismatch = await probe_dns_record(
            DnsCheckConfig(
                id="dns-mismatch",
                hostname="edge.example.net",
                record_type="A",
                resolver=resolver_addr,
                expected_values=["203.0.113.5"],
            )
        )
        assert res_mismatch.status == "mismatch"

        res_aaaa = await probe_dns_record(
            DnsCheckConfig(
                id="dns-aaaa",
                hostname="edge.example.net",
                record_type="AAAA",
                resolver=resolver_addr,
                expected_values=["2001:0db8::10"],
            )
        )
        assert res_aaaa.status == "healthy"
        assert res_aaaa.resolved_values == ["2001:db8::10"]

        res_cname = await probe_dns_record(
            DnsCheckConfig(
                id="dns-cname",
                hostname="www.example.net",
                record_type="CNAME",
                resolver=resolver_addr,
                expected_values=["CDN.example.net."],
            )
        )
        assert res_cname.status == "healthy"
        assert res_cname.resolved_values == ["cdn.example.net"]

        res_nx = await probe_dns_record(
            DnsCheckConfig(
                id="dns-nx",
                hostname="nxdomain.example.net",
                record_type="A",
                resolver=resolver_addr,
            )
        )
        assert res_nx.status == "error"

        res_empty = await probe_dns_record(
            DnsCheckConfig(
                id="dns-empty",
                hostname="empty.example.net",
                record_type="A",
                resolver=resolver_addr,
            )
        )
        assert res_empty.status == "error"
    finally:
        transport.close()

    # DNS wire parser edge cases
    with pytest.raises(ValueError):
        build_dns_query("a" * 64 + ".example.net", "A")
    with pytest.raises(ValueError):
        parse_dns_response(b"\x00\x01", expected_txid=1, record_type="A")
    txid, qpkt = build_dns_query("edge.example.net", "A")
    with pytest.raises(ValueError):
        parse_dns_response(_build_dns_reply(qpkt), expected_txid=txid ^ 1, record_type="A")
    loop_pkt = bytearray(14)
    loop_pkt[12:14] = b"\xc0\x0c"
    with pytest.raises(ValueError):
        read_dns_name(bytes(loop_pkt), 12)
    with pytest.raises(ValueError):
        read_dns_name(b"\xc0\x63", 0)
    with pytest.raises(ValueError):
        read_dns_name(b"\x40\x00", 0)
    with pytest.raises(ValueError):
        read_dns_name(b"\x05abc", 0)


async def test_default_dns_prober_system_resolver() -> None:
    loop = asyncio.get_running_loop()

    async def _fake_getaddrinfo(
        host: str,
        port: Any,
        *,
        family: int = 0,
        type: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        _ = (port, type)
        if host == "fail.example.net":
            raise OSError("Name resolution failed")
        if flags == 2:  # AI_CANONNAME
            return [(2, 1, 6, "cdn.example.net", ("198.51.100.10", 0))]
        if family == 2:
            return [(2, 1, 6, "", ("198.51.100.10", 0))]
        return [(10, 1, 6, "", ("2001:db8::10", 0, 0, 0))]

    with (
        patch.object(loop, "getaddrinfo", side_effect=_fake_getaddrinfo),
        patch("reliaforge_plugins.plugins.edge_health.probes.socket.AI_CANONNAME", 2),
    ):
        sys_a = await probe_dns_record(
            DnsCheckConfig(id="sys-a", hostname="edge.example.net", record_type="A")
        )
        assert sys_a.status == "healthy"
        assert sys_a.resolver == "system"
        assert sys_a.resolved_values == ["198.51.100.10"]

        sys_aaaa = await probe_dns_record(
            DnsCheckConfig(id="sys-aaaa", hostname="edge.example.net", record_type="AAAA")
        )
        assert sys_aaaa.status == "healthy"
        assert sys_aaaa.resolved_values == ["2001:db8::10"]

        sys_cname = await probe_dns_record(
            DnsCheckConfig(id="sys-c", hostname="www.example.net", record_type="CNAME")
        )
        assert sys_cname.status == "healthy"
        assert sys_cname.resolved_values == ["cdn.example.net"]

        sys_fail = await probe_dns_record(
            DnsCheckConfig(id="sys-f", hostname="fail.example.net", record_type="A")
        )
        assert sys_fail.status == "error"


def test_edge_health_unconfigured_starts_degraded_without_leaking_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "RELIAFORGE_EDGE_HEALTH_TARGETS_JSON",
        "RELIAFORGE_EDGE_HEALTH_TLS_DOMAINS_JSON",
        "RELIAFORGE_EDGE_HEALTH_DNS_CHECKS_JSON",
    ):
        monkeypatch.delenv(var, raising=False)
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["edge_health"],
    )
    with TestClient(create_app(settings)) as client:
        view = client.get("/api/v1/plugins/edge_health").json()
        assert view["state"] == "running"
        assert view["health"] == {"status": "degraded", "details": {"configured": False}}

        summary_res = client.get("/api/v1/plugins/edge_health/summary")
        assert summary_res.status_code == 200
        assert summary_res.json()["configured"] is False
        assert summary_res.json()["issues"] == []

        snap_res = client.get("/api/v1/plugins/edge_health/snapshot")
        assert snap_res.status_code == 200
        snap = snap_res.json()
        assert snap["configured"] is False
        assert snap["targets"] == []
        assert snap["tls_certs"] == []
        assert snap["dns_checks"] == []


def _build_concurrency_probers() -> tuple[EdgeProbers, dict[str, int]]:
    stats = {"in_flight": 0, "peak": 0, "seq": 0}

    async def _track_slot() -> None:
        stats["in_flight"] += 1
        stats["peak"] = max(stats["peak"], stats["in_flight"])
        await asyncio.sleep(0.01)
        stats["in_flight"] -= 1

    async def fake_http(cfg: EdgeTargetConfig) -> EndpointProbeResult:
        await _track_slot()
        is_deg = cfg.id == "gw-deg"
        return EndpointProbeResult(
            id=cfg.id,
            name=cfg.name,
            kind="http",
            target=cfg.url or "",
            status="degraded" if is_deg else "healthy",
            status_code=302 if is_deg else 200,
            latency_ms=(40.0 if is_deg else 10.0) + stats["seq"],
            latency_history_ms=[],
            detail="Unexpected HTTP 302" if is_deg else "HTTP 200 OK",
            checked_at=datetime.now(UTC),
        )

    async def fake_tcp(cfg: EdgeTargetConfig) -> EndpointProbeResult:
        await _track_slot()
        raise RuntimeError(f"simulated tcp crash: {cfg.id}")

    async def fake_tls(cfg: TlsDomainConfig) -> TlsCertResult:
        await _track_slot()
        now = datetime.now(UTC)
        mapping: dict[
            str,
            tuple[Literal["healthy", "expiring_soon", "expired", "error"], int],
        ] = {
            "tls-ok": ("healthy", 45),
            "tls-warn": ("expiring_soon", 14),
            "tls-crit": ("expiring_soon", 4),
            "tls-exp": ("expired", -2),
        }
        status_val, days = mapping[cfg.id]
        return TlsCertResult(
            id=cfg.id,
            host=cfg.host,
            port=cfg.port,
            status=status_val,
            days_remaining=days,
            not_after=now + timedelta(days=days),
            issuer="CN=Example CA",
            subject=f"CN={cfg.host}",
            sans=[cfg.host],
            detail=f"{days}d remaining",
            checked_at=now,
        )

    async def fake_dns(cfg: DnsCheckConfig) -> DnsCheckResult:
        await _track_slot()
        is_bad = cfg.id == "dns-bad"
        return DnsCheckResult(
            id=cfg.id,
            hostname=cfg.hostname,
            record_type=cfg.record_type,
            resolver=cfg.resolver or "system",
            status="mismatch" if is_bad else "healthy",
            expected_values=list(cfg.expected_values),
            resolved_values=["203.0.113.99"] if is_bad else ["198.51.100.10"],
            latency_ms=8.5 if is_bad else 4.2,
            detail="mismatch" if is_bad else "Resolved 1 A record(s)",
            checked_at=datetime.now(UTC),
        )

    return (
        EdgeProbers(
            http_probe=fake_http,
            tcp_probe=fake_tcp,
            tls_probe=fake_tls,
            dns_probe=fake_dns,
        ),
        stats,
    )


async def test_edge_health_service_concurrency_ring_buffer_issues_and_capability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = [
        {
            "id": "gw-http",
            "name": "Gateway HTTP",
            "kind": "http",
            "url": "https://edge.example.net/healthz",
        },
        {
            "id": "gw-deg",
            "name": "Gateway Redirect",
            "kind": "http",
            "url": "https://redirect.example.net",
        },
        {
            "id": "gw-tcp",
            "name": "Gateway TCP",
            "kind": "tcp",
            "host": "198.51.100.10",
            "port": 443,
        },
    ]
    tls_domains = [
        {
            "id": "tls-ok",
            "host": "edge.example.net",
            "port": 443,
            "warn_days": 21,
            "critical_days": 7,
        },
        {
            "id": "tls-warn",
            "host": "warn.example.net",
            "port": 443,
            "warn_days": 21,
            "critical_days": 7,
        },
        {
            "id": "tls-crit",
            "host": "crit.example.net",
            "port": 443,
            "warn_days": 21,
            "critical_days": 7,
        },
        {
            "id": "tls-exp",
            "host": "exp.example.net",
            "port": 443,
            "warn_days": 21,
            "critical_days": 7,
        },
    ]
    dns_checks = [
        {
            "id": "dns-ok",
            "hostname": "edge.example.net",
            "record_type": "A",
            "resolver": "198.51.100.53",
            "expected_values": ["198.51.100.10"],
        },
        {
            "id": "dns-bad",
            "hostname": "split.example.net",
            "record_type": "A",
            "resolver": "198.51.100.53",
            "expected_values": ["198.51.100.10"],
        },
    ]
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_TARGETS_JSON", json.dumps(targets))
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_TLS_DOMAINS_JSON", json.dumps(tls_domains))
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_DNS_CHECKS_JSON", json.dumps(dns_checks))
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_MAX_CONCURRENCY", "2")
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_HISTORY_SIZE", "4")
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_POLL_INTERVAL_SECONDS", "3600")

    probers, stats = _build_concurrency_probers()

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "edge_health" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = EdgeHealthPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    ctx = PluginContext(
        "edge_health",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(EdgeHealthSettings, "edge_health"),
        dependencies=("ops_audit",),
    )
    assert await plugin.initialize(ctx) is True
    assert plugin.service is not None
    plugin.service.set_probers(probers)
    assert await plugin.start() is True

    # Run 6 probes to exercise ring buffer cap (history_size=4)
    for idx in range(6):
        stats["seq"] = idx
        snapshot = await plugin.service.probe_all_once()

    assert stats["peak"] <= 2
    gw_http = next(t for t in snapshot.targets if t.id == "gw-http")
    assert gw_http.latency_history_ms == [12.0, 13.0, 14.0, 15.0]
    gw_tcp = next(t for t in snapshot.targets if t.id == "gw-tcp")
    assert gw_tcp.status == "down"

    # Capability resolution
    @runtime_checkable
    class _EdgeHealthCapability(Protocol):
        async def get_summary(self) -> EdgeHealthSummaryResponse: ...

    cap_svc = ctx.get_service("edge.health", _EdgeHealthCapability)
    summary = await cap_svc.get_summary()
    assert isinstance(summary, EdgeHealthSummaryResponse)
    assert summary.configured is True
    assert summary.targets_total == 3
    assert summary.targets_healthy == 1
    assert summary.targets_degraded == 1
    assert summary.targets_down == 1
    assert summary.certs_total == 4
    assert summary.certs_expiring_soon == 2
    assert summary.certs_expired == 1
    assert summary.dns_total == 2
    assert summary.dns_failing == 1
    assert summary.min_cert_days_remaining == -2

    issues_by_id = {issue.id: issue for issue in summary.issues}
    assert issues_by_id["gw-deg"].severity == "warning"
    assert issues_by_id["gw-tcp"].severity == "danger"
    assert issues_by_id["tls-warn"].severity == "warning"
    assert issues_by_id["tls-crit"].severity == "danger"
    assert issues_by_id["tls-exp"].severity == "danger"
    assert issues_by_id["dns-bad"].severity == "danger"

    # health_snapshot leaks zero URLs/hostnames/IPs
    health = plugin.health()
    assert health.status is HealthStatus.HEALTHY
    serialized_health = json.dumps(health.model_dump(mode="json"))
    for sensitive in ("edge.example.net", "198.51.100.10", "split.example.net", "203.0.113.99"):
        assert sensitive not in serialized_health

    await plugin.stop()
    assert plugin.service is None


def test_edge_health_routes_rbac_fail_closed_audit_and_guarded_probe_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = [
        {"id": "web", "name": "Web Edge", "kind": "http", "url": "https://edge.example.net/healthz"}
    ]
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_TARGETS_JSON", json.dumps(targets))
    monkeypatch.setenv("RELIAFORGE_EDGE_HEALTH_POLL_INTERVAL_SECONDS", "3600")

    async def _ok_http(cfg: EdgeTargetConfig) -> EndpointProbeResult:
        return EndpointProbeResult(
            id=cfg.id,
            name=cfg.name,
            kind="http",
            target=cfg.url or "",
            status="healthy",
            status_code=200,
            latency_ms=12.3,
            latency_history_ms=[],
            detail="HTTP 200 OK",
            checked_at=datetime.now(UTC),
        )

    async def _no_tcp(cfg: EdgeTargetConfig) -> EndpointProbeResult:
        raise AssertionError("unexpected tcp probe")

    async def _no_tls(cfg: TlsDomainConfig) -> TlsCertResult:
        raise AssertionError("unexpected tls probe")

    async def _no_dns(cfg: DnsCheckConfig) -> DnsCheckResult:
        raise AssertionError("unexpected dns probe")

    orig_async_client = httpx.AsyncClient

    def _mock_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(lambda _req: httpx.Response(200, text="ok"))
        return orig_async_client(*args, **kwargs)

    # 1) Without ops_audit -> fail closed HTTP 503 audit_unavailable on guarded action,
    # while read-only GET /snapshot?refresh=true still runs probe_now directly
    no_audit_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["edge_health"],
    )
    with (
        patch("httpx.AsyncClient", side_effect=_mock_async_client),
        TestClient(create_app(no_audit_settings)) as client,
    ):
        refresh_snap = client.get("/api/v1/plugins/edge_health/snapshot?refresh=true")
        assert refresh_snap.status_code == 200
        assert refresh_snap.json()["summary"]["targets_healthy"] == 1
        assert refresh_snap.json()["last_probed_at"] is not None

        res = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        assert res.status_code == 503
        assert res.json()["detail"] == "audit_unavailable"

    # 2) With ops_audit -> RBAC + IntentStore + ops_audit entry + replay protection + refresh=true
    audit_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "edge_health"],
    )
    app = create_app(audit_settings)
    with (
        patch("httpx.AsyncClient", side_effect=_mock_async_client),
        TestClient(app) as client,
    ):
        plugin = app.state.plugin_manager._records["edge_health"].instance
        assert plugin is not None and plugin.service is not None
        probe_calls = 0

        async def _counting_http(cfg: EdgeTargetConfig) -> EndpointProbeResult:
            nonlocal probe_calls
            probe_calls += 1
            return await _ok_http(cfg)

        plugin.service.set_probers(
            EdgeProbers(
                http_probe=_counting_http, tcp_probe=_no_tcp, tls_probe=_no_tls, dns_probe=_no_dns
            )
        )

        snap = client.get("/api/v1/plugins/edge_health/snapshot")
        assert snap.status_code == 200
        assert snap.json()["summary"]["targets_healthy"] == 1
        initial_calls = probe_calls

        # Cached snapshot does not re-probe, whereas ?refresh=true runs probe_now
        cached_snap = client.get("/api/v1/plugins/edge_health/snapshot")
        assert cached_snap.status_code == 200
        assert probe_calls == initial_calls

        # Viewer role allowed for read-only GET /snapshot?refresh=true,
        # denied for guarded POST action
        async def _viewer_principal() -> Any:
            return SimpleNamespace(identity="viewer@example.com", source="test", role="viewer")

        app.dependency_overrides[current_principal] = _viewer_principal
        viewer_refresh = client.get("/api/v1/plugins/edge_health/snapshot?refresh=true")
        assert viewer_refresh.status_code == 200
        assert probe_calls == initial_calls + 1
        assert len(viewer_refresh.json()["targets"][0]["latency_history_ms"]) >= 2

        denied = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        assert denied.status_code == 403

        # Operator role allowed
        async def _operator_principal() -> Any:
            return SimpleNamespace(identity="alice@example.com", source="test", role="operator")

        app.dependency_overrides[current_principal] = _operator_principal
        preview = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        assert preview.status_code == 200
        preview_body = preview.json()
        assert preview_body["action_id"] == "probe_now"
        assert preview_body["risk"] == "safe"
        token = preview_body["token"]

        # Actor mismatch rejected with 403 and consumes token
        async def _other_operator() -> Any:
            return SimpleNamespace(identity="bob@example.com", source="test", role="operator")

        app.dependency_overrides[current_principal] = _other_operator
        mismatch = client.post("/api/v1/plugins/edge_health/actions/execute", json={"token": token})
        assert mismatch.status_code == 403

        # Re-issue and execute as alice@example.com
        app.dependency_overrides[current_principal] = _operator_principal
        preview2 = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        assert preview2.status_code == 200
        token2 = preview2.json()["token"]

        executed = client.post(
            "/api/v1/plugins/edge_health/actions/execute", json={"token": token2}
        )
        assert executed.status_code == 200
        exec_body = executed.json()
        assert exec_body["status"] == "succeeded"
        assert exec_body["action_id"] == "probe_now"
        assert exec_body["audit_id"].startswith("aud-")

        # Single-use replay -> 404
        replay = client.post("/api/v1/plugins/edge_health/actions/execute", json={"token": token2})
        assert replay.status_code == 404

        # Verify ops_audit recorded the action
        audit_entries = client.get("/api/v1/plugins/ops_audit/entries").json()["entries"]
        assert any(
            e["plugin_id"] == "edge_health" and e["action_id"] == "edge_health.probe_now"
            for e in audit_entries
        )

        # Expired token -> 410
        preview3 = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        token3 = preview3.json()["token"]
        plugin.service._intents._clock = lambda: time.monotonic() + 120.0
        expired = client.post("/api/v1/plugins/edge_health/actions/execute", json={"token": token3})
        assert expired.status_code == 410

        # Stopping ops_audit causes fail-closed 503 on execute
        app.dependency_overrides.clear()
        preview4 = client.post(
            "/api/v1/plugins/edge_health/actions/preview", json={"action": "probe_now"}
        )
        token4 = preview4.json()["token"]
        assert client.post("/api/v1/plugins/ops_audit/stop").status_code == 200
        fail_closed = client.post(
            "/api/v1/plugins/edge_health/actions/execute", json={"token": token4}
        )
        assert fail_closed.status_code == 503
        assert fail_closed.json()["detail"] == "audit_unavailable"

        # Stopping edge_health blocks all routes via require_running
        assert client.post("/api/v1/plugins/edge_health/stop").status_code == 200
        assert client.get("/api/v1/plugins/edge_health/summary").status_code == 503
        assert client.get("/api/v1/plugins/edge_health/snapshot").status_code == 503


async def test_edge_health_plugin_lifecycle_errors_and_prober_fallbacks() -> None:
    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "edge_health" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = EdgeHealthPlugin(manifest)
    assert plugin._on_health_check().status is HealthStatus.DEGRADED

    with pytest.raises(RuntimeError):
        await plugin._on_initialize()
    with pytest.raises(RuntimeError):
        await plugin._on_start()

    # Service-level error handling for TLS/DNS probe crashes & unconfigured preview warning
    settings = EdgeHealthSettings(
        targets_json="[]",
        tls_domains_json=json.dumps([{"id": "tls-err", "host": "edge.example.net"}]),
        dns_checks_json=json.dumps([{"id": "dns-err", "hostname": "edge.example.net"}]),
    )
    svc = EdgeHealthService(settings)

    async def _raise_tls(_cfg: TlsDomainConfig) -> TlsCertResult:
        raise RuntimeError("tls boom")

    async def _raise_dns(_cfg: DnsCheckConfig) -> DnsCheckResult:
        raise RuntimeError("dns boom")

    async def _unused_http(_cfg: EdgeTargetConfig) -> EndpointProbeResult:
        raise AssertionError("unused")

    svc.set_probers(
        EdgeProbers(
            http_probe=_unused_http,
            tcp_probe=_unused_http,
            tls_probe=_raise_tls,
            dns_probe=_raise_dns,
        )
    )
    snap = await svc.get_snapshot()
    assert snap.tls_certs[0].status == "error"
    assert snap.dns_checks[0].status == "error"
    assert len(snap.summary.issues) == 2

    empty_svc = EdgeHealthService(EdgeHealthSettings())

    class _MemRecorder:
        async def record(self, entry: Any) -> Any:
            return entry

        async def query(self, **_: Any) -> list[Any]:
            return []

    services = ServiceContainer()
    services.register("ops_audit.recorder", "ops_audit", _MemRecorder())
    ctx = PluginContext(
        "edge_health",
        services,
        EventBus(1.0),
        manifest.capabilities,
        EdgeHealthSettings(),
        dependencies=("ops_audit",),
    )
    plugin.context = ctx
    preview = empty_svc.preview_probe_now(actor="alice@example.com", role="admin", plugin=plugin)
    assert preview.warnings
    await svc.stop()
