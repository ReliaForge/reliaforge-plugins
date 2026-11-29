"""Integration and unit tests for the proxmox plugin."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import websockets.asyncio.server
from fastapi.testclient import TestClient
from pydantic import SecretStr
from reliaforge.app import create_app
from reliaforge.auth import ManagementPrincipal
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import PluginState
from reliaforge.plugins.manager import PluginManager
from starlette.websockets import WebSocketDisconnect

from reliaforge_plugins._shared.guards import RoleName
from reliaforge_plugins._shared.intents import IntentStore

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _make_proxy_settings(*, enabled_plugins: list[str]) -> tuple[AppSettings, dict[str, str]]:
    shared_secret = "example-proxy-secret-value-at-least-32-chars"
    settings = AppSettings(
        environment="production",
        host="0.0.0.0",
        auth_mode="proxy",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=enabled_plugins,
        proxy_shared_secret=SecretStr(shared_secret),
        proxy_trusted_networks=["127.0.0.0/8"],
    )
    headers = {
        settings.proxy_identity_header: "sre-alice",
        settings.proxy_secret_header: shared_secret,
    }
    return settings, headers


def _build_pve_fixtures() -> dict[str, Any]:
    return {
        "/api2/json/nodes": [
            {
                "node": "pve-01",
                "status": "online",
                "cpu": 0.12,
                "maxcpu": 16,
                "mem": 16_000_000_000,
                "maxmem": 32_000_000_000,
                "uptime": 86400,
            }
        ],
        "/api2/json/nodes/pve-01/version": {"version": "9.1.1"},
        "/api2/json/cluster/resources": [
            {
                "vmid": 102,
                "type": "qemu",
                "name": "cluster-01",
                "node": "pve-01",
                "status": "running",
                "cpu": 0.08,
                "maxcpu": 8,
                "mem": 8_000_000_000,
                "maxmem": 16_000_000_000,
                "disk": 50_000_000_000,
                "maxdisk": 320_000_000_000,
                "uptime": 86400,
                "tags": "k3s;prod",
            },
            {
                "vmid": 103,
                "type": "lxc",
                "name": "dns-01",
                "node": "pve-01",
                "status": "running",
                "cpu": 0.02,
                "maxcpu": 2,
                "mem": 256_000_000,
                "maxmem": 1_000_000_000,
                "disk": 1_000_000_000,
                "maxdisk": 8_000_000_000,
                "uptime": 43200,
                "tags": "infra",
            },
        ],
        "/api2/json/nodes/pve-01/qemu": [
            {
                "vmid": 102,
                "name": "cluster-01",
                "status": "running",
                "cpu": 0.08,
                "cpus": 8,
                "mem": 8_000_000_000,
                "maxmem": 16_000_000_000,
                "disk": 50_000_000_000,
                "maxdisk": 320_000_000_000,
                "uptime": 86400,
                "tags": "k3s",
            }
        ],
        "/api2/json/nodes/pve-01/lxc": [
            {
                "vmid": 103,
                "name": "dns-01",
                "status": "running",
                "cpu": 0.02,
                "cpus": 2,
                "mem": 256_000_000,
                "maxmem": 1_000_000_000,
                "disk": 1_000_000_000,
                "maxdisk": 8_000_000_000,
                "uptime": 43200,
                "tags": "infra,dns",
            }
        ],
        "/api2/json/nodes/pve-01/storage": [
            {
                "storage": "fast-vm",
                "type": "lvmthin",
                "active": 1,
                "used": 60_000_000_000,
                "total": 460_000_000_000,
                "avail": 400_000_000_000,
            }
        ],
        "/api2/json/nodes/pve-01/rrddata": [
            {
                "time": 1732700000,
                "cpu": 0.12,
                "memused": 16_000_000_000,
                "memtotal": 32_000_000_000,
                "netin": 1024.0,
                "netout": 512.0,
            }
        ],
        "/api2/json/nodes/pve-01/qemu/102/rrddata": [
            {
                "time": 1732700000,
                "cpu": 0.08,
                "memused": 8_000_000_000,
                "memtotal": 16_000_000_000,
                "netin": 512.0,
                "netout": 256.0,
            }
        ],
        "/api2/json/nodes/pve-01/tasks": [
            {
                "upid": "UPID:pve-01:00001234:00012345:6746E8B0:qmstart:102:auditor@pve:",
                "type": "qmstart",
                "status": "OK",
                "user": "auditor@pve",
                "starttime": 1732700000,
                "endtime": 1732700005,
                "id": "102",
            }
        ],
        "/api2/json/nodes/pve-01/syslog": [{"n": 1, "t": "systemd[1]: Started PVE."}],
    }


def _build_pve_mock_transport(
    *,
    recorded_actions: list[tuple[str, str]] | None = None,
    fail_nodes: bool = False,
) -> httpx.MockTransport:
    actions = recorded_actions if recorded_actions is not None else []
    fixtures = _build_pve_fixtures()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == (
            "PVEAPIToken=auditor@pve!reliaforge=example-pve-token-secret"
        )
        path = request.url.path
        if fail_nodes and path == "/api2/json/nodes":
            return httpx.Response(503, json={"data": None})
        if request.method == "GET" and path in fixtures:
            return httpx.Response(200, json={"data": fixtures[path]})
        if request.method == "GET" and "/tasks/" in path and path.endswith("/status"):
            return httpx.Response(200, json={"data": {"status": "stopped", "exitstatus": "OK"}})
        if request.method == "GET" and "/tasks/" in path and path.endswith("/log"):
            return httpx.Response(200, json={"data": [{"n": 1, "t": "TASK OK"}]})
        if request.method == "POST" and "/status/" in path:
            actions.append((request.method, path))
            upid = "UPID:pve-01:00005678:00012346:6746E9B0:qmreboot:102:auditor@pve:"
            return httpx.Response(200, json={"data": upid})
        if request.method == "POST" and path == "/api2/json/nodes/pve-01/lxc/103/termproxy":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "port": 5900,
                        "ticket": "PVEVNC:example-ticket+value",
                        "user": "auditor@pve!reliaforge",
                        "upid": "UPID:pve-01:termproxy",
                    }
                },
            )
        return httpx.Response(404, json={"data": None})

    return httpx.MockTransport(handler)


def _configure_proxmox_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    read_only: bool = True,
    allowed_action_vmids: list[int] | None = None,
    enable_terminal: bool = False,
    allowed_terminal_vmids: list[int] | None = None,
    max_terminal_sessions: int = 4,
    idle_timeout: float = 900.0,
) -> None:
    monkeypatch.setenv("RELIAFORGE_PROXMOX_API_URL", "https://pve.example.com:8006")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_TOKEN_ID", "auditor@pve!reliaforge")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_TOKEN_SECRET", "example-pve-token-secret")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_READ_ONLY", "true" if read_only else "false")
    monkeypatch.setenv(
        "RELIAFORGE_PROXMOX_ALLOWED_ACTION_VMIDS",
        json.dumps(allowed_action_vmids or []),
    )
    monkeypatch.setenv("RELIAFORGE_PROXMOX_ENABLE_TERMINAL", "true" if enable_terminal else "false")
    monkeypatch.setenv(
        "RELIAFORGE_PROXMOX_ALLOWED_TERMINAL_VMIDS",
        json.dumps(allowed_terminal_vmids or []),
    )
    monkeypatch.setenv("RELIAFORGE_PROXMOX_MAX_TERMINAL_SESSIONS", str(max_terminal_sessions))
    monkeypatch.setenv("RELIAFORGE_PROXMOX_TERMINAL_IDLE_TIMEOUT_SECONDS", str(idle_timeout))


def test_proxmox_unconfigured_starts_degraded_without_leaks() -> None:
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        catalog = client.get("/api/v1/plugins/proxmox").json()
        assert catalog["state"] == "running"
        assert catalog["health"] == {"status": "degraded", "details": {"configured": False}}

        overview = client.get("/api/v1/plugins/proxmox/overview", headers=headers)
        assert overview.status_code == 200
        assert overview.json() == {
            "configured": False,
            "read_only": True,
            "console_web_url": None,
            "nodes": [],
            "counts": {"vms_running": 0, "vms_total": 0, "lxcs_running": 0, "lxcs_total": 0},
        }
        assert (
            client.get("/api/v1/plugins/proxmox/nodes/pve-01/guests", headers=headers).status_code
            == 503
        )


def test_proxmox_read_endpoints_capabilities_and_health_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = _build_pve_mock_transport()

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        overview = client.get("/api/v1/plugins/proxmox/overview", headers=headers).json()
        assert overview["configured"] is True
        assert overview["read_only"] is True
        assert overview["console_web_url"] == "https://pve.example.com:8006"
        assert overview["counts"] == {
            "vms_running": 1,
            "vms_total": 1,
            "lxcs_running": 1,
            "lxcs_total": 1,
        }
        assert overview["nodes"][0]["pve_version"] == "9.1.1"

        guests = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/guests",
            headers=headers,
        ).json()
        assert [item["vmid"] for item in guests["guests"]] == [102, 103]
        assert guests["guests"][0]["console_url"] == (
            "https://pve.example.com:8006/#v1:0:=qemu/102"
        )
        assert guests["guests"][0]["allowed_actions"] == []
        assert guests["guests"][1]["tags"] == ["infra", "dns"]

        storage = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/storage",
            headers=headers,
        ).json()
        assert storage["storages"][0]["storage"] == "fast-vm"
        assert storage["storages"][0]["active"] is True

        node_rrd = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/rrd?timeframe=day",
            headers=headers,
        ).json()
        assert node_rrd["timeframe"] == "day"
        assert len(node_rrd["points"]) == 1

        guest_rrd = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/rrd?timeframe=week",
            headers=headers,
        ).json()
        assert guest_rrd["timeframe"] == "week"

        tasks = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/tasks?limit=10",
            headers=headers,
        ).json()
        upid = tasks["tasks"][0]["upid"]
        assert tasks["tasks"][0]["vmid"] == "102"

        task_log = client.get(
            f"/api/v1/plugins/proxmox/nodes/pve-01/tasks/{upid}/log",
            headers=headers,
        ).json()
        assert task_log["exitstatus"] == "OK"
        assert task_log["lines"] == [{"n": 1, "t": "TASK OK"}]

        syslog = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/syslog?limit=50",
            headers=headers,
        ).json()
        assert syslog["lines"][0]["t"] == "systemd[1]: Started PVE."

        assert (
            client.get(
                "/api/v1/plugins/proxmox/nodes/..bad/guests",
                headers=headers,
            ).status_code
            == 400
        )

        inventory: Any = app.state.plugin_manager._services.get("proxmox.inventory")
        loop = asyncio.new_event_loop()
        try:
            cap_overview = loop.run_until_complete(inventory.get_overview())
            cap_guests = loop.run_until_complete(inventory.list_all_guests())
        finally:
            loop.close()
        assert cap_overview.counts.vms_total == 1
        assert [guest.node for guest in cap_guests] == ["pve-01", "pve-01"]

        fail_transport = _build_pve_mock_transport(fail_nodes=True)
        plugin._service._client._http._client._transport = fail_transport
        loop2 = asyncio.new_event_loop()
        try:
            loop2.run_until_complete(plugin._service.refresh_health())
        finally:
            loop2.close()
        health_payload = client.get("/api/v1/plugins/proxmox").json()["health"]
        assert health_payload["status"] == "degraded"
        assert "pve.example.com" not in json.dumps(health_payload)
        assert "example-pve-token-secret" not in json.dumps(health_payload)


def test_proxmox_actions_fail_closed_audit_intent_checks_and_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=False, allowed_action_vmids=[102])
    settings, alice_headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    bob_headers = {**alice_headers, settings.proxy_identity_header: "sre-bob"}

    recorded_actions: list[tuple[str, str]] = []
    app = create_app(settings)
    proxmox_plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert proxmox_plugin is not None
    proxmox_plugin.http_transport = _build_pve_mock_transport(recorded_actions=recorded_actions)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        denied = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/lxc/103/actions/preview",
            json={"action": "reboot"},
            headers=alice_headers,
        )
        assert denied.status_code == 403

        preview = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "reboot"},
            headers=alice_headers,
        )
        assert preview.status_code == 200
        preview_data = preview.json()
        token = preview_data["token"]
        assert preview_data["risk"] == "reversible"
        assert preview_data["target"] == "pve-01/qemu/102"

        mismatch = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": token},
            headers=bob_headers,
        )
        assert mismatch.status_code == 409
        assert recorded_actions == []

        replay = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": token},
            headers=alice_headers,
        )
        assert replay.status_code == 404

        preview2 = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "stop"},
            headers=alice_headers,
        )
        assert preview2.status_code == 200
        assert preview2.json()["risk"] == "sensitive"
        proxmox_plugin._service._settings.allowed_action_vmids.clear()
        revoked = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": preview2.json()["token"]},
            headers=alice_headers,
        )
        assert revoked.status_code == 403
        assert recorded_actions == []

        proxmox_plugin._service._settings.allowed_action_vmids.append(102)
        preview3 = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "reboot"},
            headers=alice_headers,
        )
        assert preview3.status_code == 200
        executed = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": preview3.json()["token"]},
            headers=alice_headers,
        )
        assert executed.status_code == 200
        exec_json = executed.json()
        assert exec_json["status"] == "succeeded"
        assert exec_json["action_id"] == "reboot"
        assert exec_json["details"]["upid"].startswith("UPID:pve-01:")
        assert recorded_actions == [("POST", "/api2/json/nodes/pve-01/qemu/102/status/reboot")]

        assert (
            client.post("/api/v1/plugins/ops_audit/stop", headers=alice_headers).status_code == 200
        )
        no_audit = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "reboot"},
            headers=alice_headers,
        )
        assert no_audit.status_code == 503
        assert no_audit.json()["detail"] == "audit_unavailable"


@contextlib.asynccontextmanager
async def _local_pve_ws_server(
    *,
    accept_auth: bool = True,
    received_frames: list[Any] | None = None,
    captured_headers: dict[str, str] | None = None,
    captured_query: dict[str, list[str]] | None = None,
    server_output: bytes = b"root@dns-01:~# ",
) -> AsyncIterator[str]:
    frames = received_frames if received_frames is not None else []
    headers_out = captured_headers if captured_headers is not None else {}
    query_out = captured_query if captured_query is not None else {}

    async def ws_handler(conn: websockets.asyncio.server.ServerConnection) -> None:
        if conn.request is not None:
            for key, val in conn.request.headers.items():
                headers_out[key.lower()] = val
            parsed = urlsplit(conn.request.path)
            query_out.update(parse_qs(parsed.query))
        first = await conn.recv()
        frames.append(("handshake", first))
        if not accept_auth:
            await conn.send(b"ERR")
            await conn.close()
            return
        await conn.send(b"OK")
        if server_output:
            await conn.send(server_output)
        async for msg in conn:
            frames.append(msg)

    async with websockets.asyncio.server.serve(
        ws_handler,
        "127.0.0.1",
        0,
        subprotocols=[websockets.typing.Subprotocol("binary")],
    ) as server:
        sockets = list(server.sockets)
        port = sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def test_proxmox_lxc_terminal_real_websockets_framing_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=True,
        enable_terminal=True,
        allowed_terminal_vmids=[103],
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    app = create_app(settings)
    proxmox_plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert proxmox_plugin is not None
    proxmox_plugin.http_transport = _build_pve_mock_transport()
    proxmox_plugin.terminal_heartbeat_interval = 0.05
    proxmox_plugin.terminal_idle_check_interval = 0.02

    received_frames: list[Any] = []
    captured_headers: dict[str, str] = {}
    captured_query: dict[str, list[str]] = {}

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with pytest.raises(WebSocketDisconnect) as denied_ws:
            with client.websocket_connect(
                "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/999/terminal",
                headers=headers,
            ):
                pass
        assert denied_ws.value.code == 1008

        ws_base_holder: list[str] = []
        loop = asyncio.new_event_loop()
        stop_event = asyncio.Event()

        async def _server_task() -> None:
            async with _local_pve_ws_server(
                received_frames=received_frames,
                captured_headers=captured_headers,
                captured_query=captured_query,
            ) as url:
                ws_base_holder.append(url)
                await stop_event.wait()

        thread = threading.Thread(
            target=loop.run_until_complete,
            args=(_server_task(),),
            daemon=True,
        )
        thread.start()
        while not ws_base_holder:
            time.sleep(0.005)
        local_ws_base = ws_base_holder[0]

        original_vnc_url = proxmox_plugin._service._client.vnc_websocket_url

        def patched_vnc_url(node: str, vmid: int, *, port: int | str, ticket: str) -> str:
            upstream = original_vnc_url(node, vmid, port=port, ticket=ticket)
            return f"{local_ws_base}{urlsplit(upstream).path}?{urlsplit(upstream).query}"

        proxmox_plugin._service._client.vnc_websocket_url = patched_vnc_url

        try:
            with client.websocket_connect(
                "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
                headers=headers,
            ) as ws:
                prompt = ws.receive_bytes()
                assert prompt == b"root@dns-01:~# "

                utf8_bytes = "你好".encode()
                assert len(utf8_bytes) == 6
                ws.send_bytes(utf8_bytes)
                ws.send_text('{"type":"resize","cols":120,"rows":36}')
                ws.send_text('{"type":"ping"}')
                pong = ws.receive_json()
                assert pong == {"type": "pong"}
                time.sleep(0.08)
                ws.close()
                time.sleep(0.05)
        finally:
            loop.call_soon_threadsafe(stop_event.set)
            thread.join(timeout=2.0)
            loop.close()

        assert captured_headers["authorization"] == (
            "PVEAPIToken=auditor@pve!reliaforge=example-pve-token-secret"
        )
        assert captured_query["port"] == ["5900"]
        assert captured_query["vncticket"] == ["PVEVNC:example-ticket+value"]
        assert received_frames[0] == (
            "handshake",
            b"auditor@pve!reliaforge:PVEVNC:example-ticket+value\n",
        )
        assert b"0:6:" + "你好".encode() in received_frames
        assert b"1:120:36:" in received_frames
        assert b"2" in received_frames

        audit = client.get(
            "/api/v1/plugins/ops_audit/entries?plugin=proxmox",
            headers=headers,
        ).json()
        outcomes = [item["metadata"].get("raw_outcome") for item in audit["entries"]]
        assert "started" in outcomes
        assert "closed" in outcomes
        closed_entries = [
            item for item in audit["entries"] if item["metadata"].get("raw_outcome") == "closed"
        ]
        assert len(closed_entries) == 1
        closed_entry = closed_entries[0]
        assert "duration" in closed_entry["summary"].lower()
        assert closed_entry["metadata"]["duration_seconds"] >= 0.0
        assert closed_entry["metadata"]["bytes_in"] == 6
        assert closed_entry["metadata"]["bytes_out"] == len(b"root@dns-01:~# ")


def test_proxmox_lxc_terminal_auth_rejection_fail_closed_and_stopped_1013(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=True,
        enable_terminal=True,
        allowed_terminal_vmids=[103],
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    app = create_app(settings)
    proxmox_plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert proxmox_plugin is not None
    proxmox_plugin.http_transport = _build_pve_mock_transport()

    class _RejectingUpstreamWs:
        async def send(self, _: object) -> None:
            return None

        async def recv(self) -> bytes:
            return b"ERR"

        async def close(self) -> None:
            return None

    async def reject_connect(*_args: Any, **_kwargs: Any) -> _RejectingUpstreamWs:
        return _RejectingUpstreamWs()

    proxmox_plugin.ws_connect = reject_connect

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with client.websocket_connect(
            "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
            headers=headers,
        ) as ws:
            err_msg = ws.receive_json()
            assert err_msg == {"type": "error", "reason": "pve_console_auth_rejected"}

        assert client.post("/api/v1/plugins/ops_audit/stop", headers=headers).status_code == 200
        with pytest.raises(WebSocketDisconnect) as no_audit_ws:
            with client.websocket_connect(
                "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
                headers=headers,
            ):
                pass
        assert no_audit_ws.value.code == 1013

        assert client.post("/api/v1/plugins/proxmox/stop", headers=headers).status_code == 200
        with pytest.raises(WebSocketDisconnect) as stopped_ws:
            with client.websocket_connect(
                "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
                headers=headers,
            ):
                pass
        assert stopped_ws.value.code == 1013


async def test_proxmox_plugin_stop_closes_active_sessions_with_1001(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=True,
        enable_terminal=True,
        allowed_terminal_vmids=[103],
    )
    manager = PluginManager(
        (PLUGINS_ROOT,),
        operation_timeout_seconds=5.0,
        event_handler_timeout_seconds=1.0,
        enabled_plugins=["ops_audit", "proxmox"],
    )
    manager.discover()
    manager.validate()
    proxmox = manager._records["proxmox"].instance
    assert proxmox is not None
    cast(Any, proxmox).http_transport = _build_pve_mock_transport()
    await manager.start_all()

    class _TrackedWs:
        def __init__(self) -> None:
            self.closed: list[tuple[int, str | None]] = []

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            self.closed.append((code, reason))

    tracked = _TrackedWs()
    cast(Any, proxmox).require_sessions().register(
        tracked,
        actor="alice",
        target="pve-01/lxc/103",
    )

    await manager.stop_plugin("proxmox", actor="alice")
    assert tracked.closed == [(1001, "Plugin stopping")]
    assert proxmox.state is PluginState.STOPPED
    await manager.stop_all()


def test_proxmox_intent_store_isolation_check() -> None:
    store = IntentStore()
    assert len(store) == 0
    manifest_text = (PLUGINS_ROOT / "proxmox" / "manifest.json").read_text(encoding="utf-8")
    assert json.loads(manifest_text)["version"] == "1.0.0"


def _build_edge_pve_transport(
    state: dict[str, bool],
) -> httpx.MockTransport:
    base_transport = _build_pve_mock_transport()

    def edge_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api2/json/nodes/pve-01/qemu":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "vmid": 104,
                            "name": "stopped-vm",
                            "status": "stopped",
                            "cpu": 0.0,
                            "cpus": 2,
                            "mem": 0,
                            "maxmem": 2_000_000_000,
                            "disk": 0,
                            "maxdisk": 20_000_000_000,
                            "uptime": 0,
                            "tags": "",
                        }
                    ]
                },
            )
        if path == "/api2/json/nodes/pve-01/lxc":
            return httpx.Response(200, json={"data": []})
        if state["fail_status"] and "/status/" in path:
            return httpx.Response(500, json={"data": None})
        if state["fail_termproxy"] and path.endswith("/termproxy"):
            return httpx.Response(502, json={"data": None})
        return cast(httpx.Response, base_transport.handler(request))

    return httpx.MockTransport(edge_handler)


def test_proxmox_error_mapping_capabilities_and_terminal_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=False,
        allowed_action_vmids=[102, 104],
        enable_terminal=True,
        allowed_terminal_vmids=[103],
        max_terminal_sessions=1,
        idle_timeout=0.05,
    )
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    app = create_app(settings)
    proxmox_plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert proxmox_plugin is not None

    state = {"fail_status": False, "fail_termproxy": False}
    proxmox_plugin.http_transport = _build_edge_pve_transport(state)
    proxmox_plugin.terminal_heartbeat_interval = 0.05
    proxmox_plugin.terminal_idle_check_interval = 0.02

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        guests = client.get("/api/v1/plugins/proxmox/nodes/pve-01/guests", headers=headers).json()
        assert guests["guests"][0]["allowed_actions"] == ["start"]

        assert (
            client.get(
                "/api/v1/plugins/proxmox/nodes/pve-01/tasks/..bad/log",
                headers=headers,
            ).status_code
            == 400
        )

        tasks_cap: Any = app.state.plugin_manager._services.get("proxmox.tasks")
        actions_cap: Any = app.state.plugin_manager._services.get("proxmox.actions")
        loop = asyncio.new_event_loop()
        try:
            task_list = loop.run_until_complete(tasks_cap.get_node_tasks("pve-01", limit=5))
            assert len(task_list.tasks) == 1
            pv = loop.run_until_complete(
                actions_cap.preview_action(
                    actor="sre-alice",
                    node="pve-01",
                    kind="qemu",
                    vmid=102,
                    action="reboot",
                )
            )
            state["fail_status"] = True
            with pytest.raises(RuntimeError, match="Proxmox API returned HTTP 500"):
                loop.run_until_complete(
                    actions_cap.execute_action(
                        actor="sre-alice",
                        node="pve-01",
                        kind="qemu",
                        vmid=102,
                        token=pv.token,
                    )
                )
        finally:
            loop.close()

        failed_entries = client.get(
            "/api/v1/plugins/ops_audit/entries?plugin=proxmox&status=failed",
            headers=headers,
        ).json()
        assert failed_entries["total"] == 1

        state["fail_termproxy"] = True
        with client.websocket_connect(
            "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
            headers=headers,
        ) as ws:
            assert ws.receive_json() == {"type": "error", "reason": "pve_termproxy_failed"}

        state["fail_termproxy"] = False

        class _QuietUpstreamWs:
            async def send(self, _: object) -> None:
                return None

            async def recv(self) -> bytes:
                return b"OK"

            def __aiter__(self) -> _QuietUpstreamWs:
                return self

            async def __anext__(self) -> bytes:
                await asyncio.sleep(5)
                raise StopAsyncIteration

            async def close(self) -> None:
                return None

        async def quiet_connect(*_args: Any, **_kwargs: Any) -> _QuietUpstreamWs:
            return _QuietUpstreamWs()

        proxmox_plugin.ws_connect = quiet_connect
        with client.websocket_connect(
            "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
            headers=headers,
        ) as ws:
            err = ws.receive_json()
            assert err == {"type": "error", "reason": "session_idle_timeout"}

        # Pre-mutation audit write failure aborts BEFORE calling PVE upstream.
        pv_pre = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "reboot"},
            headers=headers,
        )
        assert pv_pre.status_code == 200
        audit_plugin: Any = app.state.plugin_manager._records["ops_audit"].instance
        assert audit_plugin is not None

        async def broken_record(_entry: Any) -> Any:
            raise RuntimeError("sqlite error")

        audit_plugin._service.record = broken_record
        state["fail_status"] = False
        pre_fail_exec = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": pv_pre.json()["token"]},
            headers=headers,
        )
        assert pre_fail_exec.status_code == 503
        assert pre_fail_exec.json()["detail"] == "audit_unavailable"


class _RolePrincipal(ManagementPrincipal):
    role: RoleName = "admin"


def _patch_role_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_auth(conn: Any, settings: Any) -> ManagementPrincipal:
        identity = conn.headers.get(settings.proxy_identity_header, "sre-alice").strip()
        role = conn.headers.get("x-test-role", "").strip()
        if not role:
            return ManagementPrincipal(identity=identity, source="proxy")
        return _RolePrincipal(identity=identity, source="proxy", role=cast(RoleName, role))

    monkeypatch.setattr("reliaforge.auth.authenticate_connection", _fake_auth)


def _build_snapshot_rbac_transport(
    recorded: list[tuple[str, str, dict[str, Any]]],
) -> httpx.MockTransport:
    base_transport = _build_pve_mock_transport()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/api2/json/nodes/pve-01/qemu/102/snapshot":
            recorded.append(("POST", path, dict(parse_qs(request.content.decode("utf-8")))))
            return httpx.Response(200, json={"data": "UPID:pve-01:snapcreate"})
        if request.method == "POST" and path.endswith("/rollback"):
            recorded.append(("POST", path, {}))
            return httpx.Response(200, json={"data": "UPID:pve-01:snaprollback"})
        if request.method == "DELETE" and "/snapshot/" in path:
            recorded.append(("DELETE", path, {}))
            return httpx.Response(200, json={"data": "UPID:pve-01:snapdelete"})
        return cast(httpx.Response, base_transport.handler(request))

    return httpx.MockTransport(handler)


def test_proxmox_rbac_guards_actions_and_snapshots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=False,
        allowed_action_vmids=[102],
        enable_terminal=True,
        allowed_terminal_vmids=[103],
    )
    _patch_role_auth(monkeypatch)
    settings, base_headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    recorded: list[tuple[str, str, dict[str, Any]]] = []

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = _build_snapshot_rbac_transport(recorded)

    viewer_headers = {**base_headers, "x-test-role": "viewer"}
    operator_headers = {**base_headers, "x-test-role": "operator"}
    admin_headers = {**base_headers, "x-test-role": "admin"}

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Viewer may read inventory, but is blocked on all write actions.
        assert (
            client.get("/api/v1/plugins/proxmox/overview", headers=viewer_headers).status_code
            == 200
        )
        for act, extra in (
            ("start", {}),
            ("reboot", {}),
            ("create_snapshot", {"snapname": "snap1"}),
            ("stop", {}),
            ("rollback_snapshot", {"snapname": "snap1"}),
            ("delete_snapshot", {"snapname": "snap1"}),
        ):
            resp = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
                json={"action": act, **extra},
                headers=viewer_headers,
            )
            assert resp.status_code == 403

        assert (
            client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
                json={"token": "example-token-placeholder"},
                headers=viewer_headers,
            ).status_code
            == 403
        )

        # Operator may preview/execute standard actions and create_snapshot, but not admin actions.
        op_preview = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "create_snapshot", "snapname": "op-snap"},
            headers=operator_headers,
        )
        assert op_preview.status_code == 200
        op_exec = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": op_preview.json()["token"]},
            headers=operator_headers,
        )
        assert op_exec.status_code == 200

        for admin_act, extra in (
            ("stop", {}),
            ("rollback_snapshot", {"snapname": "op-snap"}),
            ("delete_snapshot", {"snapname": "op-snap"}),
        ):
            denied = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
                json={"action": admin_act, **extra},
                headers=operator_headers,
            )
            assert denied.status_code == 403

            adm_pv = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
                json={"action": admin_act, **extra},
                headers=admin_headers,
            )
            assert adm_pv.status_code == 200
            op_exec_denied = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
                json={"token": adm_pv.json()["token"]},
                headers=operator_headers,
            )
            assert op_exec_denied.status_code == 403

            adm_exec = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
                json={"token": adm_pv.json()["token"]},
                headers=admin_headers,
            )
            assert adm_exec.status_code == 200
        assert len(recorded) == 3


def test_proxmox_rbac_guards_terminal_websocket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(
        monkeypatch,
        read_only=True,
        enable_terminal=True,
        allowed_terminal_vmids=[103],
    )
    _patch_role_auth(monkeypatch)
    settings, base_headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = _build_pve_mock_transport()

    class _AckRejectWs:
        async def send(self, _: object) -> None:
            return None

        async def recv(self) -> bytes:
            return b"ERR"

        async def close(self) -> None:
            return None

    async def connect_reject(*_a: Any, **_kw: Any) -> _AckRejectWs:
        return _AckRejectWs()

    plugin.ws_connect = connect_reject

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for role in ("viewer", "operator"):
            with pytest.raises(WebSocketDisconnect) as denied_ws:
                with client.websocket_connect(
                    "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
                    headers={**base_headers, "x-test-role": role},
                ):
                    pass
            assert denied_ws.value.code == 1008

        with client.websocket_connect(
            "/api/v1/plugins/proxmox/ws/nodes/pve-01/lxc/103/terminal",
            headers={**base_headers, "x-test-role": "admin"},
        ) as ws:
            assert ws.receive_json() == {"type": "error", "reason": "pve_console_auth_rejected"}


def test_proxmox_snapshots_lifecycle_validation_and_intent_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=False, allowed_action_vmids=[102, 103])
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "proxmox"])
    base_transport = _build_pve_mock_transport()
    upstream_calls: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/api2/json/nodes/pve-01/qemu/102/snapshot":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "name": "current",
                            "description": "You are here!",
                            "parent": "pre-upgrade",
                            "running": 1,
                        },
                        {
                            "name": "pre-upgrade",
                            "description": "Before patch",
                            "snaptime": 1732700200,
                            "vmstate": 1,
                            "parent": "baseline",
                        },
                        {
                            "name": "baseline",
                            "description": "Initial",
                            "snaptime": 1732700000,
                            "vmstate": 0,
                            "parent": "",
                        },
                    ]
                },
            )
        if request.method == "POST" and path.endswith("/snapshot"):
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            upstream_calls.append(("POST", path, form))
            return httpx.Response(200, json={"data": "UPID:pve-01:qmsnap"})
        if request.method == "POST" and path.endswith("/rollback"):
            upstream_calls.append(("POST", path, {}))
            return httpx.Response(200, json={"data": "UPID:pve-01:qmrollback"})
        if request.method == "DELETE" and "/snapshot/" in path:
            upstream_calls.append(("DELETE", path, {}))
            return httpx.Response(200, json={"data": "UPID:pve-01:qmdelsnap"})
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        listed = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/snapshots",
            headers=headers,
        )
        assert listed.status_code == 200
        snaps = listed.json()["snapshots"]
        assert [item["name"] for item in snaps] == ["pre-upgrade", "baseline"]
        assert snaps[0]["vmstate"] is True
        assert snaps[0]["parent"] == "baseline"
        assert snaps[0]["is_current"] is False
        assert snaps[1]["parent"] is None

        # Invalid snapshot names rejected with HTTP 400.
        for bad_name in (None, "", "1bad", "bad/slash", "current", "x" * 45):
            bad_resp = client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
                json={"action": "create_snapshot", "snapname": bad_name},
                headers=headers,
            )
            assert bad_resp.status_code == 400

        # QEMU create_snapshot with include_ram=True sends vmstate=1.
        pv_qemu = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={
                "action": "create_snapshot",
                "snapname": "snap-ram",
                "description": "With memory",
                "include_ram": True,
            },
            headers=headers,
        )
        assert pv_qemu.status_code == 200
        assert pv_qemu.json()["risk"] == "reversible"
        exec_qemu = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": pv_qemu.json()["token"]},
            headers=headers,
        )
        assert exec_qemu.status_code == 200
        assert exec_qemu.json()["details"]["snapname"] == "snap-ram"

        # LXC create_snapshot ignores include_ram (no vmstate sent).
        pv_lxc = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/lxc/103/actions/preview",
            json={
                "action": "create_snapshot",
                "snapname": "ct-snap",
                "include_ram": True,
            },
            headers=headers,
        )
        assert pv_lxc.status_code == 200
        assert (
            client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/lxc/103/actions/execute",
                json={"token": pv_lxc.json()["token"]},
                headers=headers,
            ).status_code
            == 200
        )

        # Rollback & Delete warnings and upstream paths.
        pv_rb = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "rollback_snapshot", "snapname": "snap-ram"},
            headers=headers,
        )
        assert pv_rb.status_code == 200
        assert pv_rb.json()["risk"] == "sensitive"
        assert pv_rb.json()["warnings"]
        assert (
            client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
                json={"token": pv_rb.json()["token"]},
                headers=headers,
            ).status_code
            == 200
        )

        pv_del = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "delete_snapshot", "snapname": "snap-ram"},
            headers=headers,
        )
        assert pv_del.status_code == 200
        assert pv_del.json()["risk"] == "sensitive"
        assert pv_del.json()["warnings"]

        # Intent binding check: tampering pending payload snapname triggers 409 conflict.
        pending = plugin._service._pending_actions[pv_del.json()["token"]]
        plugin._service._pending_actions[pv_del.json()["token"]] = type(pending)(
            action_id=pending.action_id,
            payload={**pending.payload, "snapname": "other-snap"},
            expires_at=pending.expires_at,
        )
        tampered = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
            json={"token": pv_del.json()["token"]},
            headers=headers,
        )
        assert tampered.status_code == 409

        # Clean delete execution.
        pv_del2 = client.post(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/preview",
            json={"action": "delete_snapshot", "snapname": "snap-ram"},
            headers=headers,
        ).json()
        assert (
            client.post(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/actions/execute",
                json={"token": pv_del2["token"]},
                headers=headers,
            ).status_code
            == 200
        )

        assert upstream_calls == [
            (
                "POST",
                "/api2/json/nodes/pve-01/qemu/102/snapshot",
                {"snapname": "snap-ram", "description": "With memory", "vmstate": "1"},
            ),
            (
                "POST",
                "/api2/json/nodes/pve-01/lxc/103/snapshot",
                {"snapname": "ct-snap"},
            ),
            ("POST", "/api2/json/nodes/pve-01/qemu/102/snapshot/snap-ram/rollback", {}),
            ("DELETE", "/api2/json/nodes/pve-01/qemu/102/snapshot/snap-ram", {}),
        ]


def test_proxmox_backups_health_and_stale_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    base_transport = _build_pve_mock_transport()
    now_ts = int(time.time())
    mode = {"tasks": "mixed", "reject_typefilter": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api2/json/nodes/pve-01/tasks":
            if mode["reject_typefilter"] and "typefilter" in request.url.params:
                return httpx.Response(400, json={"data": None})
            if mode["tasks"] == "mixed":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "upid": "UPID:pve-01:qmstart:1",
                                "type": "qmstart",
                                "status": "OK",
                                "starttime": now_ts - 600,
                                "endtime": now_ts - 595,
                                "id": "102",
                            },
                            {
                                "upid": "UPID:pve-01:vzdump:ok",
                                "type": "vzdump",
                                "status": "OK",
                                "starttime": now_ts - 7200,
                                "endtime": now_ts - 7080,
                                "id": "102",
                                "storage": "pbs-main",
                                "size": 1024 * 1024,
                            },
                            {
                                "upid": "UPID:pve-01:vzdump:fail",
                                "type": "vzdump",
                                "status": "ERROR: backup failed",
                                "starttime": now_ts - 3600,
                                "endtime": now_ts - 3590,
                                "id": "103",
                            },
                            {
                                "upid": "UPID:pve-01:vzdump:run",
                                "type": "vzdump",
                                "status": "",
                                "starttime": now_ts - 60,
                                "endtime": None,
                                "id": "104",
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "upid": "UPID:pve-01:vzdump:onlyfail",
                            "type": "vzdump",
                            "status": "ERROR",
                            "starttime": now_ts - 1000,
                            "endtime": now_ts - 990,
                            "id": "102",
                        }
                    ]
                },
            )
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        fresh = client.get("/api/v1/plugins/proxmox/nodes/pve-01/backups", headers=headers)
        assert fresh.status_code == 200
        fresh_json = fresh.json()
        assert fresh_json["total_recent"] == 3
        assert fresh_json["failed_recent"] == 1
        assert fresh_json["stale"] is False
        assert fresh_json["last_success_timestamp"] == now_ts - 7080
        assert fresh_json["jobs"][0]["state"] == "running"
        assert fresh_json["jobs"][2]["duration_seconds"] == 120
        assert fresh_json["jobs"][2]["storage"] == "pbs-main"
        assert fresh_json["jobs"][2]["size_bytes"] == 1024 * 1024

        # Tight stale_hours=1 marks the 2h-old backup as stale, even with typefilter fallback.
        mode["reject_typefilter"] = True
        stale_resp = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/backups?stale_hours=1",
            headers=headers,
        )
        assert stale_resp.status_code == 200
        assert stale_resp.json()["stale"] is True
        assert stale_resp.json()["stale_threshold_hours"] == 1

        # No successful backup -> stale=True and last_success_timestamp=None.
        mode["tasks"] = "fail_only"
        no_success = client.get("/api/v1/plugins/proxmox/nodes/pve-01/backups", headers=headers)
        assert no_success.status_code == 200
        assert no_success.json()["stale"] is True
        assert no_success.json()["last_success_timestamp"] is None
        assert no_success.json()["age_hours"] is None


def test_proxmox_node_disks_smart_and_zfs_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    base_transport = _build_pve_mock_transport()
    state: dict[str, Any] = {"zfs_status": 200, "warn": False}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/api2/json/nodes/pve-01/disks/list":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "devpath": "/dev/nvme0n1",
                            "model": "Enterprise NVMe",
                            "serial": "SN-01",
                            "size": 1_000_000_000_000,
                            "type": "nvme",
                            "health": "FAILED" if state["warn"] else "PASSED",
                            "wearout": 5 if state["warn"] else 98,
                            "temperature": 69 if state["warn"] else 35,
                            "used": "ZFS",
                        }
                    ]
                },
            )
        if request.method == "GET" and path == "/api2/json/nodes/pve-01/disks/zfs":
            if state["zfs_status"] != 200:
                return httpx.Response(int(state["zfs_status"]), json={"data": None})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "name": "rpool",
                            "health": "DEGRADED" if state["warn"] else "ONLINE",
                            "size": 1_000_000_000_000,
                            "alloc": 250_000_000_000,
                            "free": 750_000_000_000,
                            "frag": "14%",
                        }
                    ]
                },
            )
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        healthy = client.get("/api/v1/plugins/proxmox/nodes/pve-01/disks", headers=headers)
        assert healthy.status_code == 200
        healthy_json = healthy.json()
        assert healthy_json["has_warnings"] is False
        assert healthy_json["disks"][0]["health"] == "PASSED"
        assert healthy_json["disks"][0]["wearout"] == 98
        assert healthy_json["disks"][0]["temperature_c"] == 35
        assert healthy_json["zfs_pools"][0]["frag_percent"] == 14.0
        assert healthy_json["zfs_pools"][0]["degraded"] is False

        state["warn"] = True
        warned = client.get("/api/v1/plugins/proxmox/nodes/pve-01/disks", headers=headers).json()
        assert warned["has_warnings"] is True
        assert warned["zfs_pools"][0]["degraded"] is True

        state["warn"] = False
        for zfs_code in (403, 404, 501):
            state["zfs_status"] = zfs_code
            fallback = client.get("/api/v1/plugins/proxmox/nodes/pve-01/disks", headers=headers)
            assert fallback.status_code == 200
            assert fallback.json()["zfs_pools"] == []
            assert len(fallback.json()["disks"]) == 1


def test_proxmox_qemu_guest_agent_running_and_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    base_transport = _build_pve_mock_transport()
    mode: dict[str, Any] = {"down_status": None}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/agent/" in path and mode["down_status"] is not None:
            return httpx.Response(int(mode["down_status"]), json={"data": None})
        if path == "/api2/json/nodes/pve-01/qemu/102/agent/network-get-interfaces":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "result": [
                            {
                                "name": "lo",
                                "hardware-address": "00:00:00:00:00:00",
                                "ip-addresses": [
                                    {"ip-address": "127.0.0.1", "ip-address-type": "ipv4"},
                                    {"ip-address": "::1", "ip-address-type": "ipv6"},
                                ],
                            },
                            {
                                "name": "vethabc123",
                                "hardware-address": "02:42:ac:11:00:02",
                                "ip-addresses": [
                                    {"ip-address": "192.0.2.99", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "docker0",
                                "hardware-address": "02:42:ac:11:00:01",
                                "ip-addresses": [
                                    {"ip-address": "192.0.2.1", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "br-9988aabb",
                                "hardware-address": "02:42:ac:12:00:01",
                                "ip-addresses": [
                                    {"ip-address": "203.0.113.1", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "cni0",
                                "hardware-address": "02:42:ac:13:00:01",
                                "ip-addresses": [
                                    {"ip-address": "198.51.100.254", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "flannel.1",
                                "hardware-address": "02:42:ac:14:00:01",
                                "ip-addresses": [
                                    {"ip-address": "198.51.100.253", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "cilium_host",
                                "hardware-address": "02:42:ac:15:00:01",
                                "ip-addresses": [
                                    {"ip-address": "198.51.100.252", "ip-address-type": "ipv4"},
                                ],
                            },
                            {
                                "name": "eth0",
                                "hardware-address": "bc:24:11:00:00:10",
                                "ip-addresses": [
                                    {"ip-address": "198.51.100.10", "ip-address-type": "ipv4"},
                                    {
                                        "ip-address": "fe80::bc24:11ff:fe00:10",
                                        "ip-address-type": "ipv6",
                                    },
                                    {"ip-address": "2001:db8::10", "ip-address-type": "ipv6"},
                                ],
                            },
                        ]
                    }
                },
            )
        if path == "/api2/json/nodes/pve-01/qemu/102/agent/get-fsinfo":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "result": [
                            {
                                "name": "vda1",
                                "mountpoint": "/",
                                "type": "ext4",
                                "used-bytes": 40_000_000_000,
                                "total-bytes": 100_000_000_000,
                            }
                        ]
                    }
                },
            )
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        ok = client.get("/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/agent-info", headers=headers)
        assert ok.status_code == 200
        ok_json = ok.json()
        assert ok_json["agent_running"] is True
        assert ok_json["available"] is True
        assert ok_json["reason"] is None
        assert ok_json["ip_addresses"] == ["198.51.100.10", "2001:db8::10"]
        assert [iface["name"] for iface in ok_json["interfaces"]] == ["eth0"]
        assert "127.0.0.1" not in ok_json["ip_addresses"]
        assert "::1" not in ok_json["ip_addresses"]
        assert "fe80::bc24:11ff:fe00:10" not in ok_json["ip_addresses"]
        assert ok_json["filesystems"][0]["used_fraction"] == 0.4
        assert ok_json["filesystems"][0]["fs_type"] == "ext4"

        for code in (400, 500, 501):
            mode["down_status"] = code
            down = client.get(
                "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/agent-info",
                headers=headers,
            )
            assert down.status_code == 200
            assert down.json() == {
                "node": "pve-01",
                "vmid": 102,
                "agent_running": False,
                "available": False,
                "reason": "agent_unavailable",
                "ip_addresses": [],
                "interfaces": [],
                "filesystems": [],
            }

        mode["down_status"] = 403
        denied = client.get(
            "/api/v1/plugins/proxmox/nodes/pve-01/qemu/102/agent-info",
            headers=headers,
        )
        assert denied.status_code == 200
        assert denied.json() == {
            "node": "pve-01",
            "vmid": 102,
            "agent_running": False,
            "available": False,
            "reason": "permission_denied",
            "ip_addresses": [],
            "interfaces": [],
            "filesystems": [],
        }


def test_proxmox_client_401_vs_403_and_inventory_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Unconfigured inventory capabilities gracefully return [].
    unconf_settings, unconf_headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    with TestClient(create_app(unconf_settings), client=("127.0.0.1", 50000)) as unconf_client:
        unconf_app: Any = unconf_client.app
        inv_unconf: Any = unconf_app.state.plugin_manager._services.get("proxmox.inventory")
        loop0 = asyncio.new_event_loop()
        try:
            assert loop0.run_until_complete(inv_unconf.list_all_storage()) == []
            assert loop0.run_until_complete(inv_unconf.list_all_disks()) == []
            assert loop0.run_until_complete(inv_unconf.list_all_backups()) == []
        finally:
            loop0.close()
        assert (
            unconf_client.get(
                "/api/v1/plugins/proxmox/overview", headers=unconf_headers
            ).status_code
            == 200
        )

    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    base_transport = _build_pve_mock_transport()
    auth_mode: dict[str, int | None] = {"syslog_status": None}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api2/json/nodes":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "node": "pve-01",
                            "status": "online",
                            "cpu": 0.1,
                            "maxcpu": 8,
                            "mem": 1000,
                            "maxmem": 2000,
                            "uptime": 100,
                        },
                        {
                            "node": "pve-02",
                            "status": "online",
                            "cpu": 0.2,
                            "maxcpu": 8,
                            "mem": 1000,
                            "maxmem": 2000,
                            "uptime": 200,
                        },
                        {
                            "node": "pve-03",
                            "status": "offline",
                            "cpu": 0.0,
                            "maxcpu": 8,
                            "mem": 0,
                            "maxmem": 2000,
                            "uptime": 0,
                        },
                    ]
                },
            )
        if path == "/api2/json/nodes/pve-01/storage":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "storage": "pbs-main",
                            "type": "pbs",
                            "active": 1,
                            "used": 100,
                            "total": 1000,
                            "avail": 900,
                            "content": "backup,images",
                        }
                    ]
                },
            )
        if path == "/api2/json/nodes/pve-01/disks/list":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "devpath": "/dev/nvme0n1",
                            "model": "NVMe",
                            "size": 1000,
                            "type": "nvme",
                            "health": "PASSED",
                            "wearout": 90,
                        }
                    ]
                },
            )
        if path.startswith("/api2/json/nodes/pve-02/"):
            return httpx.Response(503, json={"data": None})
        if path == "/api2/json/nodes/pve-01/syslog" and auth_mode["syslog_status"] is not None:
            return httpx.Response(int(auth_mode["syslog_status"]), json={"data": None})
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        auth_mode["syslog_status"] = 403
        res_403 = client.get("/api/v1/plugins/proxmox/nodes/pve-01/syslog", headers=headers)
        assert res_403.status_code == 403
        assert "permission denied" in res_403.json()["detail"].lower()

        auth_mode["syslog_status"] = 401
        res_401 = client.get("/api/v1/plugins/proxmox/nodes/pve-01/syslog", headers=headers)
        assert res_401.status_code == 502
        assert "rejected credentials" in res_401.json()["detail"].lower()

        inv: Any = app.state.plugin_manager._services.get("proxmox.inventory")
        loop = asyncio.new_event_loop()
        try:
            all_storage = loop.run_until_complete(inv.list_all_storage())
            all_disks = loop.run_until_complete(inv.list_all_disks())
            all_backups = loop.run_until_complete(inv.list_all_backups(stale_hours=24))
            node_disks = loop.run_until_complete(inv.get_node_disks("pve-01"))
            node_backups = loop.run_until_complete(inv.get_node_backups("pve-01", stale_hours=24))
        finally:
            loop.close()

        assert [s.node for s in all_storage] == ["pve-01"]
        assert all_storage[0].storages[0].content == ["backup", "images"]
        assert [d.node for d in all_disks] == ["pve-01"]
        assert [b.node for b in all_backups] == ["pve-01"]
        assert node_disks.node == "pve-01"
        assert node_backups.stale_threshold_hours == 24


def test_proxmox_syslog_tail_fallback_and_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])
    base_transport = _build_pve_mock_transport()
    mode: dict[str, str] = {"syslog": "tail_total"}
    seen_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api2/json/nodes/pve-01/syslog":
            params = dict(request.url.params)
            seen_params.append(params)
            if mode["syslog"] == "tail_total":
                if "start" not in params:
                    return httpx.Response(
                        200,
                        json={
                            "data": [{"n": 1, "t": "old-in-window"}],
                            "total": 120,
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"n": 119, "t": "recent-1"},
                            {"n": 120, "t": "recent-2"},
                        ],
                        "total": 120,
                    },
                )
            if mode["syslog"] == "fallback_7d":
                if len(seen_params) == 1:
                    return httpx.Response(200, json={"data": [], "total": 0})
                return httpx.Response(
                    200,
                    json={"data": [{"n": 5, "t": "day3-old"}, {"n": 6, "t": "day3-new"}]},
                )
            if mode["syslog"] == "fallback_plain":
                if "since" in params:
                    return httpx.Response(400, json={"data": None})
                if "start" not in params:
                    return httpx.Response(
                        200,
                        json={"data": [{"n": 1, "t": "boot-1"}], "total": 80},
                    )
                return httpx.Response(
                    200,
                    json={"data": [{"n": 79, "t": "tail-1"}, {"n": 80, "t": "tail-2"}]},
                )
        return cast(httpx.Response, base_transport.handler(request))

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = httpx.MockTransport(handler)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        res1 = client.get("/api/v1/plugins/proxmox/nodes/pve-01/syslog?limit=2", headers=headers)
        assert res1.status_code == 200
        assert [line["t"] for line in res1.json()["lines"]] == ["recent-2", "recent-1"]
        assert seen_params[-1]["start"] == "118"
        assert "since" in seen_params[-1]

        seen_params.clear()
        mode["syslog"] = "fallback_7d"
        res2 = client.get("/api/v1/plugins/proxmox/nodes/pve-01/syslog?limit=10", headers=headers)
        assert res2.status_code == 200
        assert [line["t"] for line in res2.json()["lines"]] == ["day3-new", "day3-old"]
        assert len(seen_params) == 2

        seen_params.clear()
        mode["syslog"] = "fallback_plain"
        res3 = client.get("/api/v1/plugins/proxmox/nodes/pve-01/syslog?limit=2", headers=headers)
        assert res3.status_code == 200
        assert [line["t"] for line in res3.json()["lines"]] == ["tail-2", "tail-1"]
        assert seen_params[-1]["start"] == "78"


def _build_enrichment_transport(now_ts: int) -> httpx.MockTransport:
    base_transport = _build_pve_mock_transport()
    static_routes: dict[str, Any] = {
        "/api2/json/nodes/pve-01/storage": [
            {
                "storage": "pbs-main",
                "type": "pbs",
                "active": 1,
                "used": 100,
                "total": 1000,
                "avail": 900,
                "content": "backup",
            },
            {
                "storage": "restricted-bak",
                "type": "dir",
                "active": 1,
                "used": 50,
                "total": 500,
                "avail": 450,
                "content": "backup,iso",
            },
        ],
        "/api2/json/nodes/pve-01/storage/pbs-main/content": [
            {
                "volid": "pbs-main:backup/vm/102/2026-11-29T00:00:00Z",
                "vmid": 102,
                "ctime": now_ts - 7100,
                "size": 3_000_000,
            },
            {
                "volid": "pbs-main:backup/vm/102/2026-11-29T01:00:00Z",
                "vmid": 102,
                "ctime": now_ts - 3550,
                "size": 4_000_000,
            },
            {
                "volid": "pbs-main:backup/ct/103/2026-11-29T01:02:00Z",
                "vmid": 103,
                "ctime": now_ts - 3500,
                "size": 1_500_000,
            },
        ],
        "/api2/json/nodes/pve-01/tasks": [
            {
                "upid": "UPID:pve-01:vzdump:single",
                "type": "vzdump",
                "status": "OK",
                "starttime": now_ts - 7200,
                "endtime": now_ts - 7080,
                "id": "102",
            },
            {
                "upid": "UPID:pve-01:vzdump:multi",
                "type": "vzdump",
                "status": "OK",
                "starttime": now_ts - 3600,
                "endtime": now_ts - 3480,
                "id": "",
            },
        ],
        "/api2/json/nodes/pve-01/qemu/102/agent/network-get-interfaces": {
            "result": [
                {
                    "name": "eth0",
                    "ip-addresses": [
                        {"ip-address": "2001:db8::10"},
                        {"ip-address": "fe80::1"},
                        {"ip-address": "198.51.100.42"},
                    ],
                }
            ]
        },
        "/api2/json/nodes/pve-01/lxc/103/interfaces": [
            {"name": "lo", "inet": "127.0.0.1/8", "inet6": "::1/128"},
            {"name": "eth0", "inet": "203.0.113.30/24", "inet6": "fe80::20/64"},
        ],
        "/api2/json/nodes/pve-01/disks/list": [
            {
                "devpath": "/dev/nvme0n1",
                "model": "NVMe 0",
                "size": 1000,
                "type": "nvme",
                "health": "PASSED",
                "wearout": 35,
            },
            {
                "devpath": "/dev/sda",
                "model": "SATA A",
                "size": 2000,
                "type": "sata",
                "health": "PASSED",
                "wearout": 90,
            },
            {
                "devpath": "/dev/sdb",
                "model": "SATA B",
                "size": 2000,
                "type": "sata",
                "health": "PASSED",
                "wearout": 92,
            },
        ],
        "/api2/json/nodes/pve-01/disks/zfs": [],
    }
    smart_by_disk: dict[str, dict[str, Any]] = {
        "/dev/nvme0n1": {"text": "Temperature:                        38 Celsius"},
        "/dev/sda": {
            "attributes": [
                {"id": 5, "name": "Reallocated_Sector_Ct", "raw": "0"},
                {
                    "id": 194,
                    "name": "Temperature_Celsius",
                    "raw": "41 (Min/Max 20/50)",
                    "value": 59,
                },
            ]
        },
        "/dev/sdb": {
            "text": (
                "194 Temperature_Celsius     0x0022   061   055   000    "
                "Old_age   Always       -       39 (Min/Max 21/48)"
            )
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api2/json/nodes/pve-01/storage/restricted-bak/content":
            return httpx.Response(403, json={"data": None})
        if path == "/api2/json/nodes/pve-01/disks/smart":
            disk_param = request.url.params.get("disk") or ""
            if disk_param in smart_by_disk:
                return httpx.Response(200, json={"data": smart_by_disk[disk_param]})
        if path in static_routes:
            return httpx.Response(200, json={"data": static_routes[path]})
        return cast(httpx.Response, base_transport.handler(request))

    return httpx.MockTransport(handler)


def test_proxmox_backups_volume_enrichment_guest_ips_and_disk_smart_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_proxmox_env(monkeypatch, read_only=True)
    settings, headers = _make_proxy_settings(enabled_plugins=["proxmox"])

    app = create_app(settings)
    plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    assert plugin is not None
    plugin.http_transport = _build_enrichment_transport(int(time.time()))

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        backups = client.get("/api/v1/plugins/proxmox/nodes/pve-01/backups", headers=headers).json()
        multi_job, single_job = backups["jobs"]
        assert multi_job["vmid"] is None
        assert multi_job["guest_name"] is None
        assert multi_job["storage"] == "pbs-main"
        assert multi_job["size_bytes"] == 5_500_000
        assert single_job["vmid"] == "102"
        assert single_job["guest_name"] == "cluster-01"
        assert single_job["storage"] == "pbs-main"
        assert single_job["size_bytes"] == 3_000_000
        assert single_job["volid"] == "pbs-main:backup/vm/102/2026-11-29T00:00:00Z"

        guests = client.get("/api/v1/plugins/proxmox/nodes/pve-01/guests", headers=headers).json()
        qemu_guest, lxc_guest = guests["guests"]
        assert qemu_guest["primary_ip"] == "198.51.100.42"
        assert qemu_guest["ip_addresses"] == ["2001:db8::10", "198.51.100.42"]
        assert lxc_guest["primary_ip"] == "203.0.113.30"
        assert lxc_guest["ip_addresses"] == ["203.0.113.30"]

        disks = client.get("/api/v1/plugins/proxmox/nodes/pve-01/disks", headers=headers).json()
        assert disks["has_warnings"] is True
        temps = {d["devpath"]: d["temperature_c"] for d in disks["disks"]}
        assert temps == {"/dev/nvme0n1": 38, "/dev/sda": 41, "/dev/sdb": 39}
