"""Tests for the gitops_argocd plugin loaded through PluginManager/PluginLoader."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.config import AppSettings
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.plugins.contract import PluginManifest
from reliaforge.plugins.settings import load_plugin_settings
from reliaforge.services import ServiceContainer

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput
from reliaforge_plugins.plugins.gitops_argocd.plugin import Plugin as ArgoPlugin
from reliaforge_plugins.plugins.gitops_argocd.service import ArgoCdServiceError
from reliaforge_plugins.plugins.gitops_argocd.settings import GitOpsArgoCdSettings

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _write_stub_ops_audit(root: Path) -> Path:
    plugin_dir = root / "ops_audit"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "ops_audit",
                "name": "Stub Ops Audit",
                "version": "1.0.0",
                "description": "In-memory audit recorder stub for isolated tests.",
                "api_version": "v1",
                "entrypoint": "plugin:Plugin",
                "dependencies": [],
                "capabilities": ["ops_audit.recorder"],
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "plugin.py").write_text(
        """from __future__ import annotations
from datetime import UTC, datetime
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth
from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput

class _MemoryRecorder:
    def __init__(self) -> None:
        self.entries: list[AuditEntryView] = []

    async def record(self, entry: AuditRecordInput) -> AuditEntryView:
        view = AuditEntryView(
            id=f"aud-{len(self.entries) + 1:04d}",
            timestamp=datetime.now(UTC),
            plugin_id=entry.plugin_id,
            actor=entry.actor,
            action=entry.action,
            target=entry.target,
            risk=entry.risk,
            outcome=entry.outcome,
            reason=entry.reason,
            metadata=entry.metadata,
        )
        self.entries.append(view)
        return view

    async def query(
        self,
        *,
        plugin_id: str | None = None,
        actor: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEntryView]:
        return list(reversed(self.entries))[offset : offset + limit]

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        self.recorder = _MemoryRecorder()
        assert self.context is not None
        self.context.register_service("ops_audit.recorder", self.recorder)

    async def _on_start(self) -> None:
        return None

    async def _on_stop(self) -> None:
        return None

    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY, details={"persistent": False})
""",
        encoding="utf-8",
    )
    return root


def _sample_argo_app(
    name: str,
    *,
    sync_status: str = "Synced",
    health_status: str = "Healthy",
    meta_namespace: str = "argocd",
) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": meta_namespace},
        "spec": {
            "project": "platform",
            "destination": {"namespace": name},
            "syncPolicy": {"automated": {"selfHeal": True, "prune": False}},
        },
        "status": {
            "sync": {"status": sync_status, "revision": "abc123456789"},
            "health": {"status": health_status},
            "resources": [
                {
                    "kind": "Deployment",
                    "namespace": name,
                    "name": f"{name}-api",
                    "status": "Synced" if sync_status == "Synced" else "OutOfSync",
                    "health": {"status": health_status},
                },
                {
                    "kind": "ConfigMap",
                    "namespace": name,
                    "name": f"{name}-hook",
                    "status": "Unknown",
                    "health": {"status": "Healthy"},
                },
            ],
        },
    }


def _mock_client_factory(handler: Any) -> Any:
    def _factory(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=httpx.MockTransport(handler),
        )

    return _factory


def test_gitops_argocd_settings_validation() -> None:
    with pytest.raises(ValidationError):
        GitOpsArgoCdSettings(argocd_url="ftp://argo.example.com")
    with pytest.raises(ValidationError):
        GitOpsArgoCdSettings(allowed_action_apps=["*"])
    with pytest.raises(ValidationError):
        GitOpsArgoCdSettings(allowed_action_apps=["  "])
    clean = GitOpsArgoCdSettings(argocd_url=" ", ca_bundle_path=" ", allowed_action_apps=[" app1 "])
    assert clean.argocd_url is None
    assert clean.ca_bundle_path is None
    assert clean.allowed_action_apps == ["app1"]


def test_gitops_argocd_unconfigured_starts_degraded_without_leaking_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", raising=False)
    monkeypatch.delenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", raising=False)
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["gitops_argocd"],
    )
    with TestClient(create_app(settings)) as client:
        view = client.get("/api/v1/plugins/gitops_argocd").json()
        assert view["state"] == "running"
        assert view["health"] == {"status": "degraded", "details": {"configured": False}}

        apps = client.get("/api/v1/plugins/gitops_argocd/applications")
        assert apps.status_code == 200
        assert apps.json() == {
            "configured": False,
            "read_only": True,
            "argocd_web_url": "",
            "applications": [],
        }
        detail = client.get("/api/v1/plugins/gitops_argocd/applications/monitoring")
        assert detail.status_code == 503


async def test_gitops_argocd_read_endpoints_health_poll_and_capability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "true")

    upstream_status = {"code": 200, "malformed": False}

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer example-token-placeholder"
        if upstream_status["malformed"]:
            return httpx.Response(200, text="<html>proxy login</html>")
        if upstream_status["code"] >= 300:
            return httpx.Response(upstream_status["code"], json={"message": "upstream down"})
        if request.url.path == "/api/v1/applications":
            return httpx.Response(
                200,
                json={
                    "items": [
                        _sample_argo_app(
                            "monitoring",
                            sync_status="Synced",
                            health_status="Healthy",
                        ),
                        _sample_argo_app(
                            "finance",
                            sync_status="OutOfSync",
                            health_status="Degraded",
                        ),
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/monitoring":
            return httpx.Response(200, json=_sample_argo_app("monitoring"))
        return httpx.Response(404, json={"error": "not found"})

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["gitops_argocd"],
    )
    factory = _mock_client_factory(handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        app = create_app(settings)
        with TestClient(app) as client:
            apps_res = client.get("/api/v1/plugins/gitops_argocd/applications")
            assert apps_res.status_code == 200
            body = apps_res.json()
            assert body["configured"] is True
            assert body["read_only"] is True
            assert body["argocd_web_url"] == "https://argo.example.com"
            assert len(body["applications"]) == 2
            assert body["applications"][0]["allowed_actions"] == []
            assert body["applications"][0]["out_of_sync_count"] == 0
            assert body["applications"][1]["out_of_sync_count"] == 1

            detail_res = client.get("/api/v1/plugins/gitops_argocd/applications/monitoring")
            assert detail_res.status_code == 200
            assert detail_res.json()["resources"][0]["kind"] == "Deployment"

            missing_res = client.get("/api/v1/plugins/gitops_argocd/applications/missing")
            assert missing_res.status_code == 404
            bad_name_res = client.get("/api/v1/plugins/gitops_argocd/applications/bad!name")
            assert bad_name_res.status_code == 400

            preview_denied = client.post(
                "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/preview",
                json={"action": "sync"},
            )
            assert preview_denied.status_code == 403

            plugin = app.state.plugin_manager._records["gitops_argocd"].instance
            assert plugin is not None and plugin.service is not None
            summary = await plugin.service.get_summary()
            assert summary == {"configured": True, "total": 2, "synced": 1, "healthy": 1}

            upstream_status["code"] = 500
            assert await plugin.service.poll_health_once() is False
            upstream_status["code"] = 200
            upstream_status["malformed"] = True
            assert await plugin.service.poll_health_once() is False
            health = plugin.health()
            assert health.status.value == "degraded"
            serialized = json.dumps(health.model_dump(mode="json"))
            assert "argo.example.com" not in serialized
            assert "example-token-placeholder" not in serialized


def test_gitops_argocd_fail_closed_audit_and_guarded_actions_with_prune_false(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "false")
    monkeypatch.setenv(
        "RELIAFORGE_GITOPS_ARGOCD_ALLOWED_ACTION_APPS",
        '["monitoring", "foreign-ns-app"]',
    )

    seen_calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(
                200,
                json={
                    "items": [
                        _sample_argo_app("monitoring"),
                        _sample_argo_app("foreign-ns-app", meta_namespace="team-b"),
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/monitoring":
            seen_calls.append((request.method, str(request.url), None))
            return httpx.Response(200, json=_sample_argo_app("monitoring"))
        if request.url.path == "/api/v1/applications/foreign-ns-app":
            return httpx.Response(
                200,
                json=_sample_argo_app("foreign-ns-app", meta_namespace="team-b"),
            )
        if request.url.path == "/api/v1/applications/monitoring/sync":
            payload = json.loads(request.content.decode("utf-8"))
            seen_calls.append((request.method, str(request.url), payload))
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    factory = _mock_client_factory(handler)

    # 1) Without ops_audit -> fail closed HTTP 503 audit_unavailable
    no_audit_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["gitops_argocd"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        with TestClient(create_app(no_audit_settings)) as client:
            res = client.post(
                "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/preview",
                json={"action": "sync"},
            )
            assert res.status_code == 503
            assert res.json()["detail"] == "audit_unavailable"

    # 2) With ops_audit -> allowlist, IntentStore binding, prune=False, and audit
    stub_root = _write_stub_ops_audit(tmp_path)
    dev_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=f"{PLUGINS_ROOT}{os.pathsep}{stub_root}",
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "gitops_argocd"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        app = create_app(dev_settings)
        with TestClient(app) as client:
            apps_by_name = {
                a["name"]: a
                for a in client.get("/api/v1/plugins/gitops_argocd/applications").json()[
                    "applications"
                ]
            }
            assert apps_by_name["monitoring"]["allowed_actions"] == [
                "refresh",
                "hard_refresh",
                "sync",
            ]
            assert apps_by_name["foreign-ns-app"]["allowed_actions"] == []

            cross_ns_preview = client.post(
                "/api/v1/plugins/gitops_argocd/applications/foreign-ns-app/actions/preview",
                json={"action": "sync"},
            )
            assert cross_ns_preview.status_code == 403

            disallowed = client.post(
                "/api/v1/plugins/gitops_argocd/applications/other-app/actions/preview",
                json={"action": "sync"},
            )
            assert disallowed.status_code == 403

            for action in ("refresh", "hard_refresh", "sync"):
                preview = client.post(
                    "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/preview",
                    json={"action": action},
                )
                assert preview.status_code == 200
                token = preview.json()["token"]

                mismatch = client.post(
                    "/api/v1/plugins/gitops_argocd/applications/other-app/actions/execute",
                    json={"token": token},
                )
                assert mismatch.status_code == 403

                executed = client.post(
                    "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/execute",
                    json={"token": token},
                )
                assert executed.status_code == 200
                exec_body = executed.json()
                assert exec_body["status"] == "succeeded"
                assert exec_body["action_id"] == action
                assert exec_body["audit_id"].startswith("aud-")
                assert exec_body["details"] == {"prune": False}
                if action == "sync":
                    assert "submitted asynchronously" in exec_body["message"]

                replay = client.post(
                    "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/execute",
                    json={"token": token},
                )
                assert replay.status_code == 404

            sync_calls = [c for c in seen_calls if c[0] == "POST"]
            assert len(sync_calls) == 1
            assert sync_calls[0][2] == {"prune": False, "dryRun": False}

            preview_before_stop = client.post(
                "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/preview",
                json={"action": "sync"},
            )
            assert preview_before_stop.status_code == 200
            token_before_stop = preview_before_stop.json()["token"]
            assert client.post("/api/v1/plugins/ops_audit/stop").status_code == 200
            fail_closed = client.post(
                "/api/v1/plugins/gitops_argocd/applications/monitoring/actions/execute",
                json={"token": token_before_stop},
            )
            assert fail_closed.status_code == 503
            assert fail_closed.json()["detail"] == "audit_unavailable"


async def test_gitops_argocd_actor_mismatch_and_upstream_failure_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "false")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ALLOWED_ACTION_APPS", '["monitoring"]')

    async def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications/monitoring/sync":
            return httpx.Response(302, headers={"Location": "https://argo.example.com/login"})
        if request.url.path == "/api/v1/applications/monitoring":
            return httpx.Response(200, json=_sample_argo_app("monitoring"))
        return httpx.Response(200, json={"items": []})

    class _FakeRecorder:
        def __init__(self) -> None:
            self.entries: list[AuditEntryView] = []

        async def record(self, entry: AuditRecordInput) -> AuditEntryView:
            view = AuditEntryView(
                id=f"aud-{len(self.entries) + 1}",
                timestamp=datetime.now(UTC),
                plugin_id=entry.plugin_id,
                actor=entry.actor,
                action=entry.action,
                target=entry.target,
                risk=entry.risk,
                outcome=entry.outcome,
                reason=entry.reason,
                metadata=entry.metadata,
            )
            self.entries.append(view)
            return view

        async def query(self, **_: Any) -> list[AuditEntryView]:
            return self.entries

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "gitops_argocd" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = ArgoPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()
    recorder = _FakeRecorder()
    services.register("ops_audit.recorder", "ops_audit", recorder)
    ctx = PluginContext(
        "gitops_argocd",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(GitOpsArgoCdSettings, "gitops_argocd"),
        dependencies=("ops_audit",),
    )
    factory = _mock_client_factory(failing_handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        assert await plugin.initialize(ctx) is True
        assert await plugin.start() is True
        assert plugin.service is not None

        preview = await plugin.service.preview_action(
            name="monitoring",
            action="sync",
            actor="alice@example.com",
            plugin=plugin,
        )
        with pytest.raises(ArgoCdServiceError) as mismatch:
            await plugin.service.execute_action(
                name="monitoring",
                token=preview.token,
                actor="bob@example.com",
                plugin=plugin,
            )
        assert mismatch.value.status_code == 403

        preview2 = await plugin.service.preview_action(
            name="monitoring",
            action="sync",
            actor="alice@example.com",
            plugin=plugin,
        )
        failed_exec = await plugin.service.execute_action(
            name="monitoring",
            token=preview2.token,
            actor="alice@example.com",
            plugin=plugin,
        )
        assert failed_exec.status == "failed"
        assert recorder.entries[-1].outcome == "failed"
        await plugin.stop()
