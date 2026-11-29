"""Integration and functional tests for the 3 schema-driven example runbook plugins."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from reliaforge.app import create_app
from reliaforge.config import AppSettings
from reliaforge.services import ServiceRecord

EXAMPLES_ROOT = Path(__file__).resolve().parents[1] / "examples" / "runbooks"
OFFICIAL_PLUGINS_ROOT = (
    Path(__file__).resolve().parents[1] / "src" / "reliaforge_plugins" / "plugins"
)
PROXY_SHARED_SECRET = "example-proxy-shared-secret-32chars"
ALL_EXAMPLE_IDS = {"dns_cache_ops", "endpoint_triage", "backup_verify"}
FORBIDDEN_FAKE_ACTIONS = {
    "dns.flush_cache",
    "dns.reload_zones",
    "endpoint.drain_maintenance",
    "backup.prune_retention",
}


def _dev_settings(
    *,
    include_ops_audit: bool = False,
    include_proxmox: bool = False,
) -> AppSettings:
    extra_plugins: list[str] = []
    if include_ops_audit:
        extra_plugins.append("ops_audit")
    if include_proxmox:
        extra_plugins.append("proxmox")

    if extra_plugins:
        plugin_paths = f"{EXAMPLES_ROOT}{os.pathsep}{OFFICIAL_PLUGINS_ROOT}"
        enabled = [*extra_plugins, "dns_cache_ops", "endpoint_triage", "backup_verify"]
        disabled: list[str] = []
    else:
        plugin_paths = str(EXAMPLES_ROOT)
        enabled = []
        disabled = ["demo", "runbook"]
    return AppSettings(
        _env_file=None,
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=plugin_paths,
        plugin_entry_points=False,
        enabled_plugins=enabled,
        disabled_plugins=disabled,
    )


def _proxy_settings() -> AppSettings:
    return AppSettings(
        _env_file=None,
        environment="production",
        host="0.0.0.0",
        auth_mode="proxy",
        plugin_paths=str(EXAMPLES_ROOT),
        plugin_entry_points=False,
        disabled_plugins=["demo", "runbook"],
        proxy_shared_secret=SecretStr(PROXY_SHARED_SECRET),
        proxy_trusted_networks=["127.0.0.0/8"],
        rbac_operator_groups=("ops-operators",),
        rbac_admin_groups=("ops-admins",),
    )


def _proxy_headers(settings: AppSettings, identity: str, groups: str) -> dict[str, str]:
    return {
        settings.proxy_identity_header: identity,
        settings.proxy_secret_header: PROXY_SHARED_SECRET,
        settings.proxy_groups_header: groups,
    }


def _parse_sse_frames(raw_text: str) -> list[tuple[str | None, str]]:
    frames: list[tuple[str | None, str]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        event_name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        frames.append((event_name, "\n".join(data_lines)))
    return frames


def _get_plugin_instance(client: TestClient, plugin_id: str) -> Any:
    manager = client.app.state.plugin_manager  # type: ignore[attr-defined]
    return manager._records[plugin_id].instance


def _preview_and_execute(
    client: TestClient,
    plugin_id: str,
    action_id: str,
    params: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    preview_resp = client.post(
        f"/api/v1/plugins/{plugin_id}/actions/{action_id}/preview",
        json={"params": params},
        headers=headers,
    )
    assert preview_resp.status_code == 200, preview_resp.text
    preview_data = preview_resp.json()
    execute_resp = client.post(
        f"/api/v1/plugins/{plugin_id}/actions/{action_id}/execute",
        json={"token": preview_data["token"]},
        headers=headers,
    )
    assert execute_resp.status_code == 200, execute_resp.text
    return preview_data, execute_resp.json()


def _build_dns_response_packet(
    query_packet: bytes,
    *,
    rtype: int,
    values: list[str],
    ttl: int = 120,
    aa: bool = True,
    ra: bool = True,
    rcode: int = 0,
) -> bytes:
    txid = struct.unpack("!H", query_packet[:2])[0]
    flags = 0x8100 | (0x0400 if aa else 0) | (0x0080 if ra else 0) | (rcode & 0x0F)
    header = struct.pack("!HHHHHH", txid, flags, 1, len(values), 0, 0)
    question_section = query_packet[12:]
    answers: list[bytes] = []
    for val in values:
        name_ptr = struct.pack("!H", 0xC00C)
        if rtype == 1:
            rdata = ipaddress.IPv4Address(val).packed
        elif rtype == 28:
            rdata = ipaddress.IPv6Address(val).packed
        else:
            labels = val.strip(".").split(".")
            rdata = b"".join(bytes((len(lbl),)) + lbl.encode("ascii") for lbl in labels) + b"\x00"
        answers.append(name_ptr + struct.pack("!HHIH", rtype, 1, ttl, len(rdata)) + rdata)
    return header + question_section + b"".join(answers)


def test_all_three_example_runbooks_boot_and_expose_bilingual_specs() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        catalog = client.get("/api/v1/plugins")
        assert catalog.status_code == 200
        plugins = {item["id"]: item for item in catalog.json()["plugins"]}
        assert set(plugins) == ALL_EXAMPLE_IDS

        expected_nav = {
            "dns_cache_ops": ("DNS Diagnostics", "DNS 诊断与核验", "globe", 40),
            "endpoint_triage": ("Endpoint Triage", "端点排障", "activity", 45),
            "backup_verify": ("Backup Verify", "备份校验", "shield-check", 50),
        }
        expected_actions = {
            "dns_cache_ops": [
                "dns.lookup_compare",
                "dns.multi_resolver_compare",
                "dns.authoritative_latency",
            ],
            "endpoint_triage": [
                "endpoint.http_probe",
                "endpoint.tls_inspect",
                "endpoint.tcp_latency",
            ],
            "backup_verify": [
                "backup.check_freshness",
                "backup.verify_checksums",
                "backup.checksum_audit",
                "backup.proxmox_sla_check",
            ],
        }
        expected_deps = {
            "dns_cache_ops": [{"id": "ops_audit", "version": "^1.0.0", "optional": True}],
            "endpoint_triage": [{"id": "ops_audit", "version": "^1.0.0", "optional": True}],
            "backup_verify": [
                {"id": "ops_audit", "version": "^1.0.0", "optional": True},
                {"id": "proxmox", "version": "^1.0.0", "optional": True},
            ],
        }

        for plugin_id, (label, label_zh, icon, order) in expected_nav.items():
            view = plugins[plugin_id]
            assert view["state"] == "running"
            assert view["health"]["status"] == "healthy"
            assert view["frontend"] == {
                "category": "Operations",
                "ui_mode": "schema",
                "nav": [
                    {
                        "label": label,
                        "label_zh": label_zh,
                        "path": "",
                        "icon": icon,
                        "order": order,
                        "section": "operations",
                    }
                ],
                "provides_themes": [],
                "entry_url": None,
                "style_url": None,
            }
            assert view["dependencies"] == expected_deps[plugin_id]

            spec_resp = client.get(f"/api/v1/plugins/{plugin_id}/spec")
            assert spec_resp.status_code == 200
            spec = spec_resp.json()
            assert spec["plugin_id"] == plugin_id
            assert spec["title"] == label
            assert spec["title_zh"] == label_zh
            assert spec["description"]
            assert spec["description_zh"]
            action_ids = [item["id"] for item in spec["actions"]]
            assert action_ids == expected_actions[plugin_id]
            assert not (set(action_ids) & FORBIDDEN_FAKE_ACTIONS)

            for action in spec["actions"]:
                assert action["title"]
                assert action["title_zh"]
                assert action["description"]
                assert action["description_zh"]
                assert action["risk"] == "safe"
                assert action["confirm"] is False
                schema = action["parameters_schema"]
                assert schema["additionalProperties"] is False
                properties = schema.get("properties", {})
                assert properties
                for prop_name, prop_schema in properties.items():
                    assert str(prop_schema.get("title") or "").strip(), (
                        f"{action['id']}.{prop_name} missing title"
                    )
                    assert str(prop_schema.get("description") or "").strip(), (
                        f"{action['id']}.{prop_name} missing description"
                    )
                    assert str(prop_schema.get("title_zh") or "").strip(), (
                        f"{action['id']}.{prop_name} missing title_zh"
                    )
                    assert str(prop_schema.get("description_zh") or "").strip(), (
                        f"{action['id']}.{prop_name} missing description_zh"
                    )


def test_dns_lookup_compare_replay_and_sse_stream() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        dns_plugin = _get_plugin_instance(client, "dns_cache_ops")

        def fake_lookup(
            hostname: str,
            port: int | None,
            family: int,
            socktype: int,
        ) -> list[tuple[Any, ...]]:
            _ = (hostname, port, socktype)
            if family == socket.AF_INET6:
                return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::10", 0, 0, 0))]
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.10", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.20", 0)),
            ]

        dns_plugin.lookup_fn = fake_lookup

        preview_resp = client.post(
            "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/preview",
            json={
                "params": {
                    "hostname": "api.example.com",
                    "expected_ips": ["198.51.100.10", "203.0.113.20"],
                    "record_type": "A",
                }
            },
        )
        assert preview_resp.status_code == 200
        tok = preview_resp.json()["token"]
        assert preview_resp.json()["target"] == "api.example.com"

        exec_resp = client.post(
            "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/execute",
            json={"token": tok},
        )
        assert exec_resp.status_code == 200
        exec_data = exec_resp.json()
        assert exec_data["status"] == "succeeded"
        assert exec_data["result"]["matched"] is True
        assert exec_data["result"]["resolved_ips"] == ["198.51.100.10", "203.0.113.20"]
        assert isinstance(exec_data["result"]["latency_ms"], float)

        replay = client.post(
            "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/execute",
            json={"token": tok},
        )
        assert replay.status_code == 400

        run_id = exec_data["run_id"]
        run_detail = client.get(f"/api/v1/plugins/dns_cache_ops/runs/{run_id}")
        assert run_detail.status_code == 200
        assert run_detail.json()["action_id"] == "dns.lookup_compare"
        assert len(run_detail.json()["logs"]) >= 2

        sse_resp = client.get(f"/api/v1/plugins/dns_cache_ops/runs/{run_id}/stream")
        assert sse_resp.status_code == 200
        frames = _parse_sse_frames(sse_resp.text)
        assert [name for name, _ in frames if name == "log"]
        assert frames[-1][0] == "done"
        assert json.loads(frames[-1][1])["status"] == "succeeded"

        _, mismatch = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.lookup_compare",
            {
                "hostname": "edge.example.net",
                "expected_ips": ["2001:db8::99"],
                "record_type": "AAAA",
            },
        )
        assert mismatch["result"]["matched"] is False
        assert mismatch["result"]["status"] == "mismatch"
        assert mismatch["result"]["missing_ips"] == ["2001:db8::99"]
        assert mismatch["result"]["unexpected_ips"] == ["2001:db8::10"]

        async def async_lookup(
            _host: str,
            _port: int | None,
            _family: int,
            _socktype: int,
        ) -> list[tuple[Any, ...]]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.42", 0))]

        dns_plugin.lookup_fn = async_lookup
        _, resolved = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.lookup_compare",
            {"hostname": "svc.example.com"},
        )
        assert resolved["result"]["status"] == "resolved"
        assert resolved["result"]["resolved_ips"] == ["198.51.100.42"]

        dns_plugin.lookup_fn = lambda *_args: []
        _, empty_res = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.lookup_compare",
            {"hostname": "empty.example.com"},
        )
        assert empty_res["result"]["status"] == "empty"
        assert empty_res["result"]["matched"] is False

        def failing_lookup(*_args: Any) -> list[tuple[Any, ...]]:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        dns_plugin.lookup_fn = failing_lookup
        _, err_res = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.lookup_compare",
            {"hostname": "missing.example.com", "expected_ips": ["198.51.100.1"]},
        )
        assert err_res["result"]["status"] == "error"
        assert err_res["result"]["missing_ips"] == ["198.51.100.1"]
        assert err_res["result"]["error"]

        assert (
            client.post(
                "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/preview",
                json={"params": {"hostname": "../bad"}},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/preview",
                json={"params": {"hostname": "api.example.com", "expected_ips": ["not-an-ip"]}},
            ).status_code
            == 422
        )


def test_dns_multi_resolver_and_authoritative_latency() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        dns_plugin = _get_plugin_instance(client, "dns_cache_ops")

        async def consistent_wire(
            hostname: str,
            record_type: Literal["A", "AAAA", "CNAME"],
            nameserver: str,
            port: int,
            transport: Literal["udp", "tcp"],
            timeout_seconds: float,
        ) -> dict[str, Any]:
            _ = (hostname, port, transport, timeout_seconds)
            if record_type == "CNAME":
                return {
                    "ok": True,
                    "rcode": 0,
                    "rcode_name": "NOERROR",
                    "flags": {"AA": True, "TC": False, "RA": True},
                    "answer_count": 1,
                    "records": ["edge.example.net"],
                    "ttls": [300],
                    "latency_ms": 8.4,
                }
            return {
                "ok": True,
                "rcode": 0,
                "rcode_name": "NOERROR",
                "flags": {"AA": True, "TC": False, "RA": True},
                "answer_count": 1,
                "records": ["198.51.100.55"],
                "ttls": [60 if nameserver == "1.1.1.1" else 120],
                "latency_ms": 9.5,
            }

        dns_plugin.dns_wire_query_fn = consistent_wire

        _, multi_ok = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.multi_resolver_compare",
            {"hostname": "api.example.com", "record_type": "A"},
        )
        res_ok = multi_ok["result"]
        assert res_ok["consistent"] is True
        assert res_ok["drift_detected"] is False
        assert res_ok["status"] == "consistent"
        assert res_ok["succeeded"] == 3
        assert res_ok["failed"] == 0
        assert len(res_ok["results"]) == 3
        assert res_ok["results"][0]["ips"] == ["198.51.100.55"]
        assert res_ok["results"][0]["min_ttl"] == 60

        def drift_wire(
            _host: str,
            _rtype: Literal["A", "AAAA", "CNAME"],
            nameserver: str,
            _port: int,
            _transport: Literal["udp", "tcp"],
            _timeout: float,
        ) -> dict[str, Any]:
            if nameserver == "8.8.8.8":
                return {
                    "ok": True,
                    "rcode": 0,
                    "records": ["203.0.113.99"],
                    "ttls": [45],
                    "latency_ms": 14.0,
                }
            if nameserver == "9.9.9.9":
                raise TimeoutError("timed out")
            return {
                "ok": True,
                "rcode": 0,
                "records": ["198.51.100.55"],
                "ttls": [90],
                "latency_ms": 10.0,
            }

        dns_plugin.dns_wire_query_fn = drift_wire
        _, multi_drift = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.multi_resolver_compare",
            {
                "hostname": "api.example.com",
                "record_type": "A",
                "resolvers": ["1.1.1.1", "8.8.8.8", "9.9.9.9"],
            },
        )
        res_drift = multi_drift["result"]
        assert res_drift["consistent"] is False
        assert res_drift["drift_detected"] is True
        assert res_drift["status"] == "drift"
        assert res_drift["succeeded"] == 2
        assert res_drift["failed"] == 1

        # Validation error on empty resolvers / invalid resolver
        assert (
            client.post(
                "/api/v1/plugins/dns_cache_ops/actions/dns.multi_resolver_compare/preview",
                json={"params": {"hostname": "api.example.com", "resolvers": []}},
            ).status_code
            == 422
        )

        # Authoritative latency happy path + degraded + unreachable
        dns_plugin.dns_wire_query_fn = consistent_wire
        _, auth_ok = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.authoritative_latency",
            {
                "hostname": "api.example.com",
                "nameserver": "198.51.100.53",
                "port": 53,
                "record_type": "CNAME",
                "transport": "tcp",
                "attempts": 3,
            },
        )
        auth_res = auth_ok["result"]
        assert auth_res["status"] == "healthy"
        assert auth_res["succeeded"] == 3
        assert auth_res["failed"] == 0
        assert auth_res["min_ms"] == 8.4
        assert auth_res["avg_ms"] == 8.4
        assert auth_res["max_ms"] == 8.4
        assert auth_res["flags"] == {"AA": True, "TC": False, "RA": True}
        assert auth_res["rcode"] == 0
        assert auth_res["rcode_name"] == "NOERROR"
        assert auth_res["answer_count"] == 1
        assert auth_res["records"] == ["edge.example.net"]

        attempt_counter = 0

        def flaky_wire(*_args: Any) -> dict[str, Any]:
            nonlocal attempt_counter
            attempt_counter += 1
            if attempt_counter == 2:
                raise TimeoutError("timeout")
            return {
                "ok": True,
                "rcode": 0,
                "rcode_name": "NOERROR",
                "flags": {"AA": False, "TC": True, "RA": True},
                "answer_count": 2,
                "records": ["198.51.100.1", "198.51.100.2"],
                "latency_ms": 5.0 * attempt_counter,
            }

        dns_plugin.dns_wire_query_fn = flaky_wire
        _, auth_deg = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.authoritative_latency",
            {"hostname": "api.example.com", "attempts": 3},
        )
        assert auth_deg["result"]["status"] == "degraded"
        assert auth_deg["result"]["succeeded"] == 2
        assert auth_deg["result"]["failed"] == 1
        assert auth_deg["result"]["flags"] == {"AA": False, "TC": True, "RA": True}

        def dead_wire(*_args: Any) -> dict[str, Any]:
            raise OSError("network unreachable")

        dns_plugin.dns_wire_query_fn = dead_wire
        _, auth_down = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.authoritative_latency",
            {"hostname": "api.example.com", "attempts": 2},
        )
        assert auth_down["result"]["status"] == "unreachable"
        assert auth_down["result"]["succeeded"] == 0
        assert auth_down["result"]["failed"] == 2


@pytest.mark.asyncio
async def test_dns_wire_udp_and_tcp_roundtrip_over_loopback() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        dns_plugin = _get_plugin_instance(client, "dns_cache_ops")

        class UdpServerProtocol(asyncio.DatagramProtocol):
            def connection_made(self, transport: asyncio.BaseTransport) -> None:
                self._transport = cast(asyncio.DatagramTransport, transport)

            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                reply = _build_dns_response_packet(
                    data,
                    rtype=1,
                    values=["198.51.100.77"],
                    ttl=180,
                )
                self._transport.sendto(reply, addr)

        loop = asyncio.get_running_loop()
        udp_transport, _ = await loop.create_datagram_endpoint(
            UdpServerProtocol,
            local_addr=("127.0.0.1", 0),
        )
        udp_port = udp_transport.get_extra_info("sockname")[1]

        async def handle_tcp(
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
        ) -> None:
            try:
                raw_len = await reader.readexactly(2)
                (qlen,) = struct.unpack("!H", raw_len)
                query = await reader.readexactly(qlen)
                reply = _build_dns_response_packet(
                    query,
                    rtype=28,
                    values=["2001:db8::77"],
                    ttl=240,
                )
                writer.write(struct.pack("!H", len(reply)) + reply)
                await writer.drain()
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()

        tcp_server = await asyncio.start_server(handle_tcp, "127.0.0.1", 0)
        tcp_port = tcp_server.sockets[0].getsockname()[1]

        try:
            udp_res = await dns_plugin.dns_wire_query_fn(
                "api.example.com",
                "A",
                "127.0.0.1",
                udp_port,
                "udp",
                2.0,
            )
            assert udp_res["ok"] is True
            assert udp_res["records"] == ["198.51.100.77"]
            assert udp_res["min_ttl"] == 180
            assert udp_res["flags"]["AA"] is True

            tcp_res = await dns_plugin.dns_wire_query_fn(
                "api.example.com",
                "AAAA",
                "127.0.0.1",
                tcp_port,
                "tcp",
                2.0,
            )
            assert tcp_res["ok"] is True
            assert tcp_res["records"] == ["2001:db8::77"]
            assert tcp_res["min_ttl"] == 240
            assert tcp_res["transport"] == "tcp"
        finally:
            udp_transport.close()
            tcp_server.close()
            await tcp_server.wait_closed()


def test_endpoint_triage_http_probe() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        # Invalid URLs rejected 422
        assert (
            client.post(
                "/api/v1/plugins/endpoint_triage/actions/endpoint.http_probe/preview",
                json={"params": {"url": "ftp://edge.example.net/health"}},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/plugins/endpoint_triage/actions/endpoint.http_probe/preview",
                json={"params": {"url": "https://user:pass@example.com/health"}},
            ).status_code
            == 422
        )

        # Real httpx redirect chain + security header audit via MockTransport
        def mock_handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == "https://api.example.com/old":
                return httpx.Response(301, headers={"Location": "/v2/health"})
            if str(request.url) == "https://api.example.com/v2/health":
                return httpx.Response(302, headers={"Location": "https://edge.example.com/healthz"})
            if str(request.url) == "https://edge.example.com/healthz":
                return httpx.Response(
                    200,
                    headers={
                        "Strict-Transport-Security": "max-age=31536000",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
            if str(request.url) == "https://loop.example.com/a":
                return httpx.Response(302, headers={"Location": "https://loop.example.com/b"})
            if str(request.url) == "https://loop.example.com/b":
                return httpx.Response(302, headers={"Location": "https://loop.example.com/a"})
            return httpx.Response(503)

        transport = httpx.MockTransport(mock_handler)
        real_async_client = httpx.AsyncClient
        with patch(
            "httpx.AsyncClient",
            side_effect=lambda **kw: real_async_client(transport=transport, **kw),
        ):
            _, chain_res = _preview_and_execute(
                client,
                "endpoint_triage",
                "endpoint.http_probe",
                {
                    "url": "https://api.example.com/old",
                    "expected_status": 200,
                    "follow_redirects": True,
                    "max_redirects": 5,
                },
            )
            res = chain_res["result"]
            assert res["status"] == "healthy"
            assert res["matched_expected"] is True
            assert res["final_url"] == "https://edge.example.com/healthz"
            assert res["redirect_count"] == 2
            assert [hop["status_code"] for hop in res["redirect_chain"]] == [301, 302, 200]
            assert res["security_headers"]["strict-transport-security"] == "max-age=31536000"
            assert res["security_headers"]["x-content-type-options"] == "nosniff"
            assert res["missing_security_headers"] == [
                "content-security-policy",
                "x-frame-options",
                "referrer-policy",
            ]
            assert len(res["security_warnings"]) == 3

            _, no_follow = _preview_and_execute(
                client,
                "endpoint_triage",
                "endpoint.http_probe",
                {
                    "url": "https://api.example.com/old",
                    "expected_status": 301,
                    "follow_redirects": False,
                },
            )
            assert no_follow["result"]["status"] == "healthy"
            assert no_follow["result"]["redirect_count"] == 0
            assert len(no_follow["result"]["redirect_chain"]) == 1

            _, loop_res = _preview_and_execute(
                client,
                "endpoint_triage",
                "endpoint.http_probe",
                {
                    "url": "https://loop.example.com/a",
                    "follow_redirects": True,
                    "max_redirects": 2,
                },
            )
            assert loop_res["result"]["status"] == "unreachable"
            assert "Exceeded max_redirects" in str(loop_res["result"]["error"])

            _, mismatch_res = _preview_and_execute(
                client,
                "endpoint_triage",
                "endpoint.http_probe",
                {"url": "https://slow.example.com/healthz", "expected_status": 200},
            )
            assert mismatch_res["result"]["status"] == "mismatch"
            assert mismatch_res["result"]["matched_expected"] is False

        # ConnectError handling on HTTP probe
        err_transport = httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused", request=req))
        )
        with patch(
            "httpx.AsyncClient",
            side_effect=lambda **kw: real_async_client(transport=err_transport, **kw),
        ):
            _, down_http = _preview_and_execute(
                client,
                "endpoint_triage",
                "endpoint.http_probe",
                {"url": "https://down.example.com/health"},
            )
        assert down_http["result"]["status"] == "unreachable"
        assert down_http["result"]["reachable"] is False


def test_endpoint_triage_tls_inspect() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        triage_plugin = _get_plugin_instance(client, "endpoint_triage")

        assert (
            client.post(
                "/api/v1/plugins/endpoint_triage/actions/endpoint.tls_inspect/preview",
                json={"params": {"host": "api.example.com:443"}},
            ).status_code
            == 422
        )

        async def fake_tls_probe(
            host: str,
            port: int,
            timeout_seconds: float,
        ) -> dict[str, Any]:
            _ = (port, timeout_seconds)
            if "expired" in host:
                days = -3
            elif "expiring" in host:
                days = 10
            else:
                days = 60
            expiry = datetime.now(UTC) + timedelta(days=days)
            return {
                "protocol": "TLSv1.3",
                "cipher": "TLS_AES_256_GCM_SHA384",
                "subject_cn": host,
                "issuer": "Example Authority (Example Intermediate CA)",
                "san_dns_names": [host, f"www.{host}"],
                "not_after": expiry.isoformat().replace("+00:00", "Z"),
                "days_remaining": days,
                "error": None,
            }

        triage_plugin.tls_probe_fn = fake_tls_probe
        _, tls_ok = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tls_inspect",
            {"host": "api.example.com", "port": 443, "warn_days": 21},
        )
        assert tls_ok["result"]["status"] == "healthy"
        assert tls_ok["result"]["protocol"] == "TLSv1.3"
        assert tls_ok["result"]["cipher"] == "TLS_AES_256_GCM_SHA384"
        assert tls_ok["result"]["subject_cn"] == "api.example.com"
        assert tls_ok["result"]["issuer"] == "Example Authority (Example Intermediate CA)"
        assert tls_ok["result"]["san_dns_names"] == ["api.example.com", "www.api.example.com"]
        assert tls_ok["result"]["expiry_warning"] is False

        _, tls_soon = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tls_inspect",
            {"host": "expiring.example.com", "port": 443, "warn_days": 21},
        )
        assert tls_soon["result"]["status"] == "expiring_soon"
        assert tls_soon["result"]["expiry_warning"] is True

        _, tls_exp = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tls_inspect",
            {"host": "expired.example.com", "port": 443, "warn_days": 21},
        )
        assert tls_exp["result"]["status"] == "expired"
        assert tls_exp["result"]["expiry_warning"] is True


def test_endpoint_triage_tcp_latency() -> None:
    app = create_app(_dev_settings())
    with TestClient(app) as client:
        triage_plugin = _get_plugin_instance(client, "endpoint_triage")

        lat_iter = iter([10.0, 20.0, 30.0, 40.0])
        triage_plugin.tcp_connect_fn = lambda _h, _p, _t: next(lat_iter)
        _, tcp_ok = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tcp_latency",
            {"host": "api.example.com", "port": 443, "attempts": 4},
        )
        tcp_res = tcp_ok["result"]
        assert tcp_res["status"] == "healthy"
        assert tcp_res["succeeded"] == 4
        assert tcp_res["failed"] == 0
        assert tcp_res["success_rate_pct"] == 100.0
        assert tcp_res["min_ms"] == 10.0
        assert tcp_res["avg_ms"] == 25.0
        assert tcp_res["p95_ms"] == 40.0
        assert tcp_res["max_ms"] == 40.0

        seq_calls = 0

        def partial_tcp(_h: str, _p: int, _t: float) -> float:
            nonlocal seq_calls
            seq_calls += 1
            if seq_calls == 2:
                raise TimeoutError("timed out")
            return 12.0

        triage_plugin.tcp_connect_fn = partial_tcp
        _, tcp_deg = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tcp_latency",
            {"host": "api.example.com", "port": 443, "attempts": 4},
        )
        assert tcp_deg["result"]["status"] == "degraded"
        assert tcp_deg["result"]["succeeded"] == 3
        assert tcp_deg["result"]["failed"] == 1
        assert tcp_deg["result"]["success_rate_pct"] == 75.0

        def failing_tcp(_h: str, _p: int, _t: float) -> float:
            raise OSError("refused")

        triage_plugin.tcp_connect_fn = failing_tcp
        _, tcp_down = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.tcp_latency",
            {"host": "api.example.com", "port": 443, "attempts": 2},
        )
        assert tcp_down["result"]["status"] == "unreachable"
        assert tcp_down["result"]["succeeded"] == 0
        assert tcp_down["result"]["success_rate_pct"] == 0.0


@pytest.mark.asyncio
async def test_endpoint_triage_real_loopback_tcp_and_tls_helpers() -> None:
    from examples.runbooks.endpoint_triage import plugin as et_plugin

    # RDN issuer formatting O (CN)
    issuer_rdn = (
        (("countryName", "US"),),
        (("organizationName", "Let's Encrypt"),),
        (("commonName", "R10"),),
    )
    assert et_plugin._format_ca_issuer(issuer_rdn) == "Let's Encrypt (R10)"
    assert (
        et_plugin._format_subject_cn(((("commonName", "api.example.com"),),)) == "api.example.com"
    )
    assert et_plugin._extract_san_dns_names(
        (("DNS", "api.example.com"), ("IP Address", "198.51.100.1"))
    ) == ["api.example.com"]

    # Real loopback TCP server for _default_tcp_connect and _default_tls_probe closed port
    async def noop_handler(
        _reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

    server = await asyncio.start_server(noop_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        rtt = await et_plugin._default_tcp_connect("127.0.0.1", port, 2.0)
        assert rtt >= 0.0
    finally:
        server.close()
        await server.wait_closed()

    # Closed port on _default_tls_probe returns structured error without raising
    tls_err = await et_plugin._default_tls_probe("127.0.0.1", port, 1.0)
    assert tls_err["status"] == "error"
    assert tls_err["error"]


def test_backup_verify_freshness_checksums_audit_and_traversal(tmp_path: Path) -> None:
    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir()
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("do-not-read", encoding="utf-8")

    base_ts = datetime(2026, 11, 20, 12, 0, tzinfo=UTC).timestamp()
    names = ["db-01.tar.gz", "db-02.tar.gz", "db-03.tar.gz", "db-04.tar.gz"]
    for idx, name in enumerate(names):
        path = snap_dir / name
        path.write_bytes(f"backup-payload-{idx}".encode() * 4)
        mtime = base_ts + (idx * 3600)
        os.utime(path, (mtime, mtime))

    newest_path = snap_dir / "db-04.tar.gz"
    os.utime(newest_path, None)

    app = create_app(_dev_settings())
    with TestClient(app) as client:
        # Reject '..' traversal across all local filesystem actions
        for action_id, bad_params in [
            ("backup.check_freshness", {"backup_dir": f"{snap_dir}/../escape"}),
            (
                "backup.verify_checksums",
                {"backup_dir": str(snap_dir), "checksum_file": "../SHA256SUMS"},
            ),
            ("backup.checksum_audit", {"backup_dir": str(snap_dir), "pattern": "../*.tar.gz"}),
        ]:
            assert (
                client.post(
                    f"/api/v1/plugins/backup_verify/actions/{action_id}/preview",
                    json={"params": bad_params},
                ).status_code
                == 422
            )

        # Missing dir check
        _, missing_dir = _preview_and_execute(
            client,
            "backup_verify",
            "backup.check_freshness",
            {"backup_dir": str(tmp_path / "absent")},
        )
        assert missing_dir["result"]["status"] == "missing"

        # Freshness pass
        _, fresh_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.check_freshness",
            {
                "backup_dir": str(snap_dir),
                "pattern": "*.tar.gz",
                "max_age_hours": 1.0,
                "min_size_bytes": 10,
            },
        )
        assert fresh_res["result"]["status"] == "fresh"
        assert fresh_res["result"]["newest_file"] == "db-04.tar.gz"
        assert fresh_res["result"]["matched_count"] == 4

        # Freshness too_small & stale
        _, small_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.check_freshness",
            {
                "backup_dir": str(snap_dir),
                "pattern": "*.tar.gz",
                "max_age_hours": 1.0,
                "min_size_bytes": 10000,
            },
        )
        assert small_res["result"]["status"] == "too_small"

        old_ts = (datetime.now(UTC) - timedelta(hours=12)).timestamp()
        os.utime(newest_path, (old_ts, old_ts))
        _, stale_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.check_freshness",
            {
                "backup_dir": str(snap_dir),
                "pattern": "*.tar.gz",
                "max_age_hours": 1.0,
                "min_size_bytes": 10,
            },
        )
        assert stale_res["result"]["status"] == "stale"

        # Restore newest_path timestamp to now for checksum audit
        os.utime(newest_path, None)

        # Real SHA-256 checksum_audit
        _, audit_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.checksum_audit",
            {
                "backup_dir": str(snap_dir),
                "pattern": "*.tar.gz",
                "max_age_hours": 1.0,
                "max_files": 10,
            },
        )
        audit = audit_res["result"]
        assert audit["status"] == "fresh"
        assert audit["total_matched"] == 4
        assert audit["audited_count"] == 4
        assert audit["fresh_count"] == 1
        assert audit["stale_count"] == 3
        assert audit["newest_file"] == "db-04.tar.gz"
        expected_hash4 = hashlib.sha256(newest_path.read_bytes()).hexdigest()
        assert audit["files"][0]["filename"] == "db-04.tar.gz"
        assert audit["files"][0]["sha256"] == expected_hash4
        assert f"{expected_hash4}  db-04.tar.gz" in audit["manifest_text"]

        # Empty pattern audit
        _, empty_audit = _preview_and_execute(
            client,
            "backup_verify",
            "backup.checksum_audit",
            {"backup_dir": str(snap_dir), "pattern": "*.zst"},
        )
        assert empty_audit["result"]["status"] == "empty"
        assert empty_audit["result"]["audited_count"] == 0

        # SHA-256 checksums: verified + mismatched + missing
        hash1 = hashlib.sha256((snap_dir / "db-01.tar.gz").read_bytes()).hexdigest()
        wrong_hash = "0" * 64
        checksum_manifest = snap_dir / "SHA256SUMS"
        checksum_manifest.write_text(
            f"# header comment\n{hash1} *db-01.tar.gz\n{wrong_hash}  db-02.tar.gz\n"
            f"{hash1}  db-missing.tar.gz\n",
            encoding="utf-8",
        )
        _, sums_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.verify_checksums",
            {"backup_dir": str(snap_dir), "checksum_file": "SHA256SUMS"},
        )
        assert sums_res["result"]["total"] == 3
        assert sums_res["result"]["verified"] == 1
        assert sums_res["result"]["mismatched"] == 1
        assert sums_res["result"]["missing"] == 1
        assert sums_res["result"]["all_verified"] is False

        # Traversal entry inside SHA256SUMS must fail safely without reading outside_file
        outside_hash = hashlib.sha256(outside_file.read_bytes()).hexdigest()
        (snap_dir / "BADSUMS").write_text(
            f"{outside_hash}  ../outside.txt\n",
            encoding="utf-8",
        )
        _, bad_sums_res = _preview_and_execute(
            client,
            "backup_verify",
            "backup.verify_checksums",
            {"backup_dir": str(snap_dir), "checksum_file": "BADSUMS"},
        )
        assert bad_sums_res["status"] == "failed"
        assert bad_sums_res["summary"] == "Action failed (ValueError)"
        assert any(
            "Rejected unsafe checksum path" in entry["message"] for entry in bad_sums_res["logs"]
        )


def test_backup_proxmox_sla_check_configured_and_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Without proxmox plugin loaded at all
    with TestClient(create_app(_dev_settings())) as client:
        _, no_pve = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48},
        )
        assert no_pve["result"]["proxmox_available"] is False
        assert no_pve["result"]["status"] == "unavailable"
        assert "proxmox" in no_pve["result"]["message"].lower()

    # 2. With proxmox plugin loaded, unconfigured (returns [])
    monkeypatch.setenv("RELIAFORGE_PROXMOX_API_URL", "")
    with TestClient(create_app(_dev_settings(include_proxmox=True))) as client:
        _, unconf_pve = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 24},
        )
        assert unconf_pve["result"]["proxmox_available"] is False
        assert unconf_pve["result"]["status"] == "unavailable"

        # 3. Inject configured mock proxmox.inventory capability into service container
        class FakeProxmoxInventory:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]:
                if self.mode == "error":
                    raise RuntimeError("upstream down")
                job_ok = SimpleNamespace(
                    upid="UPID:pve-01:vzdump:ok",
                    vmid="101",
                    guest_name="app-vm",
                    status="OK",
                    state="stopped",
                    starttime=1764400000,
                    endtime=1764400120,
                    duration_seconds=120,
                    size_bytes=1048576,
                    storage="nas-backups",
                    ok=True,
                )
                job_fail = SimpleNamespace(
                    upid="UPID:pve-02:vzdump:fail",
                    vmid="102",
                    guest_name="db-vm",
                    status="ERROR",
                    state="stopped",
                    starttime=1764400000,
                    endtime=1764400030,
                    duration_seconds=30,
                    size_bytes=None,
                    storage="nas-backups",
                    ok=False,
                )
                return [
                    SimpleNamespace(
                        node="pve-01",
                        stale_threshold_hours=stale_hours,
                        last_success_timestamp=1764400120,
                        age_hours=2.5,
                        stale=False,
                        total_recent=1,
                        failed_recent=0,
                        jobs=[job_ok],
                    ),
                    SimpleNamespace(
                        node="pve-02",
                        stale_threshold_hours=stale_hours,
                        last_success_timestamp=1764200000,
                        age_hours=60.0,
                        stale=self.mode == "stale",
                        total_recent=1,
                        failed_recent=1,
                        jobs=[job_fail],
                    ),
                ]

        manager = client.app.state.plugin_manager  # type: ignore[attr-defined]
        fake_provider = FakeProxmoxInventory("stale")
        manager._services._records["proxmox.inventory"] = ServiceRecord(
            name="proxmox.inventory",
            provider="proxmox",
            instance=fake_provider,
        )

        _, stale_pve = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48},
        )
        assert stale_pve["result"]["proxmox_available"] is True
        assert stale_pve["result"]["status"] == "stale"
        assert stale_pve["result"]["sla_met"] is False
        assert stale_pve["result"]["nodes_checked"] == 2
        assert stale_pve["result"]["stale_nodes"] == ["pve-02"]
        assert stale_pve["result"]["failed_recent_jobs"] == 1

        # Filter to healthy node pve-01
        _, filtered_ok = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48, "node": "pve-01"},
        )
        assert filtered_ok["result"]["status"] == "healthy"
        assert filtered_ok["result"]["sla_met"] is True
        assert filtered_ok["result"]["nodes_checked"] == 1

        # Unknown node filter
        _, missing_node = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48, "node": "pve-99"},
        )
        assert missing_node["result"]["status"] == "not_found"

        # Degraded (not stale, failed job)
        fake_provider.mode = "degraded"
        _, degraded_pve = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48},
        )
        assert degraded_pve["result"]["status"] == "degraded"

        # Upstream exception handled gracefully
        fake_provider.mode = "error"
        _, err_pve = _preview_and_execute(
            client,
            "backup_verify",
            "backup.proxmox_sla_check",
            {"stale_hours": 48},
        )
        assert err_pve["result"]["proxmox_available"] is True
        assert err_pve["result"]["status"] == "error"


def test_rbac_enforcement_and_stopped_plugin_isolation(tmp_path: Path) -> None:
    proxy_settings = _proxy_settings()
    viewer_headers = _proxy_headers(proxy_settings, "viewer-1", "readers")
    operator_headers = _proxy_headers(proxy_settings, "operator-1", "ops-operators")
    admin_headers = _proxy_headers(proxy_settings, "admin-1", "ops-admins")

    snap = tmp_path / "snap-1.tar.gz"
    snap.write_bytes(b"ok-backup-bytes")
    digest = hashlib.sha256(snap.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{digest}  snap-1.tar.gz\n", encoding="utf-8")

    with TestClient(create_app(proxy_settings), client=("127.0.0.1", 50000)) as client:
        dns_plugin = _get_plugin_instance(client, "dns_cache_ops")
        dns_plugin.lookup_fn = lambda *_args: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.10", 0))
        ]
        dns_plugin.dns_wire_query_fn = lambda *_args: {
            "ok": True,
            "rcode": 0,
            "rcode_name": "NOERROR",
            "flags": {"AA": True, "TC": False, "RA": True},
            "answer_count": 1,
            "records": ["198.51.100.10"],
            "ttls": [60],
            "latency_ms": 4.0,
        }

        triage_plugin = _get_plugin_instance(client, "endpoint_triage")
        triage_plugin.http_probe_fn = lambda *_args: {
            "reachable": True,
            "status_code": 200,
            "latency_ms": 5.0,
            "headers": {},
        }
        triage_plugin.tls_probe_fn = lambda host, _port, _timeout: {
            "protocol": "TLSv1.3",
            "cipher": "TLS_AES_256_GCM_SHA384",
            "subject_cn": host,
            "issuer": "Example CA",
            "san_dns_names": [host],
            "days_remaining": 45,
        }
        triage_plugin.tcp_connect_fn = lambda *_args: 6.5

        # Viewer allowed on safe viewer checks (200)
        viewer_cases: list[tuple[str, str, dict[str, Any]]] = [
            ("dns_cache_ops", "dns.lookup_compare", {"hostname": "api.example.com"}),
            ("endpoint_triage", "endpoint.http_probe", {"url": "https://api.example.com/health"}),
            ("endpoint_triage", "endpoint.tls_inspect", {"host": "api.example.com"}),
            ("backup_verify", "backup.check_freshness", {"backup_dir": str(tmp_path)}),
            ("backup_verify", "backup.proxmox_sla_check", {"stale_hours": 48}),
        ]
        for plugin_id, action_id, params in viewer_cases:
            _, res = _preview_and_execute(
                client, plugin_id, action_id, params, headers=viewer_headers
            )
            assert res["status"] == "succeeded"

        # Viewer rejected (403) on operator actions
        operator_cases: list[tuple[str, str, dict[str, Any]]] = [
            ("dns_cache_ops", "dns.multi_resolver_compare", {"hostname": "api.example.com"}),
            ("dns_cache_ops", "dns.authoritative_latency", {"hostname": "api.example.com"}),
            ("endpoint_triage", "endpoint.tcp_latency", {"host": "api.example.com"}),
            ("backup_verify", "backup.verify_checksums", {"backup_dir": str(tmp_path)}),
            ("backup_verify", "backup.checksum_audit", {"backup_dir": str(tmp_path)}),
        ]
        for plugin_id, action_id, params in operator_cases:
            assert (
                client.post(
                    f"/api/v1/plugins/{plugin_id}/actions/{action_id}/preview",
                    json={"params": params},
                    headers=viewer_headers,
                ).status_code
                == 403
            )

        # Operator allowed on operator actions
        for plugin_id, action_id, params in operator_cases:
            _, res = _preview_and_execute(
                client,
                plugin_id,
                action_id,
                params,
                headers=operator_headers,
            )
            assert res["status"] == "succeeded"

        # Stopped plugin returns 503 across runbook endpoints
        stop_resp = client.post("/api/v1/plugins/dns_cache_ops/stop", headers=admin_headers)
        assert stop_resp.status_code == 200
        assert (
            client.get("/api/v1/plugins/dns_cache_ops/spec", headers=viewer_headers).status_code
            == 503
        )
        assert (
            client.post(
                "/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/preview",
                json={"params": {"hostname": "api.example.com"}},
                headers=viewer_headers,
            ).status_code
            == 503
        )


def test_ops_audit_records_runbook_executions_when_coloaded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", "")
    snap_dir = tmp_path / "audited-backups"
    snap_dir.mkdir()
    (snap_dir / "nightly.tar.gz").write_bytes(b"nightly-backup-archive")

    app = create_app(_dev_settings(include_ops_audit=True))
    with TestClient(app) as client:
        dns_plugin = _get_plugin_instance(client, "dns_cache_ops")
        dns_plugin.dns_wire_query_fn = lambda *_args: {
            "ok": True,
            "rcode": 0,
            "records": ["198.51.100.10"],
            "ttls": [120],
            "latency_ms": 6.0,
        }
        triage_plugin = _get_plugin_instance(client, "endpoint_triage")
        triage_plugin.http_probe_fn = lambda *_args: {
            "reachable": True,
            "status_code": 200,
            "latency_ms": 8.0,
            "headers": {},
        }

        _, dns_exec = _preview_and_execute(
            client,
            "dns_cache_ops",
            "dns.multi_resolver_compare",
            {"hostname": "api.example.com"},
        )
        _, triage_exec = _preview_and_execute(
            client,
            "endpoint_triage",
            "endpoint.http_probe",
            {"url": "https://api.example.com/status"},
        )
        _, backup_exec = _preview_and_execute(
            client,
            "backup_verify",
            "backup.checksum_audit",
            {"backup_dir": str(snap_dir), "pattern": "*.tar.gz"},
        )

        for executed in (dns_exec, triage_exec, backup_exec):
            assert executed["audit_id"] is not None
            assert executed["audit_id"].startswith("aud-")

        audit_resp = client.get("/api/v1/plugins/ops_audit/entries?limit=20&offset=0")
        assert audit_resp.status_code == 200
        entries = audit_resp.json()["entries"]
        recorded_pairs = {(entry["plugin_id"], entry["action_id"]) for entry in entries}
        assert {
            ("dns_cache_ops", "dns.multi_resolver_compare"),
            ("endpoint_triage", "endpoint.http_probe"),
            ("backup_verify", "backup.checksum_audit"),
        }.issubset(recorded_pairs)


def test_dns_wire_parser_and_resolver_validation_edge_cases() -> None:
    from examples.runbooks.dns_cache_ops import plugin as dns_mod

    assert dns_mod._split_resolver_host_port("198.51.100.53:5353") == ("198.51.100.53", 5353)
    assert dns_mod._split_resolver_host_port("[2001:db8::53]:5353") == ("2001:db8::53", 5353)
    assert dns_mod._normalize_resolver_spec("[2001:db8::53]:5353") == "[2001:db8::53]:5353"
    assert dns_mod._normalize_resolver_spec("198.51.100.53:53") == "198.51.100.53"

    for bad_spec in ("", "[2001:db8::1", "[2001:db8::1]bad", "198.51.100.1:0", "198.51.100.1:abc"):
        with pytest.raises(ValueError):
            dns_mod._split_resolver_host_port(bad_spec)

    txid, cname_query = dns_mod.build_dns_query("www.example.com", "CNAME")
    cname_pkt = _build_dns_response_packet(
        cname_query,
        rtype=5,
        values=["edge.example.net"],
        ttl=90,
    )
    parsed_cname = dns_mod.parse_dns_response(cname_pkt, expected_txid=txid, record_type="CNAME")
    assert parsed_cname["ok"] is True
    assert parsed_cname["records"] == ["edge.example.net"]
    assert parsed_cname["min_ttl"] == 90

    servfail_pkt = _build_dns_response_packet(cname_query, rtype=1, values=[], rcode=2)
    parsed_fail = dns_mod.parse_dns_response(servfail_pkt, expected_txid=txid, record_type="A")
    assert parsed_fail["ok"] is False
    assert parsed_fail["rcode_name"] == "SERVFAIL"

    # Truncated, TXID mismatch, and pointer loop safety
    with pytest.raises(ValueError):
        dns_mod.parse_dns_response(b"\x00\x01", expected_txid=1, record_type="A")
    with pytest.raises(ValueError):
        dns_mod.parse_dns_response(cname_pkt, expected_txid=(txid ^ 1), record_type="CNAME")
    loop_pkt = struct.pack("!HHHHHH", 1, 0x8100, 1, 0, 0, 0) + struct.pack("!H", 0xC00C)
    with pytest.raises(ValueError):
        dns_mod.read_dns_name(loop_pkt, 12)


@pytest.mark.asyncio
async def test_endpoint_triage_tls_mock_handshake_and_helpers() -> None:
    from examples.runbooks.endpoint_triage import plugin as et_mod

    assert et_mod._validate_host_literal("2001:db8::1") == "2001:db8::1"
    with pytest.raises(ValueError):
        et_mod._validate_host_literal("bad host/path")

    assert et_mod._format_ca_issuer(((("organizationName", "Example CA"),),)) == "Example CA"
    assert et_mod._format_ca_issuer(((("countryName", "US"),),)) == "countryName=US"
    assert et_mod._parse_not_after("2027-01-01T00:00:00Z") is not None
    assert et_mod._parse_not_after("not-a-date") is None

    class FakeSslObject:
        def version(self) -> str:
            return "TLSv1.3"

        def cipher(self) -> tuple[str, str, int]:
            return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

        def getpeercert(self) -> dict[str, Any]:
            future = datetime.now(UTC) + timedelta(days=45)
            return {
                "subject": ((("commonName", "api.example.com"),),),
                "issuer": (
                    (("organizationName", "Example Org"),),
                    (("commonName", "Example CA"),),
                ),
                "subjectAltName": (("DNS", "api.example.com"), ("DNS", "www.api.example.com")),
                "notAfter": future.strftime("%b %d %H:%M:%S %Y GMT"),
            }

    class FakeWriter:
        def get_extra_info(self, name: str) -> Any:
            return FakeSslObject() if name == "ssl_object" else None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    async def fake_open_connection(*_args: Any, **_kwargs: Any) -> tuple[None, FakeWriter]:
        return None, FakeWriter()

    with patch("asyncio.open_connection", side_effect=fake_open_connection):
        res = await et_mod._default_tls_probe("api.example.com", 443, 2.0)
    assert res["protocol"] == "TLSv1.3"
    assert res["cipher"] == "TLS_AES_256_GCM_SHA384"
    assert res["subject_cn"] == "api.example.com"
    assert res["issuer"] == "Example Org (Example CA)"
    assert res["san_dns_names"] == ["api.example.com", "www.api.example.com"]
    assert isinstance(res["days_remaining"], int) and res["days_remaining"] >= 44

    expired_err = ssl.SSLCertVerificationError(1, "certificate has expired")
    with patch("asyncio.open_connection", side_effect=expired_err):
        err_res = await et_mod._default_tls_probe("expired.example.com", 443, 2.0)
    assert err_res["status"] == "expired"


def test_backup_verify_edge_cases_and_missing_manifests(tmp_path: Path) -> None:
    from examples.runbooks.backup_verify import plugin as bv_mod

    with pytest.raises(ValueError):
        bv_mod._validate_safe_filename("/abs/SHA256SUMS")
    with pytest.raises(ValueError):
        bv_mod._validate_optional_node("bad/node")
    with pytest.raises(ValueError):
        bv_mod._resolve_contained_child(tmp_path, "/etc/passwd")

    app = create_app(_dev_settings())
    with TestClient(app) as client:
        _, missing_audit = _preview_and_execute(
            client,
            "backup_verify",
            "backup.checksum_audit",
            {"backup_dir": str(tmp_path / "missing-dir")},
        )
        assert missing_audit["result"]["status"] == "missing"

        _, missing_sums_dir = _preview_and_execute(
            client,
            "backup_verify",
            "backup.verify_checksums",
            {"backup_dir": str(tmp_path / "missing-dir")},
        )
        assert missing_sums_dir["status"] == "failed"

        bad_dir = tmp_path / "bad-manifest"
        bad_dir.mkdir()
        (bad_dir / "SHA256SUMS").write_text("not-a-valid-sha256-line\n", encoding="utf-8")
        _, bad_line = _preview_and_execute(
            client,
            "backup_verify",
            "backup.verify_checksums",
            {"backup_dir": str(bad_dir)},
        )
        assert bad_line["status"] == "failed"
