"""Comprehensive tests for the docker_compose plugin."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr, ValidationError
from reliaforge.app import create_app
from reliaforge.auth import current_principal
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import HealthStatus, PluginState
from reliaforge.plugins.manager import PluginManager
from starlette.websockets import WebSocketDisconnect

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins.plugins.docker_compose.demux import demux_docker_logs
from reliaforge_plugins.plugins.docker_compose.diff import (
    ComposeDiffError,
    validate_compose_project_name,
)
from reliaforge_plugins.plugins.docker_compose.models import (
    DockerActionPreviewRequest,
    DockerSummaryResponse,
)
from reliaforge_plugins.plugins.docker_compose.service import (
    DockerActionsCapability,
    DockerComposeService,
    DockerInventoryCapability,
    DockerLogsCapability,
    DockerServiceError,
)
from reliaforge_plugins.plugins.docker_compose.settings import DockerComposeSettings

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"
API_CONTAINER_ID = "aabbccddeeff00112233445566778899aabbccddeeff00112233445566778899"
DB_CONTAINER_ID = "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff"
WORKER_CONTAINER_ID = "ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100"


def _make_proxy_settings(*, enabled_plugins: list[str]) -> tuple[AppSettings, dict[str, str]]:
    shared_secret = "example-proxy-secret-value-at-least-32-chars"
    settings = AppSettings(
        environment="production",
        host="127.0.0.1",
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


def _mux_frame(stream: int, text: str) -> bytes:
    payload = text.encode("utf-8")
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


def _sample_containers() -> list[dict[str, Any]]:
    return [
        {
            "Id": API_CONTAINER_ID,
            "Names": ["/core-api-1"],
            "Image": "ghcr.io/example/api:1.2.0",
            "State": "running",
            "Status": "Up 3 hours (healthy)",
            "Created": 1764300000,
            "Labels": {
                "com.docker.compose.project": "core",
                "com.docker.compose.service": "api",
                "com.docker.compose.config-files": "/srv/stacks/core/compose.yaml",
                "com.docker.compose.project.working_dir": "/srv/stacks/core",
            },
            "Ports": [{"PrivatePort": 8080, "PublicPort": 8080, "Type": "tcp"}],
        },
        {
            "Id": DB_CONTAINER_ID,
            "Names": ["/core-db-1"],
            "Image": "postgres:16-alpine",
            "State": "running",
            "Status": "Up 3 hours (unhealthy)",
            "Created": 1764300000,
            "Labels": {
                "com.docker.compose.project": "core",
                "com.docker.compose.service": "db",
            },
            "Ports": [{"PrivatePort": 5432, "Type": "tcp"}],
        },
        {
            "Id": WORKER_CONTAINER_ID,
            "Names": ["/nightly-worker"],
            "Image": "ghcr.io/example/worker:1.0.0",
            "State": "exited",
            "Status": "Exited (137) 5 minutes ago",
            "Created": 1764290000,
            "Labels": {},
            "Ports": [],
        },
    ]


def _sample_inspects() -> dict[str, dict[str, Any]]:
    return {
        API_CONTAINER_ID: {
            "Id": API_CONTAINER_ID,
            "Name": "/core-api-1",
            "Created": "2026-11-28T00:00:00Z",
            "RestartCount": 2,
            "State": {
                "Status": "running",
                "StartedAt": "2026-11-28T01:00:00Z",
                "ExitCode": 0,
                "Health": {"Status": "healthy"},
            },
            "Config": {
                "Image": "ghcr.io/example/api:1.2.0",
                "Cmd": ["uvicorn", "app:main"],
                "Tty": False,
                "Env": [
                    "APP_ENV=prod",
                    "API_TOKEN=example-secret-should-never-appear",
                    "DB_PASSWORD=placeholder-password-value",
                ],
                "Labels": {
                    "com.docker.compose.project": "core",
                    "com.docker.compose.service": "api",
                    "custom.token": "example-label-secret",
                },
            },
            "HostConfig": {
                "PortBindings": {"8080/tcp": [{"HostPort": "8080"}]},
                "Binds": ["/srv/data:/var/lib/app:rw"],
                "RestartPolicy": {"Name": "unless-stopped"},
            },
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/srv/data",
                    "Destination": "/var/lib/app",
                    "Mode": "rw",
                    "RW": True,
                }
            ],
            "NetworkSettings": {
                "Ports": {"8080/tcp": [{"HostPort": "8080"}]},
                "Networks": {
                    "core_default": {
                        "IPAddress": "198.51.100.12",
                        "MacAddress": "02:42:ac:11:00:02",
                        "Aliases": ["api"],
                    }
                },
            },
        },
        DB_CONTAINER_ID: {
            "Id": DB_CONTAINER_ID,
            "Name": "/core-db-1",
            "Created": "2026-11-28T00:00:00Z",
            "RestartCount": 0,
            "State": {
                "Status": "running",
                "StartedAt": "2026-11-28T01:00:00Z",
                "ExitCode": 0,
                "Health": {"Status": "unhealthy"},
            },
            "Config": {
                "Image": "postgres:16-alpine",
                "Cmd": ["postgres"],
                "Tty": True,
                "Env": ["POSTGRES_USER=app", "POSTGRES_PASSWORD=example-db-pass"],
                "Labels": {
                    "com.docker.compose.project": "core",
                    "com.docker.compose.service": "db",
                },
            },
            "HostConfig": {"PortBindings": {}, "Binds": []},
            "Mounts": [],
            "NetworkSettings": {"Ports": {}, "Networks": {}},
        },
        WORKER_CONTAINER_ID: {
            "Id": WORKER_CONTAINER_ID,
            "Name": "/nightly-worker",
            "Created": "2026-11-28T00:00:00Z",
            "RestartCount": 1,
            "State": {"Status": "exited", "StartedAt": "", "ExitCode": 137},
            "Config": {
                "Image": "ghcr.io/example/worker:1.0.0",
                "Cmd": ["python", "worker.py"],
                "Tty": False,
                "Env": ["WORKER_QUEUE=default"],
                "Labels": {},
            },
            "HostConfig": {"PortBindings": {}, "Binds": []},
            "Mounts": [],
            "NetworkSettings": {"Ports": {}, "Networks": {}},
        },
    }


def _sample_stats() -> dict[str, Any]:
    return {
        "cpu_stats": {
            "cpu_usage": {
                "total_usage": 2_000_000_000,
                "percpu_usage": [1_000_000_000, 1_000_000_000],
            },
            "system_cpu_usage": 20_000_000_000,
            "online_cpus": 2,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": 1_500_000_000},
            "system_cpu_usage": 10_000_000_000,
        },
        "memory_stats": {
            "usage": 268_435_456,
            "limit": 1_073_741_824,
            "stats": {"inactive_file": 67_108_864},
        },
        "networks": {
            "eth0": {"rx_bytes": 12000, "tx_bytes": 34000},
            "eth1": {"rx_bytes": 500, "tx_bytes": 600},
        },
        "pids_stats": {"current": 14},
    }


def _build_logs_response(
    doc: dict[str, Any] | None,
    *,
    include_timestamps: bool = True,
) -> httpx.Response:
    if doc is None:
        return httpx.Response(404)
    ts_prefix = "2026-11-28T10:00:00Z " if include_timestamps else ""
    ts_prefix_2 = "2026-11-28T10:00:01Z " if include_timestamps else ""
    ts_prefix_3 = "2026-11-28T10:00:02Z " if include_timestamps else ""
    if doc["Config"].get("Tty"):
        body = f"{ts_prefix}postgres ready\r\n{ts_prefix_2}accepting connections\n".encode()
    else:
        body = _mux_frame(1, f"{ts_prefix}api boot\n{ts_prefix_2}listening\n") + _mux_frame(
            2, f"{ts_prefix_3}warning cache cold\n"
        )
    return httpx.Response(200, content=body)


def _handle_post_action(
    path: str,
    *,
    action_status: int,
    fail_action_ref: str | None,
    recorded_actions: list[tuple[str, str]] | None,
    find_doc: Any,
) -> httpx.Response | None:
    for action in ("start", "stop", "restart"):
        if not path.endswith(f"/{action}"):
            continue
        ref = path.split("/containers/", 1)[1].removesuffix(f"/{action}")
        if recorded_actions is not None:
            recorded_actions.append((action, ref))
        doc = find_doc(ref)
        candidates = {ref, ref[:12]}
        if doc is not None:
            candidates.add(str(doc.get("Id") or ""))
            candidates.add(str(doc.get("Name") or "").lstrip("/"))
        if fail_action_ref and fail_action_ref in candidates:
            return httpx.Response(500, json={"message": "restart failed"})
        return httpx.Response(action_status)
    return None


def _handle_image_pull(
    request: httpx.Request,
    *,
    recorded_pulls: list[str] | None,
    fail_pull_image: str | None,
) -> httpx.Response:
    image = request.url.params.get("fromImage", "")
    if recorded_pulls is not None:
        recorded_pulls.append(image)
    if fail_pull_image and image == fail_pull_image:
        return httpx.Response(500, json={"message": "pull failed"})
    return httpx.Response(200, json={"status": "Downloaded newer image"})


def _handle_container_get(
    request: httpx.Request,
    *,
    find_doc: Any,
    recorded_log_params: list[dict[str, str]] | None,
) -> httpx.Response | None:
    path = request.url.path
    if "/containers/" not in path:
        return None
    if path.endswith("/json"):
        doc = find_doc(path.split("/containers/", 1)[1].removesuffix("/json"))
        return (
            httpx.Response(200, json=doc)
            if doc
            else httpx.Response(404, json={"message": "missing"})
        )
    if path.endswith("/stats"):
        doc = find_doc(path.split("/containers/", 1)[1].removesuffix("/stats"))
        return httpx.Response(200, json=_sample_stats()) if doc else httpx.Response(404)
    if path.endswith("/logs"):
        params = dict(request.url.params)
        if recorded_log_params is not None:
            recorded_log_params.append(params)
        include_ts = params.get("timestamps", "false") == "true"
        return _build_logs_response(
            find_doc(path.split("/containers/", 1)[1].removesuffix("/logs")),
            include_timestamps=include_ts,
        )
    return None


def _build_docker_transport(
    *,
    containers: list[dict[str, Any]] | None = None,
    inspects: dict[str, dict[str, Any]] | None = None,
    action_status: int = 204,
    fail_inventory: bool = False,
    fail_action_ref: str | None = None,
    recorded_actions: list[tuple[str, str]] | None = None,
    recorded_log_params: list[dict[str, str]] | None = None,
    recorded_pulls: list[str] | None = None,
    fail_pull_image: str | None = None,
) -> httpx.MockTransport:
    c_list = _sample_containers() if containers is None else containers
    insp = _sample_inspects() if inspects is None else inspects
    by_name = {str(doc.get("Name") or "").lstrip("/"): doc for doc in insp.values()}
    by_short = {cid[:12]: doc for cid, doc in insp.items()}

    def _find_doc(ref: str) -> dict[str, Any] | None:
        return insp.get(ref) or by_name.get(ref) or by_short.get(ref)

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/containers/json"):
            if fail_inventory:
                return httpx.Response(500, json={"message": "daemon error"})
            return httpx.Response(200, json=c_list)
        if request.method == "POST" and path.endswith("/images/create"):
            return _handle_image_pull(
                request,
                recorded_pulls=recorded_pulls,
                fail_pull_image=fail_pull_image,
            )
        if request.method == "POST":
            action_resp = _handle_post_action(
                path,
                action_status=action_status,
                fail_action_ref=fail_action_ref,
                recorded_actions=recorded_actions,
                find_doc=_find_doc,
            )
            if action_resp is not None:
                return action_resp
        get_resp = _handle_container_get(
            request,
            find_doc=_find_doc,
            recorded_log_params=recorded_log_params,
        )
        return (
            get_resp
            if get_resp is not None
            else httpx.Response(404, json={"message": f"unhandled {path}"})
        )

    return httpx.MockTransport(handler)


class _RolePrincipal(BaseModel):
    identity: str
    source: str
    role: str


def test_docker_compose_settings_validation() -> None:
    unix_cfg = DockerComposeSettings(api_url="unix:///var/run/docker.sock")
    assert unix_cfg.is_configured is True
    assert unix_cfg.is_unix_socket is True
    assert unix_cfg.unix_socket_path == "/var/run/docker.sock"

    http_cfg = DockerComposeSettings(
        api_url="https://docker.example.com:2376/",
        api_token=SecretStr("   "),
        ca_bundle_path="   ",
        compose_projects_dir="   ",
    )
    assert http_cfg.api_url == "https://docker.example.com:2376"
    assert http_cfg.api_token is None
    assert http_cfg.ca_bundle_path is None
    assert http_cfg.compose_projects_dir is None
    assert http_cfg.is_unix_socket is False
    assert http_cfg.unix_socket_path is None

    for bad_kwargs in (
        {"api_url": "ftp://docker.example.com"},
        {"api_url": "unix://"},
        {"api_url": "unix://remote-host/var/run/docker.sock"},
        {"api_url": "https://"},
        {"api_version": "1.45"},
        {"allowed_projects": ["*"]},
        {"allowed_projects": ["  "]},
        {"allowed_containers": ["web-*"]},
        {"allowed_exec_containers": [""]},
    ):
        with pytest.raises(ValidationError):
            DockerComposeSettings(**bad_kwargs)


def test_docker_demuxer_multiplexed_split_chunks_and_tty() -> None:
    raw_mux = (
        _mux_frame(1, "2026-11-28T12:00:00.123Z first ")
        + _mux_frame(1, "line\nsecond line\n")
        + _mux_frame(2, "2026-11-28T12:00:01Z err message\n")
    )
    # Split byte-by-byte across frame headers and payload boundaries.
    from reliaforge_plugins.plugins.docker_compose.demux import DockerLogDemuxer

    demuxer = DockerLogDemuxer(tty=None, timestamps=True)
    streamed = []
    for idx in range(0, len(raw_mux), 3):
        streamed.extend(demuxer.feed(raw_mux[idx : idx + 3]))
    streamed.extend(demuxer.finish())

    assert [(ln.stream, ln.timestamp, ln.message) for ln in streamed] == [
        ("stdout", "2026-11-28T12:00:00.123Z", "first line"),
        ("stdout", None, "second line"),
        ("stderr", "2026-11-28T12:00:01Z", "err message"),
    ]

    tty_lines = demux_docker_logs(b"plain tty\r\nsecond tty", tty=None, timestamps=False)
    assert [(ln.stream, ln.timestamp, ln.message) for ln in tty_lines] == [
        ("tty", None, "plain tty"),
        ("tty", None, "second tty"),
    ]


def test_docker_unconfigured_and_unix_socket_inventory_stats_diff_and_logs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Unconfigured startup reports HEALTHY with configured=False (never false DEGRADED alert)
    unconf_settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "docker_compose"])
    with TestClient(create_app(unconf_settings), client=("127.0.0.1", 50000)) as client:
        plugin_meta = client.get("/api/v1/plugins/docker_compose", headers=headers).json()
        assert plugin_meta["health"]["status"] == "healthy"
        assert plugin_meta["health"]["details"] == {"configured": False}

        summary = client.get("/api/v1/plugins/docker_compose/summary", headers=headers)
        assert summary.status_code == 200
        assert summary.json()["configured"] is False
        stacks_res = client.get("/api/v1/plugins/docker_compose/stacks", headers=headers)
        assert stacks_res.json()["stacks"] == []
        containers_res = client.get(
            "/api/v1/plugins/docker_compose/containers",
            headers=headers,
        )
        assert containers_res.json()["containers"] == []

    # 2. Unix socket + Compose directory diff + inventory + detail + logs + SSE
    projects_dir = tmp_path / "compose"
    core_dir = projects_dir / "core"
    core_dir.mkdir(parents=True)
    (core_dir / "compose.yaml").write_text(
        """
services:
  api:
    image: ghcr.io/example/api:1.3.0
    ports:
      - "8080:8080"
    environment:
      APP_ENV: prod
      API_TOKEN: placeholder-new-token
      DB_PASSWORD: placeholder-password-value
    volumes:
      - /srv/data:/var/lib/app
    restart: unless-stopped
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: app
      POSTGRES_PASSWORD: placeholder-db-password
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "unix:///var/run/docker.sock")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_COMPOSE_PROJECTS_DIR", str(projects_dir))
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ENABLE_EXEC", "true")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_EXEC_CONTAINERS", '["core-api-1"]')

    recorded_log_params: list[dict[str, str]] = []
    app = create_app(unconf_settings)
    docker_plugin: Any = app.state.plugin_manager._records["docker_compose"].instance
    assert docker_plugin is not None
    docker_plugin.http_transport = _build_docker_transport(
        recorded_log_params=recorded_log_params,
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        sum_resp = client.get("/api/v1/plugins/docker_compose/summary", headers=headers)
        assert sum_resp.status_code == 200
        sum_body = sum_resp.json()
        assert sum_body["configured"] is True
        assert sum_body["read_only"] is True
        assert sum_body["stacks_total"] == 1
        assert sum_body["stacks_healthy"] == 0
        assert sum_body["containers_total"] == 3
        assert sum_body["containers_running"] == 2
        assert sum_body["containers_unhealthy"] == 1
        assert sum_body["containers_exited"] == 1
        issue_kinds = {item["kind"] for item in sum_body["issues"]}
        assert issue_kinds == {"container_unhealthy", "container_exited", "stack_degraded"}

        stacks = client.get(
            "/api/v1/plugins/docker_compose/stacks",
            headers=headers,
        ).json()["stacks"]
        assert len(stacks) == 1
        assert stacks[0]["name"] == "core"
        assert stacks[0]["status"] == "degraded"
        assert stacks[0]["has_compose_file"] is True
        assert stacks[0]["drift_detected"] is True
        assert stacks[0]["services"] == ["api", "db"]

        filtered = client.get(
            "/api/v1/plugins/docker_compose/containers?project=core",
            headers=headers,
        ).json()["containers"]
        assert len(filtered) == 2
        assert filtered[0]["exec_allowed"] is True
        assert filtered[0]["cpu_percent"] == 10.0
        assert filtered[0]["mem_usage_bytes"] == 201_326_592

        detail = client.get(
            f"/api/v1/plugins/docker_compose/containers/{API_CONTAINER_ID}",
            headers=headers,
        ).json()
        assert detail["cpu_percent"] == 10.0
        assert detail["mem_usage_bytes"] == 201_326_592
        assert detail["mem_limit_bytes"] == 1_073_741_824
        assert detail["net_rx_bytes"] == 12500
        assert detail["net_tx_bytes"] == 34600
        assert detail["pids"] == 14
        # Env keys ONLY — never values!
        assert detail["env_keys"] == ["APP_ENV", "API_TOKEN", "DB_PASSWORD"]
        assert "example-secret-should-never-appear" not in json.dumps(detail)
        assert detail["labels"]["custom.token"] == "[REDACTED]"

        stopped_detail = client.get(
            "/api/v1/plugins/docker_compose/containers/nightly-worker",
            headers=headers,
        ).json()
        assert stopped_detail["cpu_percent"] is None
        assert stopped_detail["exit_code"] == 137

        diff = client.get(
            "/api/v1/plugins/docker_compose/stacks/core/diff",
            headers=headers,
        )
        assert diff.status_code == 200
        diff_body = diff.json()
        assert diff_body["has_changes"] is True
        assert diff_body["services_changed"] == ["api"]
        assert diff_body["redacted_envs"] == ["API_TOKEN", "DB_PASSWORD", "POSTGRES_PASSWORD"]
        assert "+    image: ghcr.io/example/api:1.3.0" in diff_body["unified_diff"]
        assert "[REDACTED]" in diff_body["unified_diff"]
        assert "placeholder-new-token" not in diff_body["unified_diff"]
        assert "example-secret-should-never-appear" not in diff_body["unified_diff"]

        # Logs: multiplexed and TTY
        mux_logs = client.get(
            "/api/v1/plugins/docker_compose/containers/core-api-1/logs?tail=50",
            headers=headers,
        ).json()
        assert [ln["stream"] for ln in mux_logs["lines"]] == ["stdout", "stdout", "stderr"]
        assert mux_logs["lines"][0]["timestamp"] == "2026-11-28T10:00:00Z"
        assert mux_logs["lines"][2]["message"] == "warning cache cold"

        tty_logs = client.get(
            "/api/v1/plugins/docker_compose/containers/core-db-1/logs?timestamps=false",
            headers=headers,
        ).json()
        assert tty_logs["lines"][0]["stream"] == "tty"

        # SSE log stream honors timestamps query param (default False -> false, explicit true)
        recorded_log_params.clear()
        sse_default = client.get(
            "/api/v1/plugins/docker_compose/containers/core-api-1/logs/stream?tail=25",
            headers=headers,
        )
        assert sse_default.status_code == 200
        assert sse_default.headers["cache-control"] == "no-cache"
        assert sse_default.headers["x-accel-buffering"] == "no"
        assert "event: log" in sse_default.text
        assert "api boot" in sse_default.text
        assert "event: end" in sse_default.text
        assert recorded_log_params[-1]["timestamps"] == "false"
        assert '"timestamp":null' in sse_default.text

        sse_with_ts = client.get(
            "/api/v1/plugins/docker_compose/containers/core-api-1/logs/stream?tail=25&timestamps=true",
            headers=headers,
        )
        assert sse_with_ts.status_code == 200
        assert recorded_log_params[-1]["timestamps"] == "true"
        assert '"timestamp":"2026-11-28T10:00:00Z"' in sse_with_ts.text

        # Traversal & missing diff paths rejected safely
        assert client.get(
            "/api/v1/plugins/docker_compose/stacks/..%2Fetc/diff",
            headers=headers,
        ).status_code in {400, 404}
        assert (
            client.get(
                "/api/v1/plugins/docker_compose/stacks/missing-stack/diff",
                headers=headers,
            ).status_code
            == 404
        )


def test_compose_diff_symlink_escape_and_invalid_yaml(tmp_path: Path) -> None:
    from reliaforge_plugins.plugins.docker_compose.diff import (
        load_desired_services,
        resolve_compose_file,
    )

    root = tmp_path / "stacks"
    root.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_text("services: {}\n", encoding="utf-8")

    proj = root / "demo"
    proj.mkdir()
    symlink_file = proj / "compose.yaml"
    try:
        os.symlink(outside, symlink_file)
    except (OSError, NotImplementedError):
        # Simulate symlink resolution outside root on unprivileged Windows hosts.
        symlink_file.write_text("services: {}\n", encoding="utf-8")
        orig_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "compose.yaml":
                return outside
            return orig_resolve(self, strict=strict)

        with patch.object(Path, "resolve", fake_resolve):
            with pytest.raises(ComposeDiffError) as exc_info:
                resolve_compose_file(str(root), "demo")
            assert exc_info.value.status_code == 403
    else:
        with pytest.raises(ComposeDiffError) as exc_info:
            resolve_compose_file(str(root), "demo")
        assert exc_info.value.status_code == 403

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("services: [unterminated\n", encoding="utf-8")
    with pytest.raises(ComposeDiffError):
        load_desired_services(bad_yaml)

    with pytest.raises(ComposeDiffError):
        validate_compose_project_name("../escape")


def test_docker_actions_rbac_allowlist_intents_recreate_and_fail_closed_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "https://docker.example.com:2376")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_READ_ONLY", "false")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_PROJECTS", '["core"]')
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_CONTAINERS", '["core-api-1"]')

    recorded_actions: list[tuple[str, str]] = []
    transport = _build_docker_transport(recorded_actions=recorded_actions)

    def _mock_build(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=transport,
        )

    # 1. Fail-closed audit when ops_audit is not enabled
    no_audit_settings, headers = _make_proxy_settings(enabled_plugins=["docker_compose"])
    with patch.object(shared_http, "build_async_client", side_effect=_mock_build):
        with TestClient(create_app(no_audit_settings), client=("127.0.0.1", 50000)) as client:
            res = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "container", "target": "core-api-1", "action": "restart"},
                headers=headers,
            )
            assert res.status_code == 503
            assert res.json()["detail"] == "audit_unavailable"

    # 2. Full actions + RBAC + allowlist + replay + recreate_stack
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "docker_compose"])
    bob_headers = {**headers, settings.proxy_identity_header: "sre-bob"}

    with patch.object(shared_http, "build_async_client", side_effect=_mock_build):
        app = create_app(settings)
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            # Disallowed standalone container -> 403
            denied = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "container", "target": "nightly-worker", "action": "start"},
                headers=headers,
            )
            assert denied.status_code == 403

            # Disallowed project -> 403
            denied_stack = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "stack", "target": "other-stack", "action": "recreate_stack"},
                headers=headers,
            )
            assert denied_stack.status_code == 403

            # Invalid action/target shape -> 400
            bad_shape = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "stack", "target": "core", "action": "stop"},
                headers=headers,
            )
            assert bad_shape.status_code == 400

            # RBAC: viewer role -> 403
            app.dependency_overrides[current_principal] = lambda: _RolePrincipal(
                identity="viewer-jane",
                source="proxy",
                role="viewer",
            )
            rbac_denied = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "container", "target": "core-api-1", "action": "restart"},
                headers=headers,
            )
            assert rbac_denied.status_code == 403
            app.dependency_overrides.clear()

            # Container in allowed_projects (core-db-1) is authorized via project allowlist
            pv_db = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "container", "target": "core-db-1", "action": "stop"},
                headers=headers,
            )
            assert pv_db.status_code == 200
            assert pv_db.json()["risk"] == "sensitive"
            token_db = pv_db.json()["token"]

            # Actor mismatch rejected (403) and burns token
            mismatch = client.post(
                "/api/v1/plugins/docker_compose/actions/execute",
                json={"token": token_db},
                headers=bob_headers,
            )
            assert mismatch.status_code == 403
            replay = client.post(
                "/api/v1/plugins/docker_compose/actions/execute",
                json={"token": token_db},
                headers=headers,
            )
            assert replay.status_code == 404

            # Container start/stop/restart succeed
            for action in ("start", "stop", "restart"):
                pv = client.post(
                    "/api/v1/plugins/docker_compose/actions/preview",
                    json={"target_type": "container", "target": "core-api-1", "action": action},
                    headers=headers,
                )
                assert pv.status_code == 200
                ex = client.post(
                    "/api/v1/plugins/docker_compose/actions/execute",
                    json={"token": pv.json()["token"]},
                    headers=headers,
                )
                assert ex.status_code == 200
                assert ex.json()["status"] == "succeeded"
                assert ex.json()["audit_id"].startswith("aud-")

            # Stack recreate restarts both containers in core sequentially
            pv_stack = client.post(
                "/api/v1/plugins/docker_compose/actions/preview",
                json={"target_type": "stack", "target": "core", "action": "recreate_stack"},
                headers=headers,
            )
            assert pv_stack.status_code == 200
            ex_stack = client.post(
                "/api/v1/plugins/docker_compose/actions/execute",
                json={"token": pv_stack.json()["token"]},
                headers=headers,
            )
            assert ex_stack.status_code == 200
            assert ex_stack.json()["status"] == "succeeded"
            assert ex_stack.json()["details"]["count"] == 2
            assert ex_stack.json()["details"]["restarted_containers"] == ["core-api-1", "core-db-1"]

            # Health poll failure moves to degraded without leaking token/URL
            docker_plugin: Any = app.state.plugin_manager._records["docker_compose"].instance
            docker_plugin.service._client._client._transport = _build_docker_transport(
                fail_inventory=True
            )
            loop = asyncio.new_event_loop()
            try:
                assert loop.run_until_complete(docker_plugin.service.poll_health_once()) is False
            finally:
                loop.close()
            health = client.get("/api/v1/plugins/docker_compose", headers=headers).json()["health"]
            assert health["status"] == "degraded"
            serialized_health = json.dumps(health)
            assert "docker.example.com" not in serialized_health
            assert "example-token-placeholder" not in serialized_health


class _FakeExecSession:
    def __init__(self, *, exit_code_val: int = 0, stall: bool = False) -> None:
        self._exit_code_val = exit_code_val
        self._stall = stall
        self._out_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.written: list[bytes] = []
        self.resized: list[tuple[int, int]] = []
        self.closed = False
        if not stall:
            self._out_queue.put_nowait(b"welcome-shell\n")

    async def read(self) -> bytes:
        if self._stall:
            await asyncio.sleep(5.0)
            return b""
        return await self._out_queue.get()

    async def write(self, data: bytes) -> None:
        self.written.append(data)
        if data.strip() == b"exit":
            await self._out_queue.put(b"")
        else:
            await self._out_queue.put(b"echo:" + data)

    async def resize(self, cols: int, rows: int) -> None:
        self.resized.append((cols, rows))

    async def exit_code(self) -> int:
        return self._exit_code_val

    async def aclose(self) -> None:
        self.closed = True


def test_docker_exec_ws_rbac_guards_io_resize_ping_exit_idle_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "unix:///var/run/docker.sock")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ENABLE_EXEC", "true")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_EXEC_CONTAINERS", '["core-api-1"]')
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_MAX_EXEC_SESSIONS", "1")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_EXEC_IDLE_TIMEOUT_SECONDS", "0.08")

    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "docker_compose"])
    app = create_app(settings)
    docker_plugin: Any = app.state.plugin_manager._records["docker_compose"].instance
    assert docker_plugin is not None
    docker_plugin.http_transport = _build_docker_transport()
    docker_plugin.exec_idle_check_interval = 0.02

    sessions_created: list[_FakeExecSession] = []

    async def fake_connector(**_: Any) -> _FakeExecSession:
        sess = _FakeExecSession(exit_code_val=42)
        sessions_created.append(sess)
        return sess

    docker_plugin.exec_connector = fake_connector

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # 1. Disallowed container & disallowed shell -> WS 1008 + denied audit
        for bad_url in (
            "/api/v1/plugins/docker_compose/ws/containers/core-db-1/exec?shell=/bin/sh",
            "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/usr/bin/python3",
        ):
            with pytest.raises(WebSocketDisconnect) as denied:
                with client.websocket_connect(bad_url, headers=headers):
                    pass
            assert denied.value.code == 1008

        # 2. RBAC: operator role (non-admin) denied on exec WS -> 1008 + denied audit
        app.dependency_overrides[current_principal] = lambda: _RolePrincipal(
            identity="op-charlie",
            source="proxy",
            role="operator",
        )
        with pytest.raises(WebSocketDisconnect) as role_denied:
            with client.websocket_connect(
                "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/sh",
                headers=headers,
            ):
                pass
        assert role_denied.value.code == 1008
        app.dependency_overrides.clear()

        # 3. Bidirectional terminal I/O, resize, ping/pong, exit code
        with client.websocket_connect(
            "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/bash",
            headers=headers,
        ) as ws:
            assert ws.receive_bytes() == b"welcome-shell\n"
            ws.send_bytes(b"id\n")
            assert ws.receive_bytes() == b"echo:id\n"
            ws.send_text('{"type":"resize","cols":120,"rows":40}')
            ws.send_text('{"type":"ping"}')
            assert ws.receive_json() == {"type": "pong"}
            ws.send_bytes(b"exit")
            assert ws.receive_json() == {"type": "exit", "code": 42}

        assert sessions_created[0].resized == [(120, 40)]
        assert sessions_created[0].closed is True

        # 4. Idle timeout
        async def quiet_connector(**_: Any) -> _FakeExecSession:
            return _FakeExecSession(stall=True)

        docker_plugin.exec_connector = quiet_connector
        with client.websocket_connect(
            "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/ash",
            headers=headers,
        ) as ws:
            assert ws.receive_json() == {"type": "error", "reason": "session_idle_timeout"}

        # 5. Audit logs contain started + closed with duration_seconds
        audit_entries = client.get(
            "/api/v1/plugins/ops_audit/entries?limit=20",
            headers=headers,
        ).json()["entries"]
        closed_entries = [
            e for e in audit_entries if "Closed container exec session" in e["summary"]
        ]
        assert len(closed_entries) >= 1
        assert "s)" in closed_entries[0]["summary"]

        # 6. Fail-closed audit when ops_audit stops -> WS 1013
        assert client.post("/api/v1/plugins/ops_audit/stop", headers=headers).status_code == 200
        with pytest.raises(WebSocketDisconnect) as no_audit_ws:
            with client.websocket_connect(
                "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/sh",
                headers=headers,
            ):
                pass
        assert no_audit_ws.value.code == 1013


async def test_docker_compose_stop_closes_active_exec_sessions_with_1001(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "unix:///var/run/docker.sock")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ENABLE_EXEC", "true")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_EXEC_CONTAINERS", '["core-api-1"]')

    manager = PluginManager(
        (PLUGINS_ROOT,),
        operation_timeout_seconds=5.0,
        event_handler_timeout_seconds=1.0,
        enabled_plugins=["ops_audit", "docker_compose"],
    )
    manager.discover()
    manager.validate()
    plugin = manager._records["docker_compose"].instance
    assert plugin is not None
    cast(Any, plugin).http_transport = _build_docker_transport()
    await manager.start_all()

    class _TrackedWs:
        def __init__(self) -> None:
            self.closed: list[tuple[int, str | None]] = []

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            self.closed.append((code, reason))

    tracked = _TrackedWs()
    cast(Any, plugin).require_sessions().register(tracked, actor="sre-alice", target="core-api-1")
    await manager.stop_plugin("docker_compose", actor="sre-alice")
    assert tracked.closed == [(1001, "Plugin stopping")]
    assert plugin.state is PluginState.STOPPED
    await manager.stop_all()


async def test_docker_capabilities_and_action_failure_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "https://docker.example.com")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_READ_ONLY", "false")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_PROJECTS", '["core"]')

    manager = PluginManager(
        (PLUGINS_ROOT,),
        operation_timeout_seconds=5.0,
        event_handler_timeout_seconds=1.0,
        enabled_plugins=["ops_audit", "docker_compose"],
    )
    manager.discover()
    manager.validate()
    plugin = manager._records["docker_compose"].instance
    assert plugin is not None
    cast(Any, plugin).http_transport = _build_docker_transport(fail_action_ref=DB_CONTAINER_ID)
    await manager.start_all()

    assert plugin.context is not None
    inv = cast(
        DockerInventoryCapability,
        manager._services.get_record("docker.inventory").instance,
    )
    summary = await inv.get_summary()
    assert type(summary).__name__ == "DockerSummaryResponse"
    assert summary.configured is True
    assert summary.stacks_total == 1
    assert len(summary.issues) == 3

    stacks_cap = await inv.list_stacks()
    assert len(stacks_cap.stacks) == 1
    containers_cap = await inv.list_containers(project="core")
    assert len(containers_cap.containers) == 2
    detail_cap = await inv.get_container_detail("core-api-1")
    assert detail_cap.name == "core-api-1"
    validated_summary = DockerSummaryResponse.model_validate(summary.model_dump())
    assert isinstance(validated_summary, DockerSummaryResponse)

    logs_cap = cast(
        DockerLogsCapability,
        manager._services.get_record("docker.logs").instance,
    )
    logs_resp = await logs_cap.get_logs("core-api-1", tail=10)
    assert logs_resp.container_name == "core-api-1"

    actions_cap = cast(
        DockerActionsCapability,
        manager._services.get_record("docker.actions").instance,
    )
    pv = await actions_cap.preview_action(
        req=DockerActionPreviewRequest(target_type="stack", target="core", action="recreate_stack"),
        actor="sre-alice",
        plugin=plugin,
    )
    ex = await actions_cap.execute_action(token=pv.token, actor="sre-alice", plugin=plugin)
    assert ex.status == "failed"
    assert ex.details["failed_container"] == "core-db-1"

    # Single container upstream 500 -> status="failed" with audit_id
    pv2 = await actions_cap.preview_action(
        req=DockerActionPreviewRequest(
            target_type="container",
            target="core-db-1",
            action="restart",
        ),
        actor="sre-alice",
        plugin=plugin,
    )
    ex2 = await actions_cap.execute_action(token=pv2.token, actor="sre-alice", plugin=plugin)
    assert ex2.status == "failed"
    assert ex2.audit_id.startswith("aud-")

    # Unit check of service error & health_snapshot when stopped
    svc = cast(DockerComposeService, cast(Any, plugin).service)
    assert svc.health_snapshot().status == HealthStatus.HEALTHY
    await manager.stop_all()


async def test_docker_service_edge_errors() -> None:
    svc = DockerComposeService(DockerComposeSettings(api_url="https://docker.example.com"))

    async def err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/bad-json"):
            return httpx.Response(200, content=b"not-json")
        if request.url.path.endswith("/stream-fail"):
            return httpx.Response(502, text="bad gateway")
        raise httpx.ConnectError("refused")

    svc.set_client(
        BoundedClient(
            httpx.AsyncClient(
                base_url="https://docker.example.com",
                transport=httpx.MockTransport(err_handler),
            )
        )
    )
    with pytest.raises(DockerServiceError) as exc_info:
        await svc.list_containers()
    assert exc_info.value.status_code == 502

    sse_chunks: list[str] = []
    async for chunk in svc.stream_logs(container_id="stream-fail", tty=False, tail=10):
        sse_chunks.append(chunk)
    assert any("event: error" in c for c in sse_chunks)
    assert svc.is_configured is True
    await svc.stop()


async def test_docker_exec_live_tcp_upgrade_session_and_ssl_contexts(
    tmp_path: Path,
) -> None:
    import ssl

    from reliaforge_plugins.plugins.docker_compose.exec_ws import (
        _build_ws_ssl_context,
        open_docker_exec_session,
    )

    # 1. Verify SSL context helper branches
    svc_plain = DockerComposeService(DockerComposeSettings(api_url="http://127.0.0.1:2375"))
    assert _build_ws_ssl_context(svc_plain) is None

    svc_insecure = DockerComposeService(
        DockerComposeSettings(api_url="https://docker.example.com:2376", verify_tls=False)
    )
    insecure_ctx = _build_ws_ssl_context(svc_insecure)
    assert isinstance(insecure_ctx, ssl.SSLContext)
    assert insecure_ctx.verify_mode == ssl.CERT_NONE

    svc_default_tls = DockerComposeService(
        DockerComposeSettings(api_url="https://docker.example.com:2376", verify_tls=True)
    )
    assert isinstance(_build_ws_ssl_context(svc_default_tls), ssl.SSLContext)

    # 2. Exercise open_docker_exec_session over real loopback TCP upgrade
    seen_stdin: list[bytes] = []

    async def handle_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = await reader.read(1024)
            if not chunk:
                break
            buf.extend(chunk)
        # Send HTTP 101 + leftover initial stdout bytes in same write
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: tcp\r\n\r\ninit-banner\n")
        await writer.drain()
        data = await reader.read(64)
        seen_stdin.append(data)
        writer.write(b"pong-out\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_tcp, "127.0.0.1", 0)
    sock = server.sockets[0]
    port = sock.getsockname()[1]

    resized: list[tuple[str, str | None, str | None]] = []

    async def docker_http(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/exec"):
            return httpx.Response(201, json={"Id": "exec-123"})
        if request.url.path.endswith("/resize"):
            resized.append(
                (
                    request.url.path,
                    request.url.params.get("w"),
                    request.url.params.get("h"),
                )
            )
            return httpx.Response(200)
        if request.url.path.endswith("/exec/exec-123/json"):
            return httpx.Response(200, json={"ExitCode": 7})
        return httpx.Response(404)

    svc = DockerComposeService(
        DockerComposeSettings(
            api_url=f"http://127.0.0.1:{port}",
            api_token=SecretStr("example-token-placeholder"),
        )
    )
    svc.set_client(
        BoundedClient(
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                transport=httpx.MockTransport(docker_http),
            )
        )
    )
    try:
        sess = await open_docker_exec_session(
            service=svc,
            container_id=API_CONTAINER_ID,
            shell="/bin/sh",
        )
        assert await sess.read() == b"init-banner\n"
        await sess.write(b"whoami\n")
        assert await sess.read() == b"pong-out\n"
        await sess.resize(100, 30)
        assert await sess.exit_code() == 7
        await sess.aclose()
    finally:
        server.close()
        await server.wait_closed()
        await svc.stop()

    assert seen_stdin == [b'{"Detach": false, "Tty": true}whoami\n'] or b"whoami\n" in b"".join(
        seen_stdin
    )
    assert ("/v1.45/exec/exec-123/resize", "80", "24") in resized
    assert ("/v1.45/exec/exec-123/resize", "100", "30") in resized
    _ = tmp_path


def test_docker_compose_diff_variants_and_no_drift(tmp_path: Path) -> None:
    from reliaforge_plugins.plugins.docker_compose.diff import (
        build_stack_diff,
        has_compose_file,
        resolve_compose_file,
    )

    assert has_compose_file(None, "demo") is False
    assert has_compose_file(str(tmp_path / "missing"), "demo") is False
    with pytest.raises(ComposeDiffError):
        resolve_compose_file(None, "demo")
    with pytest.raises(ComposeDiffError):
        resolve_compose_file(str(tmp_path / "missing"), "demo")

    root = tmp_path / "projects"
    demo = root / "demo"
    demo.mkdir(parents=True)
    compose_path = demo / "docker-compose.yml"
    compose_path.write_text(
        """
services:
  web:
    image: nginx:1.27
    ports:
      - published: 8080
        target: 80
        protocol: tcp
      - "443:443"
    environment:
      - MODE=prod
      - SECRET_KEY=placeholder-secret
      - BARE_FLAG
    volumes:
      - source: /data
        target: /app/data
        read_only: true
    restart: always
""",
        encoding="utf-8",
    )
    resolved_path, label = resolve_compose_file(str(root), "demo")
    assert resolved_path == compose_path.resolve()
    assert label == "demo/docker-compose.yml"

    matching_inspect = {
        "Name": "/demo-web-1",
        "Config": {
            "Image": "nginx:1.27",
            "Env": ["MODE=prod", "SECRET_KEY=different-placeholder-secret", "BARE_FLAG="],
            "Labels": {"com.docker.compose.service": "web"},
        },
        "HostConfig": {
            "PortBindings": {
                "80/tcp": [{"HostPort": "8080"}],
                "443": [{"HostPort": "443"}],
            },
            "Binds": [],
            "RestartPolicy": {"Name": "always"},
        },
        "Mounts": [{"Source": "/data", "Destination": "/app/data", "RW": False}],
    }
    no_diff = build_stack_diff(
        project="demo",
        compose_path=resolved_path,
        compose_label=label,
        running_inspections=[matching_inspect],
    )
    assert no_diff.has_changes is False
    assert no_diff.services_changed == []
    assert "No configuration drift detected" in no_diff.summary

    # Empty and malformed root YAML cases
    empty_file = tmp_path / "empty.yaml"
    empty_file.write_text("", encoding="utf-8")
    empty_diff = build_stack_diff(
        project="demo",
        compose_path=empty_file,
        compose_label="demo/empty.yaml",
        running_inspections=[],
    )
    assert empty_diff.has_changes is False

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item\n", encoding="utf-8")
    with pytest.raises(ComposeDiffError):
        build_stack_diff(
            project="demo",
            compose_path=list_yaml,
            compose_label="demo/list.yaml",
            running_inspections=[],
        )


def test_docker_additional_service_and_ws_error_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from reliaforge_plugins.plugins.docker_compose.service import (
        _compute_cpu_percent,
        _compute_memory_stats,
        _extract_health_from_status,
        _format_list_ports,
        _format_unix_ts,
        _stack_status_from_counts,
        validate_container_ref,
    )

    assert _format_unix_ts(0) == ""
    assert _format_unix_ts(True) == ""
    assert _extract_health_from_status("Up (health: starting)", {}) == "starting"
    assert _extract_health_from_status("", {"Health": "healthy"}) == "healthy"
    assert _format_list_ports("bad") == []
    assert _format_list_ports([{"Type": "tcp"}, {"PrivatePort": 80}]) == ["80/tcp"]
    assert _compute_cpu_percent({}) is None
    assert (
        _compute_cpu_percent(
            {
                "cpu_stats": {"cpu_usage": {"total_usage": 10}, "system_cpu_usage": 10},
                "precpu_stats": {"cpu_usage": {"total_usage": 20}, "system_cpu_usage": 10},
            }
        )
        == 0.0
    )
    assert _compute_memory_stats({}) == (None, None, None)
    assert _compute_memory_stats({"memory_stats": {"usage": 100, "stats": {"cache": 20}}}) == (
        80,
        None,
        None,
    )
    assert _stack_status_from_counts(total=2, running=0, unhealthy=0) == "stopped"
    assert _stack_status_from_counts(total=2, running=1, unhealthy=0) == "degraded"
    with pytest.raises(DockerServiceError):
        validate_container_ref("../bad")

    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "unix:///var/run/docker.sock")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_READ_ONLY", "true")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ENABLE_EXEC", "true")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_ALLOWED_EXEC_CONTAINERS", '["core-api-1"]')
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_MAX_EXEC_SESSIONS", "1")

    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "docker_compose"])
    app = create_app(settings)
    docker_plugin: Any = app.state.plugin_manager._records["docker_compose"].instance
    docker_plugin.http_transport = _build_docker_transport()

    async def failing_connector(**_: Any) -> Any:
        raise RuntimeError("boom")

    docker_plugin.exec_connector = failing_connector

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Read-only preview blocked with 403
        ro_res = client.post(
            "/api/v1/plugins/docker_compose/actions/preview",
            json={"target_type": "container", "target": "core-api-1", "action": "restart"},
            headers=headers,
        )
        assert ro_res.status_code == 403

        # Exec connect failure sends error frame cleanly
        with client.websocket_connect(
            "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/sh",
            headers=headers,
        ) as ws:
            assert ws.receive_json() == {"type": "error", "reason": "docker_exec_connect_failed"}

        # Invalid terminal control frame -> error JSON
        async def ok_connector(**_: Any) -> _FakeExecSession:
            return _FakeExecSession(stall=True)

        docker_plugin.exec_connector = ok_connector
        with client.websocket_connect(
            "/api/v1/plugins/docker_compose/ws/containers/core-api-1/exec?shell=/bin/sh",
            headers=headers,
        ) as ws:
            ws.send_text('{"type":"bogus"}')
            assert ws.receive_json() == {
                "type": "error",
                "reason": "invalid terminal control message",
            }


async def test_docker_health_unconfigured_healthy_and_unreachable_degraded() -> None:
    from reliaforge.plugins.contract import PluginManifest

    from reliaforge_plugins.plugins.docker_compose.plugin import Plugin

    manifest = PluginManifest(
        id="docker_compose",
        name="Docker Compose",
        version="1.0.0",
        description="Docker Compose test manifest",
        api_version="v1",
        entrypoint="plugin:Plugin",
    )
    plugin = Plugin(manifest)
    # Before initialization (service=None) -> HEALTHY, configured=False
    pre_health = plugin._on_health_check()
    assert pre_health.status == HealthStatus.HEALTHY
    assert pre_health.details == {"configured": False}

    # Unconfigured service -> HEALTHY, configured=False
    unconf_svc = DockerComposeService(DockerComposeSettings())
    await unconf_svc.start()
    assert unconf_svc.health_snapshot().status == HealthStatus.HEALTHY
    assert unconf_svc.health_snapshot().details == {"configured": False}
    plugin.service = unconf_svc
    assert plugin._on_health_check().status == HealthStatus.HEALTHY
    assert plugin._on_health_check().details == {"configured": False}
    await unconf_svc.stop()

    # Configured + unreachable Docker daemon -> DEGRADED, configured=True
    async def unreachable_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    conf_svc = DockerComposeService(
        DockerComposeSettings(api_url="https://docker.example.com:2376"),
        transport=httpx.MockTransport(unreachable_handler),
    )
    await conf_svc.start()
    assert await conf_svc.poll_health_once() is False
    snap = conf_svc.health_snapshot()
    assert snap.status == HealthStatus.DEGRADED
    assert snap.details is not None
    assert snap.details["configured"] is True
    assert snap.details["healthy"] is False
    plugin.service = conf_svc
    plugin_health = plugin._on_health_check()
    assert plugin_health.status == HealthStatus.DEGRADED
    assert plugin_health.details is not None
    assert plugin_health.details["configured"] is True
    await conf_svc.stop()


def test_docker_stack_priority_sorting_and_restart_pull_actions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "compose"
    for proj, img in (
        ("alpha-healthy", "nginx:1.27"),
        ("beta-drifted", "redis:7.4"),
        ("zeta-broken", "postgres:16"),
    ):
        d = projects_dir / proj
        d.mkdir(parents=True)
        (d / "compose.yaml").write_text(
            f"services:\n  app:\n    image: {img}\n",
            encoding="utf-8",
        )

    containers: list[dict[str, Any]] = [
        {
            "Id": "1" * 64,
            "Names": ["/alpha-healthy-app-1"],
            "Image": "nginx:1.27",
            "State": "running",
            "Status": "Up 1 hour (healthy)",
            "Labels": {
                "com.docker.compose.project": "alpha-healthy",
                "com.docker.compose.service": "app",
            },
            "Ports": [],
        },
        {
            "Id": "2" * 64,
            "Names": ["/beta-drifted-app-1"],
            "Image": "redis:7.2",
            "State": "running",
            "Status": "Up 1 hour (healthy)",
            "Labels": {
                "com.docker.compose.project": "beta-drifted",
                "com.docker.compose.service": "app",
            },
            "Ports": [],
        },
        {
            "Id": "3" * 64,
            "Names": ["/zeta-broken-app-1"],
            "Image": "postgres:16",
            "State": "running",
            "Status": "Up 1 hour (unhealthy)",
            "Labels": {
                "com.docker.compose.project": "zeta-broken",
                "com.docker.compose.service": "app",
            },
            "Ports": [],
        },
    ]
    inspects: dict[str, dict[str, Any]] = {
        str(c["Id"]): {
            "Id": str(c["Id"]),
            "Name": c["Names"][0],
            "State": {"Status": "running"},
            "Config": {"Image": c["Image"], "Env": [], "Labels": c["Labels"]},
            "HostConfig": {"PortBindings": {}, "Binds": []},
            "Mounts": [],
            "NetworkSettings": {"Ports": {}, "Networks": {}},
        }
        for c in containers
    }

    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_API_URL", "unix:///var/run/docker.sock")
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_COMPOSE_PROJECTS_DIR", str(projects_dir))
    monkeypatch.setenv("RELIAFORGE_DOCKER_COMPOSE_READ_ONLY", "false")
    monkeypatch.setenv(
        "RELIAFORGE_DOCKER_COMPOSE_ALLOWED_PROJECTS",
        '["alpha-healthy", "beta-drifted", "zeta-broken"]',
    )

    recorded_actions: list[tuple[str, str]] = []
    recorded_pulls: list[str] = []
    settings, headers = _make_proxy_settings(enabled_plugins=["ops_audit", "docker_compose"])
    app = create_app(settings)
    docker_plugin: Any = app.state.plugin_manager._records["docker_compose"].instance
    docker_plugin.http_transport = _build_docker_transport(
        containers=containers,
        inspects=inspects,
        recorded_actions=recorded_actions,
        recorded_pulls=recorded_pulls,
        fail_pull_image="postgres:16",
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        stacks_resp = client.get("/api/v1/plugins/docker_compose/stacks", headers=headers)
        assert stacks_resp.status_code == 200
        stacks = stacks_resp.json()["stacks"]
        assert [s["name"] for s in stacks] == ["zeta-broken", "beta-drifted", "alpha-healthy"]
        assert stacks[0]["status"] == "degraded"
        assert stacks[1]["drift_detected"] is True
        assert stacks[2]["drift_detected"] is False
        assert stacks[0]["allowed_actions"] == ["restart_stack", "pull_stack", "recreate_stack"]

        # Execute restart_stack and pull_stack (success + failure)
        pv_restart = client.post(
            "/api/v1/plugins/docker_compose/actions/preview",
            json={"target_type": "stack", "target": "beta-drifted", "action": "restart_stack"},
            headers=headers,
        )
        assert pv_restart.status_code == 200
        ex_restart = client.post(
            "/api/v1/plugins/docker_compose/actions/execute",
            json={"token": pv_restart.json()["token"]},
            headers=headers,
        )
        assert ex_restart.status_code == 200
        assert ex_restart.json()["status"] == "succeeded"
        assert ex_restart.json()["action_id"] == "restart_stack"

        pv_pull = client.post(
            "/api/v1/plugins/docker_compose/actions/preview",
            json={"target_type": "stack", "target": "beta-drifted", "action": "pull_stack"},
            headers=headers,
        )
        assert pv_pull.status_code == 200
        assert pv_pull.json()["risk"] == "reversible"
        ex_pull = client.post(
            "/api/v1/plugins/docker_compose/actions/execute",
            json={"token": pv_pull.json()["token"]},
            headers=headers,
        )
        assert ex_pull.status_code == 200
        assert ex_pull.json()["status"] == "succeeded"
        assert recorded_pulls == ["redis:7.2"]

        pv_pull_fail = client.post(
            "/api/v1/plugins/docker_compose/actions/preview",
            json={"target_type": "stack", "target": "zeta-broken", "action": "pull_stack"},
            headers=headers,
        )
        ex_pull_fail = client.post(
            "/api/v1/plugins/docker_compose/actions/execute",
            json={"token": pv_pull_fail.json()["token"]},
            headers=headers,
        )
        assert ex_pull_fail.status_code == 200
        assert ex_pull_fail.json()["status"] == "failed"
        assert ex_pull_fail.json()["details"]["failed_image"] == "postgres:16"
