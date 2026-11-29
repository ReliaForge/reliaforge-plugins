"""Tests for the gitops_argocd plugin loaded through PluginManager/PluginLoader."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.auth import ManagementPrincipal, current_principal
from reliaforge.config import AppSettings
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.plugins.contract import PluginManifest
from reliaforge.plugins.settings import load_plugin_settings
from reliaforge.services import ServiceContainer

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput
from reliaforge_plugins._shared.guards import RoleName
from reliaforge_plugins.plugins.gitops_argocd.plugin import Plugin as ArgoPlugin
from reliaforge_plugins.plugins.gitops_argocd.router import create_router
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

    # 2) With real ops_audit -> allowlist, IntentStore binding, prune=False, and audit
    _ = tmp_path
    dev_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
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


def _manual_argo_app(
    name: str,
    *,
    meta_namespace: str = "argocd",
    sync_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": meta_namespace},
        "spec": {
            "project": "platform",
            "destination": {"namespace": name},
            "syncPolicy": {} if sync_policy is None else sync_policy,
        },
        "status": {
            "sync": {"status": "OutOfSync", "revision": "rev-3333"},
            "health": {"status": "Healthy"},
            "resources": [
                {
                    "kind": "Deployment",
                    "namespace": name,
                    "name": f"{name}-api",
                    "status": "OutOfSync",
                    "health": {"status": "Healthy"},
                }
            ],
            "history": [
                {
                    "id": 1,
                    "revision": "rev-1111",
                    "deployedAt": "2026-01-01T00:00:00Z",
                    "deployStartedAt": "2025-12-31T23:59:30Z",
                    "source": {"repoURL": "https://github.com/example/platform.git"},
                    "initiatedBy": {"username": "alice@example.com"},
                },
                {
                    "id": 3,
                    "revision": "rev-3333",
                    "deployedAt": "2026-01-03T00:00:00Z",
                    "source": {"repoURL": "https://github.com/example/platform.git"},
                    "initiatedBy": {"automated": True},
                },
                {
                    "id": 2,
                    "revision": "rev-2222",
                    "deployedAt": "2026-01-02T00:00:00Z",
                    "source": {"repoURL": "https://github.com/example/platform.git"},
                    "initiatedBy": {"username": "bob@example.com"},
                },
            ],
        },
    }


def test_gitops_argocd_rbac_guards_viewer_operator_admin_and_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "false")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ALLOWED_ACTION_APPS", '["manual-app"]')

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(200, json={"items": [_manual_argo_app("manual-app")]})
        if request.url.path == "/api/v1/applications/manual-app":
            return httpx.Response(200, json=_manual_argo_app("manual-app"))
        if request.url.path == "/api/v1/applications/manual-app/managed-resources":
            return httpx.Response(200, json={"items": []})
        if request.url.path == "/api/v1/applications/manual-app/sync":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "gitops_argocd"],
    )
    factory = _mock_client_factory(handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        app = create_app(settings)
        with TestClient(app) as client:
            app.dependency_overrides[current_principal] = lambda: SimpleNamespace(
                identity="viewer@example.com",
                source="proxy",
                role="viewer",
            )
            try:
                assert client.get("/api/v1/plugins/gitops_argocd/applications").status_code == 200
                assert (
                    client.get("/api/v1/plugins/gitops_argocd/applications/manual-app").status_code
                    == 200
                )
                assert (
                    client.get(
                        "/api/v1/plugins/gitops_argocd/applications/manual-app/diff"
                    ).status_code
                    == 200
                )
                assert (
                    client.post(
                        "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                        json={"action": "sync"},
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/execute",
                        json={"token": "x" * 24},
                    ).status_code
                    == 403
                )

                for principal in (
                    SimpleNamespace(
                        identity="op@example.com",
                        source="proxy",
                        role="operator",
                    ),
                    SimpleNamespace(
                        identity="admin@example.com",
                        source="proxy",
                        role="admin",
                    ),
                    ManagementPrincipal(identity="legacy@example.com", source="proxy"),
                ):
                    app.dependency_overrides[current_principal] = lambda p=principal: p
                    prev = client.post(
                        "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                        json={"action": "sync"},
                    )
                    assert prev.status_code == 200
                    exec_res = client.post(
                        "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/execute",
                        json={"token": prev.json()["token"]},
                    )
                    assert exec_res.status_code == 200
                    assert exec_res.json()["status"] == "succeeded"
            finally:
                app.dependency_overrides.pop(current_principal, None)


class _RolePrincipal(ManagementPrincipal):
    role: RoleName = "admin"


def _build_role_middleware(app: FastAPI) -> Any:
    async def middleware(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", ()))
            role = headers.get(b"x-test-role", b"").decode()
            state = scope.setdefault("state", {})
            if role == "legacy":
                state["management_principal"] = ManagementPrincipal(
                    identity="legacy@example.com",
                    source="proxy",
                )
            elif role:
                state["management_principal"] = _RolePrincipal(
                    identity=f"{role}@example.com",
                    source="proxy",
                    role=cast(RoleName, role),
                )
        await app(scope, receive, send)

    return middleware


async def test_gitops_argocd_require_operator_middleware_rbac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "false")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ALLOWED_ACTION_APPS", '["manual-app"]')

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications/manual-app":
            return httpx.Response(200, json=_manual_argo_app("manual-app"))
        if request.url.path == "/api/v1/applications/manual-app/sync":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(200, json={"items": []})

    manifest = PluginManifest.model_validate(
        json.loads((PLUGINS_ROOT / "gitops_argocd" / "manifest.json").read_text(encoding="utf-8"))
    )
    plugin = ArgoPlugin(manifest)
    plugin.mark_validated()
    services = ServiceContainer()

    class _StubRecorder:
        async def record(self, entry: AuditRecordInput) -> AuditEntryView:
            return AuditEntryView(
                id="aud-1",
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

        async def query(self, **_: Any) -> list[AuditEntryView]:
            return []

    services.register("ops_audit.recorder", "ops_audit", _StubRecorder())
    ctx = PluginContext(
        "gitops_argocd",
        services,
        EventBus(1.0),
        manifest.capabilities,
        load_plugin_settings(GitOpsArgoCdSettings, "gitops_argocd"),
        dependencies=("ops_audit",),
    )
    factory = _mock_client_factory(handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        assert await plugin.initialize(ctx) is True
        assert await plugin.start() is True
        raw_app = FastAPI()
        raw_app.include_router(create_router(plugin))

        with TestClient(_build_role_middleware(raw_app)) as client:
            assert (
                client.post(
                    "/applications/manual-app/actions/preview",
                    headers={"x-test-role": "viewer"},
                    json={"action": "sync"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/applications/manual-app/actions/execute",
                    headers={"x-test-role": "viewer"},
                    json={"token": "x" * 24},
                ).status_code
                == 403
            )
            for role in ("operator", "admin", "legacy"):
                prev = client.post(
                    "/applications/manual-app/actions/preview",
                    headers={"x-test-role": role},
                    json={"action": "sync"},
                )
                assert prev.status_code == 200
                exec_res = client.post(
                    "/applications/manual-app/actions/execute",
                    headers={"x-test-role": role},
                    json={"token": prev.json()["token"]},
                )
                assert exec_res.status_code == 200
        await plugin.stop()


def test_gitops_argocd_manifest_diff_redaction_and_empty_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "true")

    live_deploy = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "monitoring-api",
            "managedFields": [{"manager": "argocd", "operation": "Apply"}],
        },
        "spec": {"replicas": 1},
    }
    desired_deploy = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "monitoring-api"},
        "spec": {"replicas": 3},
    }
    live_secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "db-creds",
            "managedFields": [{"manager": "kubectl"}],
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    {"data": {"pass": "example-last-applied-secret"}}
                )
            },
        },
        "data": {"pass": "example-live-secret-val", "same_key": "example-unchanged-secret"},
        "stringData": {"api_key": "example-live-string-secret"},
    }
    desired_secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "db-creds"},
        "data": {"pass": "example-desired-secret-val", "same_key": "example-unchanged-secret"},
        "stringData": {"api_key": "example-desired-string-secret"},
    }
    unchanged_secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "unchanged-secret",
            "managedFields": [{"manager": "argocd"}],
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    {"data": {"k": "example-same-secret"}}
                )
            },
        },
        "data": {"k": "example-same-secret"},
    }
    unchanged_cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app-config", "managedFields": [{"manager": "argocd"}]},
        "data": {"mode": "prod"},
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(200, json={"items": [_sample_argo_app("monitoring")]})
        if request.url.path == "/api/v1/applications/monitoring":
            assert request.url.params.get("appNamespace") == "argocd"
            return httpx.Response(200, json=_sample_argo_app("monitoring"))
        if request.url.path == "/api/v1/applications/monitoring/managed-resources":
            assert request.url.params.get("appNamespace") == "argocd"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "group": "apps",
                            "kind": "Deployment",
                            "namespace": "monitoring",
                            "name": "monitoring-api",
                            "status": "OutOfSync",
                            "liveState": json.dumps(live_deploy),
                            "targetState": json.dumps(desired_deploy),
                        },
                        {
                            "group": "",
                            "kind": "Secret",
                            "namespace": "monitoring",
                            "name": "db-creds",
                            "liveState": json.dumps(live_secret),
                            "targetState": json.dumps(desired_secret),
                        },
                        {
                            "group": "",
                            "kind": "Secret",
                            "namespace": "monitoring",
                            "name": "unchanged-secret",
                            "liveState": json.dumps(unchanged_secret),
                            "targetState": json.dumps(
                                {
                                    "apiVersion": "v1",
                                    "kind": "Secret",
                                    "metadata": {"name": "unchanged-secret"},
                                    "data": {"k": "example-same-secret"},
                                }
                            ),
                        },
                        {
                            "group": "",
                            "kind": "ConfigMap",
                            "namespace": "monitoring",
                            "name": "app-config",
                            "normalizedLiveState": json.dumps(unchanged_cm),
                            "predictedLiveState": json.dumps(
                                {
                                    "apiVersion": "v1",
                                    "kind": "ConfigMap",
                                    "metadata": {"name": "app-config"},
                                    "data": {"mode": "prod"},
                                }
                            ),
                        },
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/synced-app":
            return httpx.Response(200, json=_sample_argo_app("synced-app"))
        if request.url.path == "/api/v1/applications/synced-app/managed-resources":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "kind": "ConfigMap",
                            "namespace": "synced-app",
                            "name": "cm",
                            "liveState": json.dumps(unchanged_cm),
                            "targetState": json.dumps(unchanged_cm),
                        }
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/foreign-ns-app":
            return httpx.Response(
                200,
                json=_sample_argo_app("foreign-ns-app", meta_namespace="team-b"),
            )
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
            diff_res = client.get("/api/v1/plugins/gitops_argocd/applications/monitoring/diff")
            assert diff_res.status_code == 200
            body = diff_res.json()
            assert body["name"] == "monitoring"
            assert body["has_diff"] is True
            assert body["total_resources"] == 4
            assert body["changed_resources"] == 2
            assert len(body["diffs"]) == 2

            deploy_diff = body["diffs"][0]
            assert deploy_diff["kind"] == "Deployment"
            assert deploy_diff["group"] == "apps"
            assert deploy_diff["status"] == "OutOfSync"
            assert deploy_diff["redacted"] is False
            assert "managedFields" not in deploy_diff["unified_diff"]
            assert "-  replicas: 1" in deploy_diff["unified_diff"]
            assert "+  replicas: 3" in deploy_diff["unified_diff"]

            secret_diff = body["diffs"][1]
            assert secret_diff["kind"] == "Secret"
            assert secret_diff["redacted"] is True
            assert "<redacted" in secret_diff["unified_diff"]
            serialized = json.dumps(body)
            for leaked_value in (
                "example-last-applied-secret",
                "example-live-secret-val",
                "example-desired-secret-val",
                "example-unchanged-secret",
                "example-live-string-secret",
                "example-desired-string-secret",
                "example-same-secret",
            ):
                assert leaked_value not in serialized

            synced_res = client.get("/api/v1/plugins/gitops_argocd/applications/synced-app/diff")
            assert synced_res.status_code == 200
            assert synced_res.json() == {
                "name": "synced-app",
                "has_diff": False,
                "total_resources": 1,
                "changed_resources": 0,
                "diffs": [],
            }

            missing = client.get("/api/v1/plugins/gitops_argocd/applications/missing/diff")
            assert missing.status_code == 404
            foreign = client.get("/api/v1/plugins/gitops_argocd/applications/foreign-ns-app/diff")
            assert foreign.status_code == 403
            invalid = client.get("/api/v1/plugins/gitops_argocd/applications/bad!name/diff")
            assert invalid.status_code == 400


def test_gitops_argocd_prefers_normalized_states_and_handles_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "true")

    synced_deploy_norm = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "reliaforge"},
        "spec": {"replicas": 2},
    }
    synced_deploy_raw_live = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "reliaforge",
            "uid": "00000000-0000-0000-0000-000000000001",
            "resourceVersion": "481209",
            "managedFields": [{"manager": "argocd-controller", "operation": "Apply"}],
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(synced_deploy_norm)
            },
        },
        "spec": {"replicas": 2},
        "status": {"availableReplicas": 2, "readyReplicas": 2},
    }

    synced_secret_norm = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "tls-cert", "namespace": "reliaforge"},
        "data": {"tls.crt": "example-unchanged-cert"},
    }
    synced_secret_raw_live = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "tls-cert",
            "namespace": "reliaforge",
            "uid": "00000000-0000-0000-0000-000000000002",
            "resourceVersion": "481210",
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(synced_secret_norm)
            },
        },
        "data": {"tls.crt": "example-unchanged-cert"},
    }

    drifted_deploy_norm_live = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "worker", "namespace": "reliaforge"},
        "spec": {"replicas": 1},
    }
    drifted_deploy_norm_desired = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "worker", "namespace": "reliaforge"},
        "spec": {"replicas": 3},
    }
    drifted_deploy_raw_live = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "worker",
            "namespace": "reliaforge",
            "uid": "00000000-0000-0000-0000-000000000003",
            "resourceVersion": "481211",
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    drifted_deploy_norm_live
                )
            },
        },
        "spec": {"replicas": 1},
        "status": {"availableReplicas": 1},
    }

    drifted_secret_norm_live = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "app-creds", "namespace": "reliaforge"},
        "data": {"token": "example-live-secret-token", "same": "example-same-secret"},
    }
    drifted_secret_norm_desired = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "app-creds", "namespace": "reliaforge"},
        "data": {"token": "example-desired-secret-token", "same": "example-same-secret"},
    }
    drifted_secret_raw_live = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "app-creds",
            "namespace": "reliaforge",
            "uid": "00000000-0000-0000-0000-000000000004",
            "resourceVersion": "481212",
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    {
                        "apiVersion": "v1",
                        "kind": "Secret",
                        "metadata": {"name": "app-creds", "namespace": "reliaforge"},
                        "data": {"token": "example-last-applied-secret-token"},
                    }
                )
            },
        },
        "data": {"token": "example-live-secret-token", "same": "example-same-secret"},
    }

    git_only_cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "new-config", "namespace": "reliaforge"},
        "data": {"feature": "enabled"},
    }
    git_only_secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "new-secret",
            "namespace": "reliaforge",
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": json.dumps(
                    {"data": {"api_key": "example-git-only-last-applied"}}
                )
            },
        },
        "data": {"api_key": "example-git-only-secret"},
    }
    cluster_only_cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "orphaned-config", "namespace": "reliaforge"},
        "data": {"legacy": "true"},
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(
                200,
                json={
                    "items": [
                        _sample_argo_app("reliaforge-synced"),
                        _sample_argo_app("reliaforge-drifted", sync_status="OutOfSync"),
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/reliaforge-synced":
            return httpx.Response(200, json=_sample_argo_app("reliaforge-synced"))
        if request.url.path == "/api/v1/applications/reliaforge-synced/managed-resources":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "group": "apps",
                            "kind": "Deployment",
                            "namespace": "reliaforge",
                            "name": "web",
                            "liveState": json.dumps(synced_deploy_raw_live),
                            "targetState": json.dumps(synced_deploy_norm),
                            "normalizedLiveState": json.dumps(synced_deploy_norm),
                            "predictedLiveState": json.dumps(synced_deploy_norm),
                        },
                        {
                            "group": "",
                            "kind": "Secret",
                            "namespace": "reliaforge",
                            "name": "tls-cert",
                            "liveState": json.dumps(synced_secret_raw_live),
                            "targetState": json.dumps(synced_secret_norm),
                            "normalizedLiveState": json.dumps(synced_secret_norm),
                            "predictedLiveState": json.dumps(synced_secret_norm),
                        },
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/reliaforge-drifted":
            return httpx.Response(
                200, json=_sample_argo_app("reliaforge-drifted", sync_status="OutOfSync")
            )
        if request.url.path == "/api/v1/applications/reliaforge-drifted/managed-resources":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "group": "apps",
                            "kind": "Deployment",
                            "namespace": "reliaforge",
                            "name": "web",
                            "liveState": json.dumps(synced_deploy_raw_live),
                            "targetState": json.dumps(synced_deploy_norm),
                            "normalizedLiveState": json.dumps(synced_deploy_norm),
                            "predictedLiveState": json.dumps(synced_deploy_norm),
                        },
                        {
                            "group": "apps",
                            "kind": "Deployment",
                            "namespace": "reliaforge",
                            "name": "worker",
                            "status": "OutOfSync",
                            "liveState": json.dumps(drifted_deploy_raw_live),
                            "targetState": json.dumps(drifted_deploy_norm_desired),
                            "normalizedLiveState": json.dumps(drifted_deploy_norm_live),
                            "predictedLiveState": json.dumps(drifted_deploy_norm_desired),
                        },
                        {
                            "group": "",
                            "kind": "Secret",
                            "namespace": "reliaforge",
                            "name": "app-creds",
                            "status": "OutOfSync",
                            "liveState": json.dumps(drifted_secret_raw_live),
                            "targetState": json.dumps(drifted_secret_norm_desired),
                            "normalizedLiveState": json.dumps(drifted_secret_norm_live),
                            "predictedLiveState": json.dumps(drifted_secret_norm_desired),
                        },
                        {
                            "group": "",
                            "kind": "ConfigMap",
                            "namespace": "reliaforge",
                            "name": "new-config",
                            "status": "OutOfSync",
                            "liveState": "null",
                            "targetState": json.dumps(git_only_cm),
                            "normalizedLiveState": "null",
                            "predictedLiveState": json.dumps(git_only_cm),
                        },
                        {
                            "group": "",
                            "kind": "Secret",
                            "namespace": "reliaforge",
                            "name": "new-secret",
                            "status": "OutOfSync",
                            "liveState": "",
                            "targetState": json.dumps(git_only_secret),
                            "normalizedLiveState": "null",
                            "predictedLiveState": "null",
                        },
                        {
                            "group": "",
                            "kind": "ConfigMap",
                            "namespace": "reliaforge",
                            "name": "orphaned-config",
                            "status": "OutOfSync",
                            "liveState": json.dumps(cluster_only_cm),
                            "targetState": "null",
                            "normalizedLiveState": json.dumps(cluster_only_cm),
                            "predictedLiveState": "null",
                        },
                    ]
                },
            )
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
        with TestClient(create_app(settings)) as client:
            synced_res = client.get(
                "/api/v1/plugins/gitops_argocd/applications/reliaforge-synced/diff"
            )
            assert synced_res.status_code == 200
            assert synced_res.json() == {
                "name": "reliaforge-synced",
                "has_diff": False,
                "total_resources": 2,
                "changed_resources": 0,
                "diffs": [],
            }

            drifted_res = client.get(
                "/api/v1/plugins/gitops_argocd/applications/reliaforge-drifted/diff"
            )
            assert drifted_res.status_code == 200
            body = drifted_res.json()
            assert body["has_diff"] is True
            assert body["total_resources"] == 6
            assert body["changed_resources"] == 5
            assert [d["name"] for d in body["diffs"]] == [
                "worker",
                "app-creds",
                "new-config",
                "new-secret",
                "orphaned-config",
            ]

            worker_diff = body["diffs"][0]["unified_diff"]
            assert "-  replicas: 1" in worker_diff
            assert "+  replicas: 3" in worker_diff
            for noise in (
                "resourceVersion",
                "last-applied-configuration",
                "availableReplicas",
                "uid",
            ):
                assert noise not in worker_diff

            secret_entry = body["diffs"][1]
            assert secret_entry["redacted"] is True
            assert "<redacted (live)>" in secret_entry["unified_diff"]
            assert "<redacted (desired)>" in secret_entry["unified_diff"]
            assert "resourceVersion" not in secret_entry["unified_diff"]

            git_only_diff = body["diffs"][2]["unified_diff"]
            assert "+  feature: enabled" in git_only_diff
            assert not any(
                line.startswith("-") and not line.startswith("---")
                for line in git_only_diff.splitlines()
            )

            git_only_secret_entry = body["diffs"][3]
            assert git_only_secret_entry["redacted"] is True
            assert "+  api_key: <redacted>" in git_only_secret_entry["unified_diff"]
            assert "last-applied-configuration" not in git_only_secret_entry["unified_diff"]

            cluster_only_diff = body["diffs"][4]["unified_diff"]
            assert (
                "-  legacy: 'true'" in cluster_only_diff or '-  legacy: "true"' in cluster_only_diff
            )
            assert not any(
                line.startswith("+") and not line.startswith("+++")
                for line in cluster_only_diff.splitlines()
            )

            serialized = json.dumps(body)
            for leaked in (
                "example-unchanged-cert",
                "example-live-secret-token",
                "example-desired-secret-token",
                "example-same-secret",
                "example-last-applied-secret-token",
                "example-git-only-secret",
                "example-git-only-last-applied",
            ):
                assert leaked not in serialized


def test_gitops_argocd_history_and_guarded_rollback_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "false")
    monkeypatch.setenv(
        "RELIAFORGE_GITOPS_ARGOCD_ALLOWED_ACTION_APPS",
        '["manual-app", "auto-only-app", "selfheal-app", "flip-app"]',
    )

    flip_state = {"auto_sync": False}
    rollback_calls: list[tuple[str, dict[str, Any]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(
                200,
                json={
                    "items": [
                        _manual_argo_app("manual-app"),
                        _manual_argo_app("auto-only-app", sync_policy={"automated": {}}),
                        _manual_argo_app(
                            "selfheal-app",
                            sync_policy={"automated": {"selfHeal": True}},
                        ),
                    ]
                },
            )
        if request.url.path == "/api/v1/applications/manual-app":
            return httpx.Response(200, json=_manual_argo_app("manual-app"))
        if request.url.path == "/api/v1/applications/auto-only-app":
            return httpx.Response(
                200,
                json=_manual_argo_app("auto-only-app", sync_policy={"automated": {}}),
            )
        if request.url.path == "/api/v1/applications/selfheal-app":
            return httpx.Response(
                200,
                json=_manual_argo_app(
                    "selfheal-app",
                    sync_policy={"automated": {"selfHeal": True}},
                ),
            )
        if request.url.path == "/api/v1/applications/flip-app":
            policy: dict[str, Any] = {"automated": {}} if flip_state["auto_sync"] else {}
            return httpx.Response(200, json=_manual_argo_app("flip-app", sync_policy=policy))
        if request.url.path == "/api/v1/applications/manual-app/rollback":
            assert request.url.params.get("appNamespace") == "argocd"
            payload = json.loads(request.content.decode("utf-8"))
            rollback_calls.append((request.url.path, payload))
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "gitops_argocd"],
    )
    factory = _mock_client_factory(handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        app = create_app(settings)
        with TestClient(app) as client:
            inventory = {
                a["name"]: a
                for a in client.get("/api/v1/plugins/gitops_argocd/applications").json()[
                    "applications"
                ]
            }
            assert inventory["manual-app"]["allowed_actions"] == [
                "refresh",
                "hard_refresh",
                "sync",
                "rollback",
            ]
            assert inventory["auto-only-app"]["allowed_actions"] == [
                "refresh",
                "hard_refresh",
                "sync",
            ]
            assert inventory["selfheal-app"]["allowed_actions"] == [
                "refresh",
                "hard_refresh",
                "sync",
            ]

            detail = client.get("/api/v1/plugins/gitops_argocd/applications/manual-app").json()
            assert detail["auto_sync"] is False
            assert detail["rollback_blocked_reason"] is None
            assert [h["id"] for h in detail["history"]] == [3, 2, 1]
            assert detail["history"][0]["initiated_by"] == "automated"
            assert detail["history"][1]["initiated_by"] == "bob@example.com"
            assert detail["history"][2]["deploy_started_at"] == "2025-12-31T23:59:30Z"
            assert detail["history"][2]["source_repo"] == "https://github.com/example/platform.git"

            auto_detail = client.get(
                "/api/v1/plugins/gitops_argocd/applications/auto-only-app"
            ).json()
            assert auto_detail["auto_sync"] is True
            assert auto_detail["rollback_blocked_reason"] is not None

            # Auto-sync / self-heal blocks rollback with HTTP 409 + denied audit entry
            for blocked_app in ("auto-only-app", "selfheal-app"):
                blocked = client.post(
                    f"/api/v1/plugins/gitops_argocd/applications/{blocked_app}/actions/preview",
                    json={"action": "rollback", "revision_id": 1},
                )
                assert blocked.status_code == 409
                assert "automated sync or self-heal" in blocked.json()["detail"]

            # Validation errors: missing or unknown revision_id
            missing_rev = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                json={"action": "rollback"},
            )
            assert missing_rev.status_code == 400
            unknown_rev = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                json={"action": "rollback", "revision_id": 999},
            )
            assert unknown_rev.status_code == 400

            # Happy path rollback: SENSITIVE preview -> execute with prune=False -> replay 404
            preview = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                json={"action": "rollback", "revision_id": 2},
            )
            assert preview.status_code == 200
            preview_body = preview.json()
            assert preview_body["risk"] == "sensitive"
            assert preview_body["action_id"] == "rollback"
            assert any("prune=false" in w for w in preview_body["warnings"])
            token = preview_body["token"]

            executed = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/execute",
                json={"token": token},
            )
            assert executed.status_code == 200
            exec_body = executed.json()
            assert exec_body["status"] == "succeeded"
            assert exec_body["action_id"] == "rollback"
            assert exec_body["details"] == {"prune": False, "revision_id": 2}
            assert rollback_calls == [
                (
                    "/api/v1/applications/manual-app/rollback",
                    {"id": 2, "prune": False, "dryRun": False},
                )
            ]

            replay = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/execute",
                json={"token": token},
            )
            assert replay.status_code == 404

            # Enabling auto_sync between preview and execute blocks at execute time (409)
            flip_preview = client.post(
                "/api/v1/plugins/gitops_argocd/applications/flip-app/actions/preview",
                json={"action": "rollback", "revision_id": 1},
            )
            assert flip_preview.status_code == 200
            flip_state["auto_sync"] = True
            flip_exec = client.post(
                "/api/v1/plugins/gitops_argocd/applications/flip-app/actions/execute",
                json={"token": flip_preview.json()["token"]},
            )
            assert flip_exec.status_code == 409

            # Actor mismatch on rollback token -> 403 and consumes token
            mismatch_preview = client.post(
                "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/preview",
                json={"action": "rollback", "revision_id": 1},
            )
            assert mismatch_preview.status_code == 200
            mismatch_token = mismatch_preview.json()["token"]
            app.dependency_overrides[current_principal] = lambda: SimpleNamespace(
                identity="other-op@example.com",
                source="proxy",
                role="operator",
            )
            try:
                mismatch_exec = client.post(
                    "/api/v1/plugins/gitops_argocd/applications/manual-app/actions/execute",
                    json={"token": mismatch_token},
                )
                assert mismatch_exec.status_code == 403
            finally:
                app.dependency_overrides.pop(current_principal, None)

            # Verify ops_audit recorded both denied(blocked) and succeeded rollback entries
            audit_entries = client.get("/api/v1/plugins/ops_audit/entries?limit=20").json()[
                "entries"
            ]
            rollback_entries = [e for e in audit_entries if e["action_id"] == "argocd.rollback"]
            assert any(
                e["status"] == "succeeded" and e["metadata"].get("revision_id") == 2
                for e in rollback_entries
            )
            denied_targets = {e["target"] for e in rollback_entries if e["status"] == "blocked"}
            assert {"auto-only-app", "selfheal-app", "flip-app"} <= denied_targets


def test_gitops_argocd_resource_tree_repo_url_stateless_health_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_ARGOCD_URL", "https://argo.example.com")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_API_TOKEN", "example-token-placeholder")
    monkeypatch.setenv("RELIAFORGE_GITOPS_ARGOCD_READ_ONLY", "true")

    tree_mode = {"mode": "tree"}

    webshop_app = {
        "metadata": {"name": "webshop-api", "namespace": "argocd"},
        "spec": {
            "project": "apps",
            "source": {"repoURL": "https://git.example.com/team/homelab-gitops.git"},
            "destination": {"namespace": "webshop-api"},
            "syncPolicy": {"automated": {"selfHeal": True, "prune": True}},
        },
        "status": {
            "sync": {"status": "Synced", "revision": "9bd64a1cdeadbeef1234"},
            "health": {"status": "Degraded"},
            "resources": [
                {
                    "group": "",
                    "kind": "ConfigMap",
                    "namespace": "webshop-api",
                    "name": "webshop-config",
                    "status": "Synced",
                },
                {
                    "group": "networking.k8s.io",
                    "kind": "NetworkPolicy",
                    "namespace": "webshop-api",
                    "name": "default-deny",
                    "status": "Synced",
                },
                {
                    "group": "batch",
                    "kind": "CronJob",
                    "namespace": "webshop-api",
                    "name": "webshop-cron",
                    "status": "Synced",
                    "health": {
                        "status": "Degraded",
                        "message": "Latest scheduled job failed",
                    },
                },
                {
                    "group": "apps",
                    "kind": "Deployment",
                    "namespace": "webshop-api",
                    "name": "webshop-web",
                    "status": "Synced",
                    "health": {"status": "Healthy"},
                },
            ],
        },
    }

    multisource_app = {
        "metadata": {"name": "multi-src-app", "namespace": "argocd"},
        "spec": {
            "project": "platform",
            "sources": [{"repoURL": "https://github.com/example/charts.git"}],
            "destination": {"namespace": "platform"},
        },
        "status": {
            "sync": {"status": "Synced", "revision": "12345678abcd"},
            "health": {"status": "Healthy"},
            "resources": [
                {
                    "kind": "ServiceAccount",
                    "namespace": "platform",
                    "name": "multi-sa",
                    "status": "Synced",
                },
                {
                    "kind": "Deployment",
                    "namespace": "platform",
                    "name": "multi-ctrl",
                    "status": "OutOfSync",
                    "health": {"status": "Degraded", "message": "ImagePullBackOff"},
                },
            ],
        },
    }

    # Intentionally list children before parents and healthy roots before degraded CronJob
    unordered_tree_nodes = [
        {
            "group": "",
            "kind": "Pod",
            "namespace": "webshop-api",
            "name": "webshop-cron-ok-pod",
            "uid": "uid-pod-ok",
            "parentRefs": [
                {
                    "kind": "Job",
                    "namespace": "webshop-api",
                    "name": "webshop-cron-ok",
                    "uid": "uid-job-ok",
                }
            ],
            "health": {"status": "Healthy"},
        },
        {
            "group": "",
            "kind": "ConfigMap",
            "namespace": "webshop-api",
            "name": "webshop-config",
            "uid": "uid-cm",
            "parentRefs": [],
        },
        {
            "group": "discovery.k8s.io",
            "kind": "EndpointSlice",
            "namespace": "webshop-api",
            "name": "webshop-web-slice",
            "uid": "uid-es",
            "parentRefs": [
                {
                    "kind": "Deployment",
                    "namespace": "webshop-api",
                    "name": "webshop-web",
                    "uid": "uid-deploy",
                }
            ],
        },
        {
            "group": "",
            "kind": "Pod",
            "namespace": "webshop-api",
            "name": "webshop-cron-fail-pod",
            "uid": "uid-pod-fail",
            "parentRefs": [
                {
                    "kind": "Job",
                    "namespace": "webshop-api",
                    "name": "webshop-cron-fail",
                    "uid": "uid-job-fail",
                }
            ],
            "health": {
                "status": "Degraded",
                "message": "Back-off restarting failed container",
            },
        },
        {
            "group": "batch",
            "kind": "Job",
            "namespace": "webshop-api",
            "name": "webshop-cron-ok",
            "uid": "uid-job-ok",
            "parentRefs": [
                {
                    "kind": "CronJob",
                    "namespace": "webshop-api",
                    "name": "webshop-cron",
                    "uid": "uid-cron",
                }
            ],
            "health": {"status": "Healthy"},
        },
        {
            "group": "batch",
            "kind": "Job",
            "namespace": "webshop-api",
            "name": "webshop-cron-fail",
            "uid": "uid-job-fail",
            "parentRefs": [
                {
                    "kind": "CronJob",
                    "namespace": "webshop-api",
                    "name": "webshop-cron",
                    "uid": "uid-cron",
                }
            ],
            "health": {
                "status": "Degraded",
                "message": "Job has reached the specified backoff limit",
            },
        },
        {
            "group": "networking.k8s.io",
            "kind": "NetworkPolicy",
            "namespace": "webshop-api",
            "name": "default-deny",
            "uid": "uid-np",
            "parentRefs": [],
        },
        {
            "group": "apps",
            "kind": "Deployment",
            "namespace": "webshop-api",
            "name": "webshop-web",
            "uid": "uid-deploy",
            "parentRefs": [],
            "health": {"status": "Healthy"},
        },
        {
            "group": "batch",
            "kind": "CronJob",
            "namespace": "webshop-api",
            "name": "webshop-cron",
            "uid": "uid-cron",
            "parentRefs": [],
            "health": {
                "status": "Degraded",
                "message": "Latest scheduled job failed",
            },
        },
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/applications":
            return httpx.Response(200, json={"items": [webshop_app, multisource_app]})
        if request.url.path == "/api/v1/applications/webshop-api":
            assert request.url.params.get("appNamespace") == "argocd"
            return httpx.Response(200, json=webshop_app)
        if request.url.path == "/api/v1/applications/webshop-api/resource-tree":
            assert request.url.params.get("appNamespace") == "argocd"
            if tree_mode["mode"] == "error":
                return httpx.Response(500, json={"message": "tree failed"})
            if tree_mode["mode"] == "http_error":
                raise httpx.ConnectError("connection reset", request=request)
            return httpx.Response(200, json={"nodes": unordered_tree_nodes})
        if request.url.path == "/api/v1/applications/multi-src-app":
            return httpx.Response(200, json=multisource_app)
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
            apps_body = client.get("/api/v1/plugins/gitops_argocd/applications").json()
            by_name = {a["name"]: a for a in apps_body["applications"]}
            assert (
                by_name["webshop-api"]["repo_url"]
                == "https://git.example.com/team/homelab-gitops.git"
            )
            assert by_name["multi-src-app"]["repo_url"] == "https://github.com/example/charts.git"

            # 1) Full resource-tree walk prioritizes degraded CronJob subtree and failed Job/Pod
            detail = client.get("/api/v1/plugins/gitops_argocd/applications/webshop-api").json()
            assert detail["repo_url"] == "https://git.example.com/team/homelab-gitops.git"
            res_names = [(r["kind"], r["name"], r["depth"]) for r in detail["resources"]]
            assert res_names == [
                ("CronJob", "webshop-cron", 0),
                ("Job", "webshop-cron-fail", 1),
                ("Pod", "webshop-cron-fail-pod", 2),
                ("Job", "webshop-cron-ok", 1),
                ("Pod", "webshop-cron-ok-pod", 2),
                ("ConfigMap", "webshop-config", 0),
                ("NetworkPolicy", "default-deny", 0),
                ("Deployment", "webshop-web", 0),
                ("EndpointSlice", "webshop-web-slice", 1),
            ]
            assert detail["resources"][0]["status"] == "Synced"
            assert detail["resources"][0]["health_message"] == "Latest scheduled job failed"
            assert detail["resources"][2]["uid"] == "uid-pod-fail"
            assert detail["resources"][2]["parent_refs"] == ["uid-job-fail"]
            assert (
                detail["resources"][2]["health_message"] == "Back-off restarting failed container"
            )
            # Stateless resources have empty health "" instead of "Unknown"
            configmap_res = next(r for r in detail["resources"] if r["kind"] == "ConfigMap")
            netpol_res = next(r for r in detail["resources"] if r["kind"] == "NetworkPolicy")
            slice_res = next(r for r in detail["resources"] if r["kind"] == "EndpointSlice")
            assert configmap_res["health"] == ""
            assert netpol_res["health"] == ""
            assert slice_res["health"] == ""

            # 2) Upstream 500 on /resource-tree falls back gracefully without hurting plugin health
            tree_mode["mode"] = "error"
            fallback_500 = client.get(
                "/api/v1/plugins/gitops_argocd/applications/webshop-api"
            ).json()
            assert [r["name"] for r in fallback_500["resources"]] == [
                "webshop-cron",
                "webshop-config",
                "default-deny",
                "webshop-web",
            ]
            assert fallback_500["resources"][0]["health_message"] == "Latest scheduled job failed"
            assert fallback_500["resources"][1]["health"] == ""
            plugin = app.state.plugin_manager._records["gitops_argocd"].instance
            assert plugin is not None and plugin.service is not None
            assert plugin.service.is_healthy is True

            # 3) Network error on /resource-tree falls back gracefully
            tree_mode["mode"] = "http_error"
            fallback_http = client.get("/api/v1/plugins/gitops_argocd/applications/webshop-api")
            assert fallback_http.status_code == 200
            assert len(fallback_http.json()["resources"]) == 4

            # 4) Unmocked 404 on /resource-tree falls back and keeps status.resources message
            multi_detail = client.get(
                "/api/v1/plugins/gitops_argocd/applications/multi-src-app"
            ).json()
            assert multi_detail["resources"][0]["name"] == "multi-ctrl"
            assert multi_detail["resources"][0]["health_message"] == "ImagePullBackOff"
            assert multi_detail["resources"][1]["kind"] == "ServiceAccount"
            assert multi_detail["resources"][1]["health"] == ""


def test_gitops_argocd_resource_tree_handles_cycles_and_uidless_refs() -> None:
    from reliaforge_plugins.plugins.gitops_argocd.service import _build_resource_tree

    nodes = [
        {
            "kind": "ReplicaSet",
            "namespace": "apps",
            "name": "api-rs",
            "parentRefs": [{"kind": "Deployment", "namespace": "apps", "name": "api"}],
            "health": {"status": "Healthy"},
        },
        {
            "kind": "Deployment",
            "namespace": "apps",
            "name": "api",
            "parentRefs": [{"kind": "Pod", "namespace": "apps", "name": "api-pod"}],
            "health": {"status": "Healthy"},
        },
        {
            "kind": "Pod",
            "namespace": "apps",
            "name": "api-pod",
            "parentRefs": [{"kind": "ReplicaSet", "namespace": "apps", "name": "api-rs"}],
            "health": {"status": "Degraded", "message": "OOMKilled"},
        },
    ]
    result = _build_resource_tree(nodes, [])
    assert [(r.kind, r.depth) for r in result] == [
        ("Pod", 0),
        ("Deployment", 1),
        ("ReplicaSet", 2),
    ]
    assert result[0].health_message == "OOMKilled"
    assert result[2].parent_refs == ["Deployment/apps/api"]
