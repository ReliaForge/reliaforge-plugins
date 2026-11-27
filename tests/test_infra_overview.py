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
        assert body["topology"] == []
        assert body["kubernetes"] == {
            "nodes_ready": 0,
            "nodes_total": 0,
            "pods_running": 0,
            "pods_total": 0,
            "warning_events": 0,
        }
        assert body["alerts"] == {"firing": 0, "silenced": 0}
        assert body["argocd"] == {"total": 0, "synced": 0, "healthy": 0}
        assert body["recent_audit"] == []
        assert body["catalog"][0]["status"] == "unknown"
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
                            "k8s_node": "node-01",
                        },
                        {
                            "vmid": 103,
                            "kind": "lxc",
                            "name": "dns-01",
                            "status": "running",
                            "k8s_node": None,
                        },
                    ],
                }
            ]
            assert body["kubernetes"] == {
                "nodes_ready": 1,
                "nodes_total": 1,
                "pods_running": 40,
                "pods_total": 42,
                "warning_events": 2,
            }
            assert body["alerts"] == {"firing": 1, "silenced": 2}
            assert body["argocd"] == {"total": 2, "synced": 1, "healthy": 1}
            assert len(body["recent_audit"]) == 1
            assert body["recent_audit"][0]["action_id"] == "rollout_restart"
            assert body["catalog"][0]["status"] == "healthy"
            assert body["catalog"][0]["summary"] == "2/2 Ready"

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
    shutil.copytree(PLUGINS_ROOT / "infra_overview", isolated_root / "infra_overview")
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
