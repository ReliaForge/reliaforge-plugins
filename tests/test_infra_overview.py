"""Tests for the infra_overview aggregator plugin loaded through PluginManager."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.config import AppSettings

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins.plugins.infra_overview.settings import InfraOverviewSettings

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _write_stub_providers(
    root: Path,
    *,
    k8s_delay_seconds: float = 0.0,
    obs_fail: bool = False,
    include_obs_and_argo: bool = True,
) -> Path:
    specs: dict[str, dict[str, Any]] = {
        "ops_audit": {
            "capabilities": ["ops_audit.recorder"],
            "body": (
                "from datetime import UTC, datetime\n"
                "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
                "from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput\n"
                "from reliaforge_plugins._shared.intents import RiskLevel\n"
                "class _StubAudit:\n"
                "    async def record(self, entry: AuditRecordInput) -> AuditEntryView:\n"
                "        raise NotImplementedError\n"
                "    async def query(self, *, plugin_id=None, actor=None, "
                "outcome=None, limit=50, offset=0):\n"
                "        return [\n"
                "            AuditEntryView(\n"
                "                id='aud-0001',\n"
                "                timestamp=datetime(2026, 11, 27, 12, 0, tzinfo=UTC),\n"
                "                plugin_id='kubernetes',\n"
                "                actor='operator',\n"
                "                action='rollout_restart',\n"
                "                target='deployment/finance/api',\n"
                "                risk=RiskLevel.REVERSIBLE,\n"
                "                outcome='succeeded',\n"
                "                reason='Restarted deployment',\n"
                "                metadata={},\n"
                "            )\n"
                "        ]\n"
                "class Plugin(BasePlugin):\n"
                "    async def _on_initialize(self) -> None:\n"
                "        self.context.register_service('ops_audit.recorder', _StubAudit())\n"
                "    async def _on_start(self) -> None: return None\n"
                "    async def _on_stop(self) -> None: return None\n"
                "    def _on_health_check(self) -> PluginHealth:\n"
                "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
            ),
        },
        "proxmox": {
            "capabilities": ["proxmox.inventory"],
            "body": (
                "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
                "class _StubProxmox:\n"
                "    async def get_overview(self):\n"
                "        return {\n"
                "            'configured': True,\n"
                "            'nodes': [{\n"
                "                'node': 'pve-01',\n"
                "                'status': 'online',\n"
                "                'cpu_ratio': 0.12,\n"
                "                'mem_used_bytes': 16000000000,\n"
                "                'mem_total_bytes': 32000000000,\n"
                "            }],\n"
                "        }\n"
                "    async def list_all_guests(self):\n"
                "        return [\n"
                "            {'node': 'pve-01', 'vmid': 102, 'kind': 'qemu', "
                "'name': 'cluster-01', 'status': 'running'},\n"
                "            {'node': 'pve-01', 'vmid': 103, 'kind': 'lxc', "
                "'name': 'dns-01', 'status': 'running'},\n"
                "        ]\n"
                "class Plugin(BasePlugin):\n"
                "    async def _on_initialize(self) -> None:\n"
                "        self.context.register_service('proxmox.inventory', _StubProxmox())\n"
                "    async def _on_start(self) -> None: return None\n"
                "    async def _on_stop(self) -> None: return None\n"
                "    def _on_health_check(self) -> PluginHealth:\n"
                "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
            ),
        },
        "kubernetes": {
            "capabilities": ["kubernetes.inventory"],
            "body": (
                "import asyncio\n"
                "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
                "class _StubKubernetes:\n"
                "    async def get_summary(self):\n"
                f"        if {k8s_delay_seconds} > 0:\n"
                f"            await asyncio.sleep({k8s_delay_seconds})\n"
                "        return {\n"
                "            'configured': True,\n"
                "            'nodes': [{'name': 'node-01', 'ready': True}],\n"
                "            'counts': {'pods_running': 40, 'pods_total': 42, "
                "'warning_events': 2},\n"
                "        }\n"
                "    async def list_workloads(self):\n"
                f"        if {k8s_delay_seconds} > 0:\n"
                f"            await asyncio.sleep({k8s_delay_seconds})\n"
                "        return {\n"
                "            'workloads': [{\n"
                "                'kind': 'Deployment',\n"
                "                'namespace': 'finance',\n"
                "                'name': 'api',\n"
                "                'ready': 2,\n"
                "                'desired': 2,\n"
                "                'status': 'healthy',\n"
                "            }]\n"
                "        }\n"
                "class Plugin(BasePlugin):\n"
                "    async def _on_initialize(self) -> None:\n"
                "        self.context.register_service('kubernetes.inventory', _StubKubernetes())\n"
                "    async def _on_start(self) -> None: return None\n"
                "    async def _on_stop(self) -> None: return None\n"
                "    def _on_health_check(self) -> PluginHealth:\n"
                "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
            ),
        },
    }
    if include_obs_and_argo:
        specs["observability"] = {
            "capabilities": ["observability.alerts"],
            "body": (
                "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
                "class _StubObs:\n"
                "    async def get_alert_counts(self):\n"
                f"        if {obs_fail}:\n"
                "            raise RuntimeError('alertmanager unreachable')\n"
                "        return {'firing': 1, 'silenced': 2}\n"
                "class Plugin(BasePlugin):\n"
                "    async def _on_initialize(self) -> None:\n"
                "        self.context.register_service('observability.alerts', _StubObs())\n"
                "    async def _on_start(self) -> None: return None\n"
                "    async def _on_stop(self) -> None: return None\n"
                "    def _on_health_check(self) -> PluginHealth:\n"
                "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
            ),
        }
        specs["gitops_argocd"] = {
            "capabilities": ["argocd.applications"],
            "body": (
                "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
                "class _StubArgo:\n"
                "    async def get_summary(self):\n"
                "        return {'total': 10, 'synced': 9, 'healthy': 8}\n"
                "class Plugin(BasePlugin):\n"
                "    async def _on_initialize(self) -> None:\n"
                "        self.context.register_service('argocd.applications', _StubArgo())\n"
                "    async def _on_start(self) -> None: return None\n"
                "    async def _on_stop(self) -> None: return None\n"
                "    def _on_health_check(self) -> PluginHealth:\n"
                "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
            ),
        }

    for plugin_id, info in specs.items():
        plugin_dir = root / plugin_id
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": plugin_id,
                    "name": f"Stub {plugin_id}",
                    "version": "1.0.0",
                    "description": "Stub provider for infra_overview tests.",
                    "api_version": "v1",
                    "entrypoint": "plugin:Plugin",
                    "dependencies": [],
                    "capabilities": info["capabilities"],
                }
            ),
            encoding="utf-8",
        )
        (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
        (plugin_dir / "plugin.py").write_text(str(info["body"]), encoding="utf-8")
    return root


def _configure_overview_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    timeout_seconds: str = "2.0",
) -> None:
    monkeypatch.setenv(
        "RELIAFORGE_INFRA_OVERVIEW_CATALOG_JSON",
        json.dumps(
            [
                {
                    "id": "app-1",
                    "name": "Finance",
                    "category": "Apps",
                    "workload_ref": "Deployment/finance/api",
                    "links": [{"label": "Open", "href": "https://app.example.com"}],
                }
            ]
        ),
    )
    monkeypatch.setenv("RELIAFORGE_INFRA_OVERVIEW_NODE_VM_MAPPING_JSON", '{"node-01": 102}')
    monkeypatch.setenv(
        "RELIAFORGE_INFRA_OVERVIEW_PLATFORM_LINKS_JSON",
        '[{"label": "Grafana", "href": "https://grafana.example.com"}]',
    )
    monkeypatch.setenv("RELIAFORGE_INFRA_OVERVIEW_PROVIDER_TIMEOUT_SECONDS", timeout_seconds)


def test_infra_overview_settings_rejects_invalid_json() -> None:
    with pytest.raises(ValidationError):
        InfraOverviewSettings(catalog_json="{}")
    with pytest.raises(ValidationError):
        InfraOverviewSettings(node_vm_mapping_json="[]")
    with pytest.raises(ValidationError):
        InfraOverviewSettings(
            platform_links_json='[{"label": "Bad", "href": "javascript:alert(1)"}]'
        )


def test_infra_overview_with_zero_optional_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_overview_env(monkeypatch)
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["infra_overview"],
    )
    with TestClient(create_app(settings)) as client:
        plugin_view = client.get("/api/v1/plugins/infra_overview").json()
        assert plugin_view["state"] == "running"
        assert plugin_view["health"]["status"] == "healthy"
        assert "example.com" not in json.dumps(plugin_view["health"])

        snapshot = client.get("/api/v1/plugins/infra_overview/snapshot")
        assert snapshot.status_code == 200
        body = snapshot.json()
        assert {p["id"]: p["status"] for p in body["providers"]} == {
            "proxmox": "unavailable",
            "kubernetes": "unavailable",
            "observability": "unavailable",
            "gitops_argocd": "unavailable",
            "ops_audit": "unavailable",
        }
        assert all(p["metrics"] == {} for p in body["providers"])
        assert body["attention_items"] == []
        assert body["topology"] == []
        assert body["kubernetes"] == {
            "nodes_ready": 0,
            "nodes_total": 0,
            "pods_running": 0,
            "pods_total": 0,
            "pods_succeeded": 0,
            "pods_failed": 0,
            "pods_pending": 0,
            "pods_unhealthy": 0,
            "warning_events": 0,
            "restarting_pods": 0,
        }
        assert body["alerts"] == {"firing": 0, "silenced": 0, "meta": 0}
        assert body["argocd"] == {
            "total": 0,
            "synced": 0,
            "healthy": 0,
            "out_of_sync": 0,
            "degraded": 0,
        }
        assert body["docker"] is None
        assert body["edge_health"] is None
        assert body["storage_backup"] is None
        assert body["recent_audit"] == []
        assert body["catalog"][0]["status"] == "unknown"
        assert body["catalog"][0]["proxmox_vmid"] is None
        assert body["platform_links"] == [
            {"label": "Grafana", "href": "https://grafana.example.com"}
        ]


def test_infra_overview_with_all_providers_and_optional_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_overview_env(monkeypatch)
    isolated_root = tmp_path / "all_providers_plugins"
    isolated_root.mkdir()
    for name in ("infra_overview", "observability", "gitops_argocd"):
        shutil.copytree(
            PLUGINS_ROOT / name,
            isolated_root / name,
            ignore=shutil.ignore_patterns("ui"),
        )
    _write_stub_providers(isolated_root, include_obs_and_argo=False)
    monkeypatch.setenv(
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL", "https://alertmanager.example.com"
    )
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")

    async def upstream_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "alertmanager.example.com":
            if request.url.path == "/-/ready":
                return httpx.Response(200, text="ready")
            if request.url.path == "/api/v2/alerts":
                return httpx.Response(
                    200,
                    json=[
                        {"fingerprint": "fp-1", "status": {"state": "active"}},
                        {
                            "fingerprint": "fp-2",
                            "status": {"state": "suppressed", "silencedBy": ["sil-001"]},
                        },
                        {
                            "fingerprint": "fp-3",
                            "status": {"state": "suppressed", "silencedBy": ["sil-002"]},
                        },
                        {
                            "fingerprint": "fp-4",
                            "status": {"state": "suppressed", "inhibitedBy": ["fp-1"]},
                        },
                    ],
                )
            if request.url.path == "/api/v2/silences":
                return httpx.Response(200, json=[])
        if request.url.host == "argo.example.com":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {"name": "monitoring"},
                            "status": {
                                "sync": {"status": "Synced"},
                                "health": {"status": "Healthy"},
                            },
                        },
                        {
                            "metadata": {"name": "finance"},
                            "status": {
                                "sync": {"status": "OutOfSync"},
                                "health": {"status": "Degraded"},
                            },
                        },
                    ]
                },
            )
        return httpx.Response(404)

    def _factory(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=httpx.MockTransport(upstream_handler),
        )

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(isolated_root),
        plugin_entry_points=False,
        enabled_plugins=[
            "infra_overview",
            "proxmox",
            "kubernetes",
            "observability",
            "gitops_argocd",
            "ops_audit",
        ],
    )
    with patch.object(shared_http, "build_async_client", side_effect=_factory):
        with TestClient(create_app(settings)) as client:
            res = client.get("/api/v1/plugins/infra_overview/snapshot")
            assert res.status_code == 200
            body = res.json()
            assert {p["id"]: p["status"] for p in body["providers"]} == {
                "proxmox": "healthy",
                "kubernetes": "healthy",
                "observability": "healthy",
                "gitops_argocd": "healthy",
                "ops_audit": "healthy",
            }
            assert body["topology"] == [
                {
                    "host": "pve-01",
                    "status": "online",
                    "cpu_ratio": 0.12,
                    "mem_ratio": 0.5,
                    "guests": [
                        {
                            "vmid": 102,
                            "kind": "qemu",
                            "name": "cluster-01",
                            "status": "running",
                            "cpu_ratio": None,
                            "mem_ratio": None,
                            "k8s_node": "node-01",
                            "k8s_node_detail": {
                                "name": "node-01",
                                "ready": True,
                                "pods_running": 40,
                                "pods_total": 42,
                                "cpu_ratio": None,
                                "mem_ratio": None,
                            },
                        },
                        {
                            "vmid": 103,
                            "kind": "lxc",
                            "name": "dns-01",
                            "status": "running",
                            "cpu_ratio": None,
                            "mem_ratio": None,
                            "k8s_node": None,
                            "k8s_node_detail": None,
                        },
                    ],
                }
            ]
            assert body["kubernetes"] == {
                "nodes_ready": 1,
                "nodes_total": 1,
                "pods_running": 40,
                "pods_total": 42,
                "pods_succeeded": 0,
                "pods_failed": 0,
                "pods_pending": 0,
                "pods_unhealthy": 0,
                "warning_events": 2,
                "restarting_pods": 0,
            }
            assert body["alerts"] == {"firing": 1, "silenced": 2, "meta": 0}
            assert body["argocd"] == {
                "total": 2,
                "synced": 1,
                "healthy": 1,
                "out_of_sync": 1,
                "degraded": 1,
            }
            providers_by_id = {p["id"]: p for p in body["providers"]}
            assert providers_by_id["proxmox"]["metrics"] == {
                "nodes": 1,
                "guests": 2,
                "vms_running": 1,
                "vms_total": 1,
                "lxcs_running": 1,
                "lxcs_total": 1,
            }
            assert providers_by_id["gitops_argocd"]["metrics"] == {
                "synced": 1,
                "healthy": 1,
                "total": 2,
                "out_of_sync": 1,
                "degraded": 1,
            }
            assert providers_by_id["observability"]["metrics"] == {
                "firing": 1,
                "silenced": 2,
                "meta": 0,
            }
            assert len(body["recent_audit"]) == 1
            assert body["recent_audit"][0]["action_id"] == "rollout_restart"
            assert body["catalog"][0]["status"] == "healthy"
            assert body["catalog"][0]["summary"] == "2/2 Ready"
            assert {item["id"] for item in body["attention_items"]} == {
                "alert:fp-1",
                "argocd-app:finance",
            }

            assert client.post("/api/v1/plugins/proxmox/stop").status_code == 200
            degraded = client.get("/api/v1/plugins/infra_overview/snapshot").json()
            providers = {p["id"]: p["status"] for p in degraded["providers"]}
            assert providers["proxmox"] == "unavailable"
            assert providers["kubernetes"] == "healthy"


def test_infra_overview_isolates_timeout_and_failing_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_overview_env(monkeypatch, timeout_seconds="0.15")
    isolated_root = tmp_path / "isolated_plugins"
    isolated_root.mkdir()
    shutil.copytree(
        PLUGINS_ROOT / "infra_overview",
        isolated_root / "infra_overview",
        ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
    )
    _write_stub_providers(
        isolated_root,
        k8s_delay_seconds=3.0,
        obs_fail=True,
        include_obs_and_argo=True,
    )
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(isolated_root),
        plugin_entry_points=False,
        enabled_plugins=[
            "infra_overview",
            "proxmox",
            "kubernetes",
            "observability",
            "gitops_argocd",
            "ops_audit",
        ],
    )
    with TestClient(create_app(settings)) as client:
        started = time.monotonic()
        res = client.get("/api/v1/plugins/infra_overview/snapshot")
        elapsed = time.monotonic() - started
        assert res.status_code == 200
        assert elapsed < 1.5
        body = res.json()
        providers = {p["id"]: p for p in body["providers"]}
        assert providers["kubernetes"]["status"] == "degraded"
        assert providers["kubernetes"]["summary"] == "Timed out"
        assert providers["observability"]["status"] == "degraded"
        assert providers["observability"]["summary"] == "Provider error"
        assert providers["proxmox"]["status"] == "healthy"
        assert providers["gitops_argocd"]["status"] == "healthy"
        assert providers["ops_audit"]["status"] == "healthy"
        assert body["catalog"][0]["status"] == "unknown"


async def test_infra_overview_handles_unconfigured_degraded_and_interface_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_overview_env(monkeypatch)
    from reliaforge.events import EventBus
    from reliaforge.plugins.context import PluginContext
    from reliaforge.plugins.contract import PluginManifest
    from reliaforge.plugins.settings import load_plugin_settings
    from reliaforge.services import ServiceContainer

    from reliaforge_plugins._shared.audit import AuditEntryView
    from reliaforge_plugins._shared.intents import RiskLevel
    from reliaforge_plugins.plugins.infra_overview.plugin import Plugin as OverviewPlugin
    from reliaforge_plugins.plugins.infra_overview.settings import InfraOverviewSettings

    class _BadProxmox:
        pass

    class _UnconfiguredK8s:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False}

        async def list_workloads(self) -> list[Any]:
            return []

    class _MixedAudit:
        async def record(self, entry: Any) -> AuditEntryView:
            raise NotImplementedError

        async def query(self, **_: Any) -> list[AuditEntryView]:
            from datetime import UTC, datetime

            return [
                AuditEntryView(
                    id="aud-2",
                    timestamp=datetime.now(UTC),
                    plugin_id="kubernetes",
                    actor="alice",
                    action="scale",
                    target="deploy/web",
                    risk=RiskLevel.REVERSIBLE,
                    outcome="denied",
                    reason="Denied by policy",
                ),
                AuditEntryView(
                    id="aud-3",
                    timestamp=datetime.now(UTC),
                    plugin_id="proxmox",
                    actor="alice",
                    action="reboot",
                    target="102",
                    risk=RiskLevel.REVERSIBLE,
                    outcome="failed",
                ),
            ]

    class _UnconfiguredObs:
        async def get_alert_counts(self) -> dict[str, Any]:
            return {"configured": False, "firing": 0, "silenced": 0}

    class _UnconfiguredArgo:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False, "total": 0, "synced": 0, "healthy": 0}

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "infra_overview" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = OverviewPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("proxmox.inventory", "proxmox", _BadProxmox())
    services.register("kubernetes.inventory", "kubernetes", _UnconfiguredK8s())
    services.register("observability.alerts", "observability", _UnconfiguredObs())
    services.register("argocd.applications", "gitops_argocd", _UnconfiguredArgo())
    services.register("ops_audit.recorder", "ops_audit", _MixedAudit())
    ctx = PluginContext(
        "infra_overview",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(InfraOverviewSettings, "infra_overview"),
        dependencies=("proxmox", "kubernetes", "observability", "gitops_argocd", "ops_audit"),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    snapshot = await plugin.service.get_snapshot()
    providers = {p.id: p for p in snapshot.providers}
    assert providers["proxmox"].status == "degraded"
    assert providers["proxmox"].summary == "Interface error"
    assert providers["kubernetes"].status == "unavailable"
    assert providers["kubernetes"].summary == "Not configured"
    assert providers["observability"].status == "unavailable"
    assert providers["observability"].summary == "Not configured"
    assert providers["gitops_argocd"].status == "unavailable"
    assert providers["gitops_argocd"].summary == "Not configured"
    assert [entry.status for entry in snapshot.recent_audit] == ["blocked", "failed"]
    await plugin.stop()


def _cockpit_pve_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    pve_routes: dict[str, Any] = {
        "/api2/json/nodes": [
            {
                "node": "pve",
                "status": "online",
                "cpu": 0.24,
                "maxcpu": 16,
                "mem": 85_000_000_000,
                "maxmem": 100_000_000_000,
                "uptime": 86400,
            }
        ],
        "/api2/json/nodes/pve/version": {"version": "9.1.1"},
        "/api2/json/cluster/resources": [
            {
                "vmid": 101,
                "type": "qemu",
                "name": "fnos-nas",
                "node": "pve",
                "status": "running",
                "cpu": 0.1,
                "mem": 2_000_000_000,
                "maxmem": 8_000_000_000,
            },
            {
                "vmid": 102,
                "type": "qemu",
                "name": "homelab-k3s",
                "node": "pve",
                "status": "running",
                "cpu": 0.25,
                "mem": 12_000_000_000,
                "maxmem": 24_000_000_000,
            },
            {
                "vmid": 104,
                "type": "qemu",
                "name": "backup-node",
                "node": "pve",
                "status": "stopped",
                "cpu": 0.0,
                "mem": 0,
                "maxmem": 4_000_000_000,
            },
            {
                "vmid": 106,
                "type": "lxc",
                "name": "xbloom-studio",
                "node": "pve",
                "status": "running",
                "cpu": 0.05,
                "mem": 512_000_000,
                "maxmem": 2_048_000_000,
            },
        ],
        "/api2/json/nodes/pve/storage": [
            {
                "storage": "local-lvm",
                "type": "lvmthin",
                "active": 1,
                "used": 920_000_000_000,
                "total": 1_000_000_000_000,
                "avail": 80_000_000_000,
            },
            {
                "storage": "archive",
                "type": "dir",
                "active": 1,
                "used": 300_000_000_000,
                "total": 1_000_000_000_000,
                "avail": 700_000_000_000,
            },
        ],
    }
    if path in pve_routes:
        return httpx.Response(200, json={"data": pve_routes[path]})
    return httpx.Response(404, json={"data": None})


def _cockpit_k8s_handler(request: httpx.Request) -> httpx.Response:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    recent_ts = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    stale_ts = (now - timedelta(days=30)).isoformat().replace("+00:00", "Z")

    k8s_pods = [
        {
            "metadata": {"name": "pod-crash", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "ready": False,
                        "restartCount": 25,
                        "lastState": {"terminated": {"finishedAt": recent_ts}},
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                    }
                ],
            },
        },
        {
            "metadata": {"name": "pod-recent-1", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "ready": True,
                        "restartCount": 8,
                        "lastState": {"terminated": {"finishedAt": recent_ts}},
                    }
                ],
            },
        },
        {
            "metadata": {"name": "pod-recent-2", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "ready": True,
                        "restartCount": 3,
                        "lastState": {"terminated": {"finishedAt": recent_ts}},
                    }
                ],
            },
        },
        {
            "metadata": {"name": "pod-stale", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "ready": True,
                        "restartCount": 47,
                        "lastState": {"terminated": {"finishedAt": stale_ts}},
                    }
                ],
            },
        },
        {
            "metadata": {"name": "pod-pull", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Pending",
                "containerStatuses": [
                    {
                        "ready": False,
                        "restartCount": 0,
                        "state": {"waiting": {"reason": "ImagePullBackOff"}},
                    }
                ],
            },
        },
        {
            "metadata": {"name": "pod-job-done", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "job"}]},
            "status": {
                "phase": "Succeeded",
                "containerStatuses": [{"ready": False, "restartCount": 0}],
            },
        },
        {
            "metadata": {"name": "pod-healthy", "namespace": "default"},
            "spec": {"nodeName": "homelab-k3s-01", "containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [{"ready": True, "restartCount": 0}],
            },
        },
    ]
    k8s_routes: dict[str, Any] = {
        "/api/v1/nodes": {
            "items": [
                {
                    "metadata": {"name": "homelab-k3s-01"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "capacity": {"cpu": "8", "memory": "16Gi"},
                    },
                }
            ]
        },
        "/apis/metrics.k8s.io/v1beta1/nodes": {
            "items": [
                {
                    "metadata": {"name": "homelab-k3s-01"},
                    "usage": {"cpu": "2", "memory": "8Gi"},
                }
            ]
        },
        "/api/v1/namespaces": {"items": [{"metadata": {"name": "default"}}]},
        "/api/v1/pods": {"items": k8s_pods},
        "/apis/apps/v1/deployments": {
            "items": [
                {
                    "metadata": {"name": "web", "namespace": "default"},
                    "spec": {"replicas": 2},
                    "status": {"readyReplicas": 2, "updatedReplicas": 2},
                }
            ]
        },
        "/apis/apps/v1/statefulsets": {"items": []},
        "/apis/apps/v1/daemonsets": {"items": []},
        "/apis/batch/v1/cronjobs": {"items": []},
        "/apis/batch/v1/jobs": {"items": []},
        "/api/v1/events": {"items": []},
    }
    payload = k8s_routes.get(request.url.path)
    if payload is not None:
        return httpx.Response(200, json=payload)
    return httpx.Response(404)


async def _cockpit_upstream_handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "alertmanager.example.com":
        if request.url.path == "/-/ready":
            return httpx.Response(200, text="ready")
        if request.url.path == "/api/v2/alerts":
            return httpx.Response(
                200,
                json=[
                    {
                        "fingerprint": "fp-real",
                        "labels": {
                            "alertname": "NodeDiskFull",
                            "severity": "critical",
                            "namespace": "infra",
                        },
                        "annotations": {"summary": "Root volume > 90%"},
                        "status": {"state": "active"},
                    },
                    {
                        "fingerprint": "fp-watchdog",
                        "labels": {"alertname": "Watchdog", "severity": "none"},
                        "annotations": {"summary": "Always firing"},
                        "status": {"state": "active"},
                    },
                    {
                        "fingerprint": "fp-inhibitor",
                        "labels": {"alertname": "InfoInhibitor", "severity": "none"},
                        "annotations": {"summary": "Inhibitor"},
                        "status": {"state": "active"},
                    },
                ],
            )
        if request.url.path == "/api/v2/silences":
            return httpx.Response(200, json=[])
    if request.url.host == "argo.example.com":
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "metadata": {"name": "core-dns"},
                        "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}},
                    },
                    {
                        "metadata": {"name": "media-stack"},
                        "status": {
                            "sync": {"status": "OutOfSync"},
                            "health": {"status": "Degraded"},
                            "resources": [
                                {"kind": "Deployment", "status": "OutOfSync"},
                                {"kind": "Service", "status": "OutOfSync"},
                            ],
                        },
                    },
                ]
            },
        )
    return httpx.Response(404)


def test_infra_overview_cockpit_metrics_catalog_vmid_topology_and_attention(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sa_dir = tmp_path / "k8s-sa"
    sa_dir.mkdir()
    (sa_dir / "token").write_text("example-sa-token", encoding="utf-8")

    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", "")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_API_URL", "https://pve.example.com:8006")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_TOKEN_ID", "auditor@pve!reliaforge")
    monkeypatch.setenv("RELIAFORGE_PROXMOX_TOKEN_SECRET", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_API_URL", "https://k8s.example.com:6443")
    monkeypatch.setenv("RELIAFORGE_KUBERNETES_SERVICE_ACCOUNT_DIR", str(sa_dir))
    monkeypatch.setenv(
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "https://alertmanager.example.com",
    )
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv(
        "RELIAFORGE_INFRA_OVERVIEW_NODE_VM_MAPPING_JSON",
        '{"homelab-k3s-01": 102}',
    )
    monkeypatch.setenv(
        "RELIAFORGE_INFRA_OVERVIEW_CATALOG_JSON",
        json.dumps(
            [
                {
                    "id": "fnos-nas",
                    "name": "FNOS NAS",
                    "category": "Storage",
                    "proxmox_vmid": 101,
                    "links": [{"label": "Open", "href": "https://nas.example.com"}],
                },
                {
                    "id": "xbloom-studio",
                    "name": "xBloom Studio",
                    "category": "Apps",
                    "proxmox_vmid": 106,
                },
                {
                    "id": "backup-vm",
                    "name": "Backup VM",
                    "category": "Infra",
                    "proxmox_vmid": 104,
                },
                {
                    "id": "missing-vm",
                    "name": "Missing VM",
                    "category": "Infra",
                    "proxmox_vmid": 999,
                },
                {
                    "id": "web-app",
                    "name": "Web App",
                    "category": "Apps",
                    "workload_ref": "Deployment/default/web",
                },
            ]
        ),
    )

    def _factory(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=httpx.MockTransport(_cockpit_upstream_handler),
        )

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        disabled_plugins=["demo", "runbook"],
    )
    app = create_app(settings)
    pve_plugin: Any = app.state.plugin_manager._records["proxmox"].instance
    k8s_plugin: Any = app.state.plugin_manager._records["kubernetes"].instance
    pve_plugin.http_transport = httpx.MockTransport(_cockpit_pve_handler)
    k8s_plugin.http_transport = httpx.MockTransport(_cockpit_k8s_handler)

    with patch.object(shared_http, "build_async_client", side_effect=_factory):
        with TestClient(app) as client:
            assert client.post("/api/v1/plugins/ops_audit/restart").status_code == 200
            snap_res = client.get("/api/v1/plugins/infra_overview/snapshot")
            assert snap_res.status_code == 200
            snap = snap_res.json()

            providers = {p["id"]: p for p in snap["providers"]}
            assert providers["proxmox"]["metrics"] == {
                "nodes": 1,
                "guests": 4,
                "vms_running": 2,
                "vms_total": 3,
                "lxcs_running": 1,
                "lxcs_total": 1,
            }
            assert providers["kubernetes"]["metrics"] == {
                "nodes_ready": 1,
                "nodes_total": 1,
                "pods_running": 5,
                "pods_total": 7,
                "pods_succeeded": 1,
                "pods_failed": 0,
                "pods_pending": 1,
                "pods_unhealthy": 2,
                "warning_events": 0,
                "restarting_pods": 3,
            }
            assert providers["observability"]["metrics"] == {
                "firing": 1,
                "silenced": 0,
                "meta": 2,
            }
            assert providers["gitops_argocd"]["metrics"] == {
                "synced": 1,
                "healthy": 1,
                "total": 2,
                "out_of_sync": 1,
                "degraded": 1,
            }
            assert providers["ops_audit"]["metrics"]["entries_24h"] >= 1
            assert providers["ops_audit"]["metrics"]["failed_24h"] == 0

            catalog = {item["id"]: item for item in snap["catalog"]}
            assert catalog["fnos-nas"]["status"] == "healthy"
            assert catalog["fnos-nas"]["summary"] == "QEMU 101 · running"
            assert catalog["xbloom-studio"]["status"] == "healthy"
            assert catalog["xbloom-studio"]["summary"] == "LXC 106 · running"
            assert catalog["backup-vm"]["status"] == "stopped"
            assert catalog["backup-vm"]["summary"] == "QEMU 104 · stopped"
            assert catalog["missing-vm"]["status"] == "unknown"
            assert catalog["web-app"]["status"] == "healthy"
            assert catalog["web-app"]["summary"] == "2/2 Ready"

            guests = {g["vmid"]: g for g in snap["topology"][0]["guests"]}
            assert guests[101]["cpu_ratio"] == 0.1
            assert guests[101]["mem_ratio"] == 0.25
            assert guests[102]["k8s_node"] == "homelab-k3s-01"
            assert guests[102]["k8s_node_detail"] == {
                "name": "homelab-k3s-01",
                "ready": True,
                "pods_running": 5,
                "pods_total": 7,
                "cpu_ratio": 0.25,
                "mem_ratio": 0.5,
            }

            attention_by_id = {item["id"]: item for item in snap["attention_items"]}
            assert "alert:fp-real" in attention_by_id
            assert attention_by_id["alert:fp-real"]["route"] == "/p/observability?tab=alerts"
            assert "alert:fp-watchdog" not in attention_by_id
            assert "alert:fp-inhibitor" not in attention_by_id
            assert "k8s-pod:default/pod-stale" not in attention_by_id
            assert "k8s-pod:default/pod-job-done" not in attention_by_id
            assert "k8s-pod:default/pod-healthy" not in attention_by_id
            assert attention_by_id["k8s-pod:default/pod-crash"]["severity"] == "danger"
            assert attention_by_id["k8s-pod:default/pod-crash"]["detail"] == "CrashLoopBackOff"
            assert (
                attention_by_id["k8s-pod:default/pod-crash"]["route"]
                == "/p/kubernetes?tab=pods&ns=default&q=pod-crash"
            )
            assert attention_by_id["k8s-pod:default/pod-pull"]["severity"] == "danger"
            assert attention_by_id["k8s-pod:default/pod-pull"]["kind"] == "pod_unhealthy"
            assert attention_by_id["k8s-pod:default/pod-pull"]["detail"] == "ImagePullBackOff"
            assert attention_by_id["k8s-pod:default/pod-recent-1"]["severity"] == "warning"
            assert attention_by_id["k8s-pod:default/pod-recent-1"]["count"] == 8
            assert attention_by_id["k8s-pod:default/pod-recent-1"]["detail"] == "8 restarts"
            assert attention_by_id["k8s-pod:default/pod-recent-2"]["severity"] == "warning"
            assert (
                attention_by_id["k8s-pod:default/pod-recent-2"]["route"]
                == "/p/kubernetes?tab=pods&ns=default&q=pod-recent-2"
            )
            assert all("(Running)" not in item["detail"] for item in snap["attention_items"])
            assert "argocd-app:media-stack" in attention_by_id
            assert (
                attention_by_id["argocd-app:media-stack"]["route"]
                == "/p/gitops_argocd?app=media-stack"
            )
            assert "pve-mem:pve" in attention_by_id
            assert attention_by_id["pve-mem:pve"]["route"] == "/p/proxmox?node=pve"
            assert "pve-storage:pve/local-lvm" in attention_by_id
            assert attention_by_id["pve-storage:pve/local-lvm"]["route"] == "/p/proxmox?node=pve"
            assert "pve-storage:pve/archive" not in attention_by_id


def _write_optional_domain_stub(
    root: Path,
    *,
    plugin_id: str,
    capability: str,
    body: str,
) -> None:
    plugin_dir = root / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": plugin_id,
                "name": f"Stub {plugin_id}",
                "version": "1.0.0",
                "description": "Stub optional domain provider for infra_overview tests.",
                "api_version": "v1",
                "entrypoint": "plugin:Plugin",
                "dependencies": [],
                "capabilities": [capability],
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "plugin.py").write_text(body, encoding="utf-8")


def _domain_stub_body(
    capability: str,
    summary_expr: str,
    *,
    delay: float = 0.0,
    fail: bool = False,
) -> str:
    return (
        "import asyncio\n"
        "from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth\n"
        "class _StubSummaryProvider:\n"
        "    async def get_summary(self):\n"
        f"        if {delay} > 0:\n"
        f"            await asyncio.sleep({delay})\n"
        f"        if {fail}:\n"
        "            raise RuntimeError('stub domain failure')\n"
        f"        return {summary_expr}\n"
        "class Plugin(BasePlugin):\n"
        "    async def _on_initialize(self) -> None:\n"
        f"        self.context.register_service({capability!r}, _StubSummaryProvider())\n"
        "    async def _on_start(self) -> None: return None\n"
        "    async def _on_stop(self) -> None: return None\n"
        "    def _on_health_check(self) -> PluginHealth:\n"
        "        return PluginHealth(status=HealthStatus.HEALTHY)\n"
    )


def test_infra_overview_aggregates_docker_edge_and_storage_healthy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_overview_env(monkeypatch)
    isolated_root = tmp_path / "domain_healthy_plugins"
    isolated_root.mkdir()
    shutil.copytree(
        PLUGINS_ROOT / "infra_overview",
        isolated_root / "infra_overview",
        ignore=shutil.ignore_patterns("ui"),
    )
    _write_optional_domain_stub(
        isolated_root,
        plugin_id="docker_compose",
        capability="docker.inventory",
        body=_domain_stub_body(
            "docker.inventory",
            repr(
                {
                    "configured": True,
                    "read_only": True,
                    "stacks_total": 2,
                    "stacks_healthy": 2,
                    "containers_total": 5,
                    "containers_running": 5,
                    "containers_unhealthy": 0,
                    "containers_exited": 0,
                    "issues": [],
                }
            ),
        ),
    )
    _write_optional_domain_stub(
        isolated_root,
        plugin_id="edge_health",
        capability="edge.health",
        body=_domain_stub_body(
            "edge.health",
            repr(
                {
                    "configured": True,
                    "targets_total": 4,
                    "targets_healthy": 4,
                    "targets_degraded": 0,
                    "targets_down": 0,
                    "certs_total": 2,
                    "certs_expiring_soon": 0,
                    "certs_expired": 0,
                    "dns_total": 2,
                    "dns_failing": 0,
                    "min_cert_days_remaining": 42,
                    "issues": [],
                }
            ),
        ),
    )
    _write_optional_domain_stub(
        isolated_root,
        plugin_id="storage_backup",
        capability="storage.backup",
        body=_domain_stub_body(
            "storage.backup",
            repr(
                {
                    "configured": True,
                    "mounts_total": 2,
                    "mounts_healthy": 2,
                    "mounts_unhealthy": 0,
                    "pools_total": 1,
                    "pools_degraded": 0,
                    "backups_total": 3,
                    "backups_fresh": 3,
                    "backups_stale": 0,
                    "backups_failed": 0,
                    "issues": [],
                }
            ),
        ),
    )
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(isolated_root),
        plugin_entry_points=False,
        enabled_plugins=["infra_overview", "docker_compose", "edge_health", "storage_backup"],
    )
    with TestClient(create_app(settings)) as client:
        res = client.get("/api/v1/plugins/infra_overview/snapshot")
        assert res.status_code == 200
        body = res.json()
        providers = {p["id"]: p for p in body["providers"]}
        assert providers["docker_compose"]["status"] == "healthy"
        assert providers["docker_compose"]["metrics"]["containers_running"] == 5
        assert providers["edge_health"]["status"] == "healthy"
        assert providers["edge_health"]["metrics"]["min_cert_days_remaining"] == 42
        assert providers["storage_backup"]["status"] == "healthy"
        assert providers["storage_backup"]["metrics"]["backups_fresh"] == 3
        assert body["docker"] == {
            "configured": True,
            "read_only": True,
            "stacks_total": 2,
            "stacks_healthy": 2,
            "containers_total": 5,
            "containers_running": 5,
            "containers_unhealthy": 0,
            "containers_exited": 0,
        }
        assert body["edge_health"] == {
            "configured": True,
            "targets_total": 4,
            "targets_healthy": 4,
            "targets_degraded": 0,
            "targets_down": 0,
            "certs_total": 2,
            "certs_expiring_soon": 0,
            "certs_expired": 0,
            "dns_total": 2,
            "dns_failing": 0,
            "min_cert_days_remaining": 42,
        }
        assert body["storage_backup"] == {
            "configured": True,
            "mounts_total": 2,
            "mounts_healthy": 2,
            "mounts_unhealthy": 0,
            "pools_total": 1,
            "pools_degraded": 0,
            "backups_total": 3,
            "backups_fresh": 3,
            "backups_stale": 0,
            "backups_failed": 0,
        }
        assert body["attention_items"] == []


async def test_infra_overview_degraded_docker_edge_storage_issues_sorted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_overview_env(monkeypatch)
    from reliaforge.events import EventBus
    from reliaforge.plugins.context import PluginContext
    from reliaforge.plugins.contract import PluginManifest
    from reliaforge.plugins.settings import load_plugin_settings
    from reliaforge.services import ServiceContainer

    from reliaforge_plugins.plugins.infra_overview.plugin import Plugin as OverviewPlugin

    assert OverviewPlugin.settings_class is not None

    class _DockerStub:
        async def get_summary(self) -> dict[str, Any]:
            return {
                "configured": True,
                "read_only": False,
                "stacks_total": 2,
                "stacks_healthy": 1,
                "containers_total": 5,
                "containers_running": 3,
                "containers_unhealthy": 1,
                "containers_exited": 1,
                "issues": [
                    {
                        "id": "c-exited",
                        "kind": "container_exited",
                        "target": "media/worker",
                        "severity": "warning",
                        "detail": "Exited (1)",
                    },
                    {
                        "id": "c-unhealthy",
                        "kind": "container_unhealthy",
                        "target": "core/proxy",
                        "severity": "danger",
                        "detail": "Healthcheck failing",
                    },
                ],
            }

    class _EdgeStub:
        async def get_summary(self) -> dict[str, Any]:
            return {
                "configured": True,
                "targets_total": 4,
                "targets_healthy": 2,
                "targets_degraded": 1,
                "targets_down": 1,
                "certs_total": 2,
                "certs_expiring_soon": 1,
                "certs_expired": 0,
                "dns_total": 2,
                "dns_failing": 1,
                "min_cert_days_remaining": 11,
                "issues": [
                    {
                        "id": "tls-soon",
                        "kind": "tls",
                        "target": "app.example.com",
                        "severity": "warning",
                        "detail": "Expires in 11d",
                    },
                    {
                        "id": "dns-mismatch",
                        "kind": "dns",
                        "target": "edge.example.net",
                        "severity": "danger",
                        "detail": "Expected 198.51.100.10",
                    },
                ],
            }

    class _StorageStub:
        async def get_summary(self) -> dict[str, Any]:
            return {
                "configured": True,
                "mounts_total": 2,
                "mounts_healthy": 1,
                "mounts_unhealthy": 1,
                "pools_total": 1,
                "pools_degraded": 0,
                "backups_total": 3,
                "backups_fresh": 2,
                "backups_stale": 1,
                "backups_failed": 0,
                "issues": [
                    {
                        "id": "bak-stale",
                        "kind": "backup",
                        "target": "pg-nightly",
                        "severity": "warning",
                        "detail": "31h since last snapshot",
                    },
                    {
                        "id": "mnt-nas",
                        "kind": "mount",
                        "target": "/mnt/media",
                        "severity": "danger",
                        "detail": "Sentinel missing",
                    },
                ],
            }

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "infra_overview" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = OverviewPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("docker.inventory", "docker_compose", _DockerStub())
    services.register("edge.health", "edge_health", _EdgeStub())
    services.register("storage.backup", "storage_backup", _StorageStub())
    ctx = PluginContext(
        "infra_overview",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(OverviewPlugin.settings_class, "infra_overview"),
        dependencies=("docker_compose", "edge_health", "storage_backup"),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    snapshot = await plugin.service.get_snapshot()
    providers = {p.id: p for p in snapshot.providers}
    assert providers["docker_compose"].status == "degraded"
    assert providers["edge_health"].status == "degraded"
    assert providers["storage_backup"].status == "degraded"
    assert snapshot.docker is not None and snapshot.docker.read_only is False
    assert snapshot.edge_health is not None and snapshot.edge_health.min_cert_days_remaining == 11
    assert snapshot.storage_backup is not None and snapshot.storage_backup.backups_stale == 1

    severities = [item.severity for item in snapshot.attention_items]
    assert severities == ["danger", "danger", "danger", "warning", "warning", "warning"]
    by_id = {item.id: item for item in snapshot.attention_items}
    assert by_id["docker:c-unhealthy"].source == "docker_compose"
    assert by_id["docker:c-unhealthy"].route == "/p/docker_compose"
    assert by_id["edge:dns-mismatch"].source == "edge_health"
    assert by_id["edge:dns-mismatch"].route == "/p/edge_health"
    assert by_id["storage:mnt-nas"].source == "storage_backup"
    assert by_id["storage:mnt-nas"].route == "/p/storage_backup"
    await plugin.stop()


async def test_infra_overview_optional_new_providers_partial_timeout_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_overview_env(monkeypatch, timeout_seconds="0.1")
    from reliaforge.events import EventBus
    from reliaforge.plugins.context import PluginContext
    from reliaforge.plugins.contract import PluginManifest
    from reliaforge.plugins.settings import load_plugin_settings
    from reliaforge.services import ServiceContainer

    from reliaforge_plugins.plugins.infra_overview.plugin import Plugin as OverviewPlugin

    assert OverviewPlugin.settings_class is not None

    class _BadDocker:
        pass

    class _UnconfiguredEdge:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False}

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "infra_overview" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = OverviewPlugin(manifest)
    plugin.mark_validated()

    # Case 1: partial availability (edge unconfigured, docker bad interface, storage absent)
    services = ServiceContainer()
    services.register("docker.inventory", "docker_compose", _BadDocker())
    services.register("edge.health", "edge_health", _UnconfiguredEdge())
    ctx = PluginContext(
        "infra_overview",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(OverviewPlugin.settings_class, "infra_overview"),
        dependencies=("docker_compose", "edge_health", "storage_backup"),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    snap1 = await plugin.service.get_snapshot()
    providers1 = {p.id: p for p in snap1.providers}
    assert providers1["docker_compose"].status == "degraded"
    assert providers1["docker_compose"].summary == "Interface error"
    assert snap1.docker is None
    assert providers1["edge_health"].status == "unavailable"
    assert providers1["edge_health"].summary == "Not configured"
    assert snap1.edge_health is not None and snap1.edge_health.configured is False
    assert "storage_backup" not in providers1
    assert snap1.storage_backup is None
    await plugin.stop()

    # Case 2: timeout isolation, provider error, and None summary payload
    class _SlowEdge:
        async def get_summary(self) -> dict[str, Any]:
            import asyncio

            await asyncio.sleep(2.0)
            return {"configured": True}

    class _FailingStorage:
        async def get_summary(self) -> dict[str, Any]:
            raise RuntimeError("disk check crashed")

    class _NoneDocker:
        async def get_summary(self) -> Any:
            return None

    services2 = ServiceContainer()
    services2.register("docker.inventory", "docker_compose", _NoneDocker())
    services2.register("edge.health", "edge_health", _SlowEdge())
    services2.register("storage.backup", "storage_backup", _FailingStorage())
    ctx2 = PluginContext(
        "infra_overview",
        services2,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(OverviewPlugin.settings_class, "infra_overview"),
        dependencies=("docker_compose", "edge_health", "storage_backup"),
    )
    assert await plugin.initialize(ctx2) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    started = time.monotonic()
    snap2 = await plugin.service.get_snapshot()
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    providers2 = {p.id: p for p in snap2.providers}
    assert providers2["docker_compose"].status == "unavailable"
    assert providers2["docker_compose"].summary == "Not configured"
    assert snap2.docker is not None and snap2.docker.configured is False
    assert providers2["edge_health"].status == "degraded"
    assert providers2["edge_health"].summary == "Timed out"
    assert snap2.edge_health is None
    assert providers2["storage_backup"].status == "degraded"
    assert providers2["storage_backup"].summary == "Provider error"
    assert snap2.storage_backup is None
    await plugin.stop()


def test_alert_attention_items_enrich_job_name_and_pod_targets() -> None:
    from reliaforge_plugins.plugins.infra_overview.models import TopologyHost
    from reliaforge_plugins.plugins.infra_overview.service import (
        _alert_attention_items,
        _argo_attention_items,
        _pod_attention_items,
        _pve_attention_items,
    )

    alerts = _alert_attention_items(
        [
            {
                "fingerprint": "fp-job-1",
                "alertname": "KubeJobFailed",
                "namespace": "batch",
                "severity": "warning",
                "summary": "Job failed to complete.",
                "labels": {
                    "job_name": "nightly-sync-29930",
                    "pod": "kube-state-metrics-0",
                },
            },
            {
                "fingerprint": "fp-job-2",
                "alertname": "KubeJobFailed",
                "namespace": "batch",
                "severity": "critical",
                "job_name": "invoice-export-29931",
                "summary": "Job failed to complete.",
            },
            {
                "fingerprint": "fp-pod-top",
                "alertname": "KubePodCrashLooping",
                "namespace": "apps",
                "severity": "warning",
                "pod": "api-0",
            },
            {
                "fingerprint": "fp-pod-nested",
                "alertname": "KubePodNotReady",
                "namespace": "apps",
                "severity": "warning",
                "labels": {"pod": "worker-1"},
            },
            {
                "fingerprint": "fp-meta",
                "alertname": "Watchdog",
                "is_meta": True,
                "labels": {"pod": "ignored"},
            },
        ]
    )
    assert [item.target for item in alerts] == [
        "batch/KubeJobFailed · nightly-sync-29930",
        "batch/KubeJobFailed · invoice-export-29931",
        "apps/KubePodCrashLooping · api-0",
        "apps/KubePodNotReady · worker-1",
    ]
    assert all(item.route == "/p/observability?tab=alerts" for item in alerts)

    pods = _pod_attention_items(
        [{"namespace": "team a", "name": "api/0", "phase": "Failed", "restarts": 0}]
    )
    assert pods[0].route == "/p/kubernetes?tab=pods&ns=team%20a&q=api%2F0"

    apps = _argo_attention_items(
        [{"name": "web prod", "sync_status": "Synced", "health_status": "Degraded"}]
    )
    assert apps[0].route == "/p/gitops_argocd?app=web%20prod"

    pve = _pve_attention_items(
        [TopologyHost(host="pve 01", status="online", cpu_ratio=0.1, mem_ratio=0.92, guests=[])],
        {
            "pve 01": [
                {"storage": "nvme", "used_fraction": 0.91, "total_bytes": 100, "active": True}
            ]
        },
    )
    assert [item.route for item in pve] == [
        "/p/proxmox?node=pve%2001",
        "/p/proxmox?node=pve%2001",
    ]


async def test_unconfigured_optional_domains_never_emit_degraded_or_issues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_overview_env(monkeypatch)
    from reliaforge.events import EventBus
    from reliaforge.plugins.context import PluginContext
    from reliaforge.plugins.contract import PluginManifest
    from reliaforge.plugins.settings import load_plugin_settings
    from reliaforge.services import ServiceContainer

    from reliaforge_plugins.plugins.infra_overview.plugin import Plugin as OverviewPlugin

    assert OverviewPlugin.settings_class is not None

    class _UnconfiguredDockerWithNoise:
        async def get_summary(self) -> dict[str, Any]:
            return {
                "configured": False,
                "read_only": True,
                "stacks_total": 1,
                "stacks_healthy": 0,
                "containers_unhealthy": 1,
                "issues": [{"id": "noise", "target": "x", "severity": "danger", "detail": "bad"}],
            }

    class _UnconfiguredEdgeWithNoise:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False, "targets_down": 1, "issues": [{"target": "x"}]}

    class _UnconfiguredStorageWithNoise:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False, "mounts_unhealthy": 1, "issues": [{"target": "x"}]}

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "infra_overview" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = OverviewPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    services.register("docker.inventory", "docker_compose", _UnconfiguredDockerWithNoise())
    services.register("edge.health", "edge_health", _UnconfiguredEdgeWithNoise())
    services.register("storage.backup", "storage_backup", _UnconfiguredStorageWithNoise())
    ctx = PluginContext(
        "infra_overview",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(OverviewPlugin.settings_class, "infra_overview"),
        dependencies=("docker_compose", "edge_health", "storage_backup"),
    )
    assert await plugin.initialize(ctx) is True
    assert await plugin.start() is True
    assert plugin.service is not None

    snapshot = await plugin.service.get_snapshot()
    providers = {p.id: p for p in snapshot.providers}
    assert providers["docker_compose"].status == "unavailable"
    assert providers["edge_health"].status == "unavailable"
    assert providers["storage_backup"].status == "unavailable"
    assert snapshot.docker is not None and snapshot.docker.configured is False
    assert snapshot.edge_health is not None and snapshot.edge_health.configured is False
    assert snapshot.storage_backup is not None and snapshot.storage_backup.configured is False
    assert snapshot.attention_items == []
    await plugin.stop()
