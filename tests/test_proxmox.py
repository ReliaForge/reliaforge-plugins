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
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import PluginState
from reliaforge.plugins.manager import PluginManager
from starlette.websockets import WebSocketDisconnect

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
