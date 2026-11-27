"""Integration and unit tests for the ops_audit plugin."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from reliaforge.app import create_app
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import HealthStatus, PluginState
from reliaforge.plugins.manager import PluginManager

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliaforge_plugins" / "plugins"


def _make_dev_settings(
    *,
    enabled_plugins: list[str] | None = None,
) -> AppSettings:
    return AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=enabled_plugins or ["ops_audit"],
    )


async def test_ops_audit_in_memory_degraded_health_and_protocol_contract() -> None:
    manager = PluginManager(
        (PLUGINS_ROOT,),
        operation_timeout_seconds=5.0,
        event_handler_timeout_seconds=1.0,
        enabled_plugins=["ops_audit"],
    )
    manager.discover()
    manager.validate()
    await manager.start_all()
    try:
        view = manager.get_view("ops_audit")
        assert view.state is PluginState.RUNNING
        assert view.health.status is HealthStatus.DEGRADED
        assert view.health.details == {"reason": "audit_not_persistent", "persistent": False}
        assert view.frontend.ui_mode == "esm"
        assert len(view.frontend.nav) == 1
        assert view.frontend.nav[0].section == "operations"

        recorder = manager._services.get("ops_audit.recorder")
        assert isinstance(recorder, AuditRecorderProtocol)

        first = await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor="alice@example.com",
                action="rollout_restart",
                target="deployment/default/web",
                risk=RiskLevel.REVERSIBLE,
                outcome="succeeded",
                reason="Restarted deployment default/web",
                metadata={"namespace": "default"},
            )
        )
        assert first.id == "aud-0001"
        assert first.outcome == "succeeded"

        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor="bob@example.com",
                action="lxc.terminal",
                target="pve-01/lxc/101",
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason="VMID not in allowlist",
                metadata={"vmid": 101},
            )
        )
        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor="bob@example.com",
                action="stop",
                target="pve-01/qemu/102",
                risk=RiskLevel.SENSITIVE,
                outcome="failed",
                reason="Upstream error",
            )
        )
        await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor="alice@example.com",
                action="pod.exec",
                target="default/web-0",
                risk=RiskLevel.SENSITIVE,
                outcome="started",
            )
        )

        queried = await recorder.query(plugin_id="proxmox", limit=10, offset=0)
        assert len(queried) == 2
        assert [item.action for item in queried] == ["stop", "lxc.terminal"]

        with pytest.raises(ValidationError):
            AuditRecordInput(
                plugin_id="kubernetes",
                actor="alice@example.com",
                action="bad",
                target="t",
                outcome="succeeded",
                metadata={"token": "example-token-placeholder"},
            )
    finally:
        await manager.stop_all()

    stopped_view = manager.get_view("ops_audit")
    assert stopped_view.state is PluginState.STOPPED


def test_ops_audit_file_backed_wal_retention_and_restart_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "nested" / "ops_audit.sqlite3"
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", str(db_file))
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_MAX_ENTRIES", "10")

    with TestClient(create_app(_make_dev_settings())) as client:
        plugin_view = client.get("/api/v1/plugins/ops_audit").json()
        assert plugin_view["state"] == "running"
        assert plugin_view["health"]["status"] == "healthy"
        assert plugin_view["health"]["details"] == {"persistent": True}

        recorder = client.app.state.plugin_manager._services.get("ops_audit.recorder")  # type: ignore[attr-defined]
        assert isinstance(recorder, AuditRecorderProtocol)

        import asyncio

        loop = asyncio.new_event_loop()
        try:
            for index in range(12):
                loop.run_until_complete(
                    recorder.record(
                        AuditRecordInput(
                            plugin_id="kubernetes",
                            actor="operator",
                            action="scale",
                            target=f"deployment/default/app-{index}",
                            risk=RiskLevel.REVERSIBLE,
                            outcome="succeeded",
                            reason=f"Scaled app-{index}",
                        )
                    )
                )
        finally:
            loop.close()

        summary = client.get("/api/v1/plugins/ops_audit/summary").json()
        assert summary["persistent"] is True
        assert summary["total_entries"] == 10
        assert summary["last_24h"]["total"] == 10
        assert summary["last_24h"]["succeeded"] == 10

        entries_resp = client.get(
            "/api/v1/plugins/ops_audit/entries?plugin=&actor=&risk=&status=&limit=50&offset=0"
        )
        assert entries_resp.status_code == 200
        payload = entries_resp.json()
        assert payload["total"] == 10
        assert len(payload["entries"]) == 10
        assert payload["entries"][0]["id"] == "aud-0012"
        assert payload["entries"][-1]["id"] == "aud-0003"

        single = client.get("/api/v1/plugins/ops_audit/entries/aud-0012")
        assert single.status_code == 200
        assert single.json()["action_id"] == "scale"
        assert client.get("/api/v1/plugins/ops_audit/entries/aud-9999").status_code == 404

    with sqlite3.connect(db_file) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()
        assert journal_mode is not None and str(journal_mode[0]).lower() == "wal"

    # Re-opening the same file preserves entries and continues sequence IDs cleanly.
    with TestClient(create_app(_make_dev_settings())) as second_client:
        resumed = second_client.get("/api/v1/plugins/ops_audit/entries").json()
        assert resumed["total"] == 10
        assert resumed["entries"][0]["id"] == "aud-0012"


def test_ops_audit_http_filters_lifecycle_events_and_stopped_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", "")
    shared_secret = "example-proxy-secret-value-at-least-32-chars"
    settings = AppSettings(
        environment="production",
        host="0.0.0.0",
        auth_mode="proxy",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["demo", "ops_audit"],
        proxy_shared_secret=SecretStr(shared_secret),
        proxy_trusted_networks=["127.0.0.0/8"],
    )
    auth_headers = {
        settings.proxy_identity_header: "sre-alice",
        settings.proxy_secret_header: shared_secret,
    }

    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        # Anonymous requests are rejected.
        assert client.get("/api/v1/plugins/ops_audit/summary").status_code == 401

        # Trigger platform lifecycle events via authenticated management routes.
        assert client.post("/api/v1/plugins/demo/stop", headers=auth_headers).status_code == 200
        assert client.post("/api/v1/plugins/demo/start", headers=auth_headers).status_code == 200
        assert client.post("/api/v1/plugins/demo/restart", headers=auth_headers).status_code == 200

        # Record a denied and started entry directly to test HTTP status mapping & filters.
        recorder = client.app.state.plugin_manager._services.get("ops_audit.recorder")  # type: ignore[attr-defined]
        assert isinstance(recorder, AuditRecorderProtocol)

        import asyncio

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="proxmox",
                        actor="sre-bob",
                        action="lxc.terminal",
                        target="pve-01/lxc/101",
                        risk=RiskLevel.SENSITIVE,
                        outcome="denied",
                        reason="Denied terminal",
                    )
                )
            )
            loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="kubernetes",
                        actor="sre-alice",
                        action="pod.exec",
                        target="default/web-0",
                        risk=RiskLevel.SENSITIVE,
                        outcome="started",
                    )
                )
            )
        finally:
            loop.close()

        lifecycle_entries = client.get(
            "/api/v1/plugins/ops_audit/entries?plugin=platform&actor=sre-alice",
            headers=auth_headers,
        ).json()
        assert lifecycle_entries["total"] == 3
        actions = [item["action_id"] for item in lifecycle_entries["entries"]]
        assert actions == ["plugin.restart", "plugin.start", "plugin.stop"]

        blocked_entries = client.get(
            "/api/v1/plugins/ops_audit/entries?status=blocked&risk=sensitive",
            headers=auth_headers,
        ).json()
        assert blocked_entries["total"] == 1
        assert blocked_entries["entries"][0]["status"] == "blocked"
        assert blocked_entries["entries"][0]["metadata"]["raw_outcome"] == "denied"

        exec_entries = client.get(
            "/api/v1/plugins/ops_audit/entries?plugin=kubernetes&status=succeeded",
            headers=auth_headers,
        ).json()
        assert exec_entries["total"] == 1
        assert exec_entries["entries"][0]["status"] == "succeeded"
        assert exec_entries["entries"][0]["metadata"]["raw_outcome"] == "started"

        summary = client.get("/api/v1/plugins/ops_audit/summary", headers=auth_headers).json()
        assert summary["persistent"] is False
        assert summary["last_24h"] == {
            "total": 5,
            "succeeded": 4,
            "failed": 0,
            "blocked": 1,
        }

        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries?status=bogus",
                headers=auth_headers,
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries?risk=bogus",
                headers=auth_headers,
            ).status_code
            == 400
        )

        # Stopping ops_audit makes all plugin endpoints return HTTP 503.
        assert (
            client.post("/api/v1/plugins/ops_audit/stop", headers=auth_headers).status_code == 200
        )
        assert (
            client.get("/api/v1/plugins/ops_audit/entries", headers=auth_headers).status_code == 503
        )
        assert (
            client.get("/api/v1/plugins/ops_audit/summary", headers=auth_headers).status_code == 503
        )
        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries/aud-0001",
                headers=auth_headers,
            ).status_code
            == 503
        )

    assert (
        json.loads((PLUGINS_ROOT / "ops_audit" / "manifest.json").read_text(encoding="utf-8"))[
            "version"
        ]
        == "1.0.0"
    )
