"""Integration and unit tests for the ops_audit plugin."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from reliaforge.app import create_app
from reliaforge.config import AppSettings
from reliaforge.plugins.contract import HealthStatus, PluginState
from reliaforge.plugins.manager import PluginManager
from reliaforge.plugins.settings import load_plugin_settings

from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel
from reliaforge_plugins.plugins.ops_audit.service import AuditRecorderService
from reliaforge_plugins.plugins.ops_audit.settings import OpsAuditSettings, WebhookFormat
from reliaforge_plugins.plugins.ops_audit.store import AuditStore
from reliaforge_plugins.plugins.ops_audit.webhook import AuditWebhookNotifier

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


def test_ops_audit_settings_webhook_validation_and_env_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = OpsAuditSettings()
    assert defaults.webhook_url is None
    assert defaults.webhook_format == "json"
    assert defaults.webhook_timeout_seconds == 3.0
    assert defaults.webhook_telegram_chat_id is None
    assert defaults.webhook_verify_tls is True
    assert defaults.webhook_enabled is False

    coerced = OpsAuditSettings.model_validate(
        {
            "db_path": "   ",
            "webhook_url": "   ",
            "webhook_telegram_chat_id": "   ",
        }
    )
    assert coerced.db_path is None
    assert coerced.webhook_url is None
    assert coerced.webhook_telegram_chat_id is None

    with pytest.raises(ValidationError):
        OpsAuditSettings.model_validate({"webhook_url": "ftp://hooks.example.com/audit"})
    with pytest.raises(ValidationError):
        OpsAuditSettings.model_validate({"webhook_url": "not-a-url"})
    with pytest.raises(ValidationError):
        OpsAuditSettings.model_validate({"webhook_format": "xml"})
    with pytest.raises(ValidationError):
        OpsAuditSettings(webhook_timeout_seconds=0)
    with pytest.raises(ValidationError):
        OpsAuditSettings(webhook_timeout_seconds=31)

    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_URL", "https://hooks.example.com/ops")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_FORMAT", "telegram")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_TIMEOUT_SECONDS", "5.5")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_TELEGRAM_CHAT_ID", " -10012345 ")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_VERIFY_TLS", "false")

    loaded = load_plugin_settings(OpsAuditSettings, "ops_audit")
    assert loaded.webhook_enabled is True
    assert loaded.webhook_url is not None
    assert loaded.webhook_url.get_secret_value() == "https://hooks.example.com/ops"
    assert "hooks.example.com" not in repr(loaded)
    assert loaded.webhook_format == "telegram"
    assert loaded.webhook_timeout_seconds == 5.5
    assert loaded.webhook_telegram_chat_id == "-10012345"
    assert loaded.webhook_verify_tls is False


@pytest.mark.parametrize(
    ("webhook_format", "chat_id"),
    [
        ("json", None),
        ("slack", None),
        ("feishu", None),
        ("discord", None),
        ("telegram", "-100999"),
        ("telegram", None),
    ],
)
async def test_ops_audit_webhook_formats_and_secret_free_payload(
    webhook_format: WebhookFormat,
    chat_id: str | None,
) -> None:
    captured: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as custom_client:
        notifier = AuditWebhookNotifier(
            webhook_url="https://hooks.example.com/audit",
            webhook_format=webhook_format,
            timeout_seconds=2.0,
            telegram_chat_id=chat_id,
            client=custom_client,
        )
        entry = AuditEntryView(
            id="aud-0042",
            timestamp=datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC),
            plugin_id="kubernetes",
            actor="alice@example.com",
            action="rollout_restart",
            target="deployment/default/web",
            risk=RiskLevel.REVERSIBLE,
            outcome="succeeded",
            reason="Restarted deployment",
            metadata={"namespace": "default"},
        )
        notifier.notify(entry, status="succeeded", summary="Restarted deployment")
        await notifier.flush()
        await notifier.aclose()

    assert len(captured) == 1
    payload = captured[0]
    if webhook_format == "json":
        assert payload == {
            "id": "aud-0042",
            "occurred_at": "2026-11-28T12:00:00Z",
            "plugin_id": "kubernetes",
            "actor": "alice@example.com",
            "action_id": "rollout_restart",
            "target": "deployment/default/web",
            "risk": "reversible",
            "status": "succeeded",
            "outcome": "succeeded",
            "summary": "Restarted deployment",
        }
    elif webhook_format == "slack":
        assert "Restarted deployment" in payload["text"]
        assert isinstance(payload["blocks"], list)
        assert len(payload["blocks"]) >= 3
    elif webhook_format == "feishu":
        assert payload["msg_type"] == "text"
        assert "deployment/default/web" in payload["content"]["text"]
    elif webhook_format == "discord":
        assert "kubernetes.rollout_restart" in payload["content"]
    else:
        assert "Restarted deployment" in payload["text"]
        if chat_id:
            assert payload["chat_id"] == chat_id
        else:
            assert "chat_id" not in payload


async def test_ops_audit_webhook_failure_isolation_and_bounded_tasks() -> None:
    # 1) HTTP 500, timeouts, and connection errors must never fail or delay record()
    async def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/timeout"):
            await asyncio.sleep(0.5)
            raise httpx.ReadTimeout("timed out", request=request)
        if request.url.path.endswith("/connect-error"):
            raise httpx.ConnectError("dns failure", request=request)
        return httpx.Response(503, text="upstream down")

    for suffix in ("/timeout", "/connect-error", "/server-error"):
        notifier = AuditWebhookNotifier(
            webhook_url=f"https://hooks.example.com{suffix}",
            timeout_seconds=0.2,
            transport=httpx.MockTransport(failing_handler),
        )
        store = AuditStore(db_path=None, max_entries=100)
        await store.open()
        service = AuditRecorderService(store, notifier=notifier)
        try:
            start = time.monotonic()
            view = await service.record(
                AuditRecordInput(
                    plugin_id="kubernetes",
                    actor="sre@example.com",
                    action="scale",
                    target="deployment/default/api",
                    risk=RiskLevel.REVERSIBLE,
                    outcome="succeeded",
                    reason="Scaled API",
                )
            )
            elapsed = time.monotonic() - start
            assert view.id == "aud-0001"
            assert elapsed < 0.2
            await notifier.flush()
            summary = await service.get_summary()
            assert summary.webhook_enabled is True
            assert summary.total_entries == 1
        finally:
            await notifier.aclose()
            await store.close()

    # 2) Bounded in-flight task set drops oldest cleanly when exceeding 32 pending tasks
    release_event = asyncio.Event()
    started_count = 0

    async def blocking_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal started_count
        started_count += 1
        await release_event.wait()
        return httpx.Response(200)

    bounded = AuditWebhookNotifier(
        webhook_url="https://hooks.example.com/bounded",
        timeout_seconds=2.0,
        transport=httpx.MockTransport(blocking_handler),
    )
    try:
        for idx in range(40):
            bounded.notify(
                AuditEntryView(
                    id=f"aud-{idx:04d}",
                    timestamp=datetime.now(UTC),
                    plugin_id="ops_audit",
                    actor="operator",
                    action="test",
                    target=f"target-{idx}",
                    risk=RiskLevel.SAFE,
                    outcome="succeeded",
                ),
                status="succeeded",
                summary=f"event-{idx}",
            )
        assert bounded.pending_count <= 32
        assert bounded.dropped_count == 8
        release_event.set()
        await bounded.flush()
        assert bounded.pending_count == 0
    finally:
        await bounded.aclose()


def test_ops_audit_plugin_lifecycle_closes_webhook_and_reports_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", "")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_URL", "https://hooks.example.com/events")
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_WEBHOOK_FORMAT", "slack")

    with TestClient(create_app(_make_dev_settings())) as client:
        summary = client.get("/api/v1/plugins/ops_audit/summary").json()
        assert summary["webhook_enabled"] is True
        plugin_instance = client.app.state.plugin_manager._records["ops_audit"].instance  # type: ignore[attr-defined]
        assert plugin_instance._notifier is not None

    assert plugin_instance._notifier is None


def test_ops_audit_search_time_range_export_and_terminal_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELIAFORGE_OPS_AUDIT_DB_PATH", "")

    with TestClient(create_app(_make_dev_settings())) as client:
        recorder = client.app.state.plugin_manager._services.get("ops_audit.recorder")  # type: ignore[attr-defined]
        assert isinstance(recorder, AuditRecorderProtocol)

        loop = asyncio.new_event_loop()
        try:
            first = loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="proxmox",
                        actor="=CMD|'/C calc'!A0",
                        action="lxc.terminal",
                        target="pve-01/lxc/101",
                        risk=RiskLevel.SENSITIVE,
                        outcome="closed",
                        reason="Closed LXC terminal session on pve-01/lxc/101",
                        metadata={"duration_seconds": 42, "bytes_in": 120, "bytes_out": 2048},
                    )
                )
            )
            time.sleep(0.02)
            midpoint = datetime.now(UTC)
            time.sleep(0.02)
            second = loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="kubernetes",
                        actor="+operator@example.com",
                        action="pod.exec",
                        target="app_100%_test",
                        risk=RiskLevel.SENSITIVE,
                        outcome="closed",
                        reason="Closed pod exec session on web-2s",
                        metadata={"duration_seconds": 12.5},
                    )
                )
            )
            loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="kubernetes",
                        actor="@admin",
                        action="scale",
                        target="appX100Ytest",
                        risk=RiskLevel.REVERSIBLE,
                        outcome="closed",
                        reason="Closed session (15s)",
                        metadata={"duration_seconds": 15},
                    )
                )
            )
            loop.run_until_complete(
                recorder.record(
                    AuditRecordInput(
                        plugin_id="kubernetes",
                        actor="-bot",
                        action="rollout",
                        target="deployment/default/web\\api",
                        risk=RiskLevel.REVERSIBLE,
                        outcome="succeeded",
                        reason="Rolled out web",
                    )
                )
            )
        finally:
            loop.close()

        # Terminal duration formatting without duplicating already-mentioned duration
        first_http = client.get(f"/api/v1/plugins/ops_audit/entries/{first.id}").json()
        assert first_http["summary"] == "Closed LXC terminal session on pve-01/lxc/101 (42s)"
        second_http = client.get(f"/api/v1/plugins/ops_audit/entries/{second.id}").json()
        assert second_http["summary"] == "Closed pod exec session on web-2s (12.5s)"
        third_http = client.get("/api/v1/plugins/ops_audit/entries/aud-0003").json()
        assert third_http["summary"] == "Closed session (15s)"

        # Case-insensitive q search with escaped LIKE wildcards
        pct_search = client.get("/api/v1/plugins/ops_audit/entries", params={"q": "100%_"}).json()
        assert pct_search["total"] == 1
        assert pct_search["entries"][0]["target"] == "app_100%_test"

        slash_search = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"q": "web\\api"},
        ).json()
        assert slash_search["total"] == 1

        summary_search = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"q": "POD EXEC"},
        ).json()
        assert summary_search["total"] == 1
        assert summary_search["entries"][0]["id"] == second.id

        id_search = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"q": first.id},
        ).json()
        assert id_search["total"] == 1
        assert id_search["entries"][0]["id"] == first.id

        plugin_search = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"q": "proxmox"},
        ).json()
        assert plugin_search["total"] == 1
        assert plugin_search["entries"][0]["plugin_id"] == "proxmox"

        # Time range filtering (since & until) and HTTP 400 on invalid timestamps
        midpoint_iso = midpoint.isoformat().replace("+00:00", "Z")
        since_resp = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"since": midpoint_iso},
        ).json()
        assert since_resp["total"] == 3
        until_resp = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"until": midpoint_iso},
        ).json()
        assert until_resp["total"] == 1
        assert until_resp["entries"][0]["id"] == first.id
        empty_window = client.get(
            "/api/v1/plugins/ops_audit/entries",
            params={"since": second_http["occurred_at"], "until": midpoint_iso},
        ).json()
        assert empty_window["total"] == 0

        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries",
                params={"since": "not-a-date"},
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries",
                params={"until": "2026-99-99"},
            ).status_code
            == 400
        )

        # JSONL export
        jsonl_resp = client.get(
            "/api/v1/plugins/ops_audit/entries/export",
            params={"format": "jsonl", "q": "100%"},
        )
        assert jsonl_resp.status_code == 200
        assert jsonl_resp.headers["content-type"].startswith("application/x-ndjson")
        assert (
            'attachment; filename="reliaforge-ops-audit.jsonl"'
            in jsonl_resp.headers["content-disposition"]
        )
        jsonl_lines = [json.loads(line) for line in jsonl_resp.text.strip().splitlines()]
        assert len(jsonl_lines) == 1
        assert jsonl_lines[0]["target"] == "app_100%_test"

        # CSV export with spreadsheet formula injection neutralization
        csv_resp = client.get(
            "/api/v1/plugins/ops_audit/entries/export",
            params={"format": "csv"},
        )
        assert csv_resp.status_code == 200
        assert csv_resp.headers["content-type"].startswith("text/csv")
        assert (
            'attachment; filename="reliaforge-ops-audit.csv"'
            in csv_resp.headers["content-disposition"]
        )
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        assert rows[0] == [
            "id",
            "occurred_at",
            "actor",
            "plugin_id",
            "action_id",
            "target",
            "risk",
            "status",
            "summary",
        ]
        actors = {row[2] for row in rows[1:]}
        assert "'=CMD|'/C calc'!A0" in actors
        assert "'+operator@example.com" in actors
        assert "'@admin" in actors
        assert "'-bot" in actors

        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries/export",
                params={"format": "xlsx"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/plugins/ops_audit/entries/export",
                params={"since": "invalid"},
            ).status_code
            == 400
        )

        # Stopped plugin returns 503 on export as well
        assert client.post("/api/v1/plugins/ops_audit/stop").status_code == 200
        assert client.get("/api/v1/plugins/ops_audit/entries/export").status_code == 503
