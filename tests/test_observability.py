"""Tests for the observability plugin (Loki LogQL safety, Prometheus, Alertmanager)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reliaforge.app import create_app
from reliaforge.auth import ManagementPrincipal, current_principal
from reliaforge.config import AppSettings

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins.plugins.observability.logql import build_logql_query, escape_logql_literal
from reliaforge_plugins.plugins.observability.settings import ObservabilitySettings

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


def _mock_client_factory(handler: Any) -> Any:
    def _factory(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(kwargs.get("headers") or {}),
            transport=httpx.MockTransport(handler),
        )

    return _factory


def _handle_loki(path: str) -> httpx.Response | None:
    if path == "/ready":
        return httpx.Response(200, text="ready")
    if path == "/loki/api/v1/labels":
        return httpx.Response(200, json={"status": "success", "data": ["namespace", "pod"]})
    if path == "/loki/api/v1/label/namespace/values":
        return httpx.Response(200, json={"status": "success", "data": ["default", "monitoring"]})
    if path == "/loki/api/v1/query_range":
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "streams",
                    "result": [
                        {
                            "stream": {"namespace": "default", "pod": "web-0"},
                            "values": [["1732708800000000000", "boom error"]],
                        }
                    ],
                },
            },
        )
    return None


def _handle_prometheus(request: httpx.Request) -> httpx.Response | None:
    path = request.url.path
    if path == "/-/ready":
        return httpx.Response(200, text="ready")
    if path == "/api/v1/query":
        query_text = request.url.params.get("query", "")
        assert "clamp_min" not in query_text
        if "http_requests_total" in query_text:
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"result": [{"metric": {}, "value": [1732708800, "12.5"]}]},
            },
        )
    if path == "/api/v1/query_range":
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "result": [
                        {
                            "metric": {},
                            "values": [[1732708500, "10.0"], [1732708800, "12.5"]],
                        }
                    ]
                },
            },
        )
    return None


def _handle_alertmanager(
    request: httpx.Request,
    posted_silences: list[dict[str, Any]],
    deleted_silences: list[str],
) -> httpx.Response | None:
    path = request.url.path
    if path == "/-/ready":
        return httpx.Response(200, text="ready")
    if path == "/api/v2/alerts":
        return httpx.Response(
            200,
            json=[
                {
                    "fingerprint": "fp-001",
                    "labels": {
                        "alertname": "KubePodCrashLooping",
                        "severity": "warning",
                        "namespace": "default",
                    },
                    "annotations": {"summary": "Pod restarting"},
                    "status": {"state": "active"},
                    "startsAt": "2026-11-27T11:00:00Z",
                },
                {
                    "fingerprint": "fp-002",
                    "labels": {"alertname": "DiskHigh", "severity": "warning"},
                    "annotations": {"summary": "Disk > 80%"},
                    "status": {"state": "suppressed", "silencedBy": ["sil-001"]},
                    "startsAt": "2026-11-27T10:00:00Z",
                },
                {
                    "fingerprint": "fp-003",
                    "labels": {"alertname": "InhibitedAlert", "severity": "warning"},
                    "annotations": {"summary": "Inhibited"},
                    "status": {"state": "suppressed", "inhibitedBy": ["fp-001"]},
                    "startsAt": "2026-11-27T10:05:00Z",
                },
                {
                    "fingerprint": "fp-meta-1",
                    "labels": {"alertname": "Watchdog", "severity": "none"},
                    "annotations": {"summary": "Dead man's switch"},
                    "status": {"state": "active"},
                    "startsAt": "2026-11-27T09:00:00Z",
                },
                {
                    "fingerprint": "fp-meta-2",
                    "labels": {"alertname": "InfoInhibitor", "severity": "none"},
                    "annotations": {"summary": "Inhibitor"},
                    "status": {"state": "active"},
                    "startsAt": "2026-11-27T09:00:00Z",
                },
                {
                    "fingerprint": "fp-meta-3",
                    "labels": {"alertname": "CustomInfo", "severity": "none"},
                    "annotations": {"summary": "Info notice"},
                    "status": {"state": "active"},
                    "startsAt": "2026-11-27T09:05:00Z",
                },
            ],
        )
    if path == "/api/v2/silences" and request.method == "GET":
        return httpx.Response(
            200,
            json=[
                {
                    "id": "sil-001",
                    "createdBy": "operator@example.com",
                    "comment": "maintenance",
                    "startsAt": "2026-11-27T11:00:00Z",
                    "endsAt": "2026-11-27T12:00:00Z",
                    "status": {"state": "active"},
                    "matchers": [
                        {
                            "name": "alertname",
                            "value": "DiskHigh",
                            "isRegex": False,
                            "isEqual": True,
                        },
                        {
                            "name": "env",
                            "value": "",
                            "isRegex": True,
                            "isEqual": False,
                        },
                    ],
                }
            ],
        )
    if path == "/api/v2/silences" and request.method == "POST":
        posted_silences.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"silenceID": "sil-002"})
    if path == "/api/v2/silence/sil-001" and request.method == "DELETE":
        deleted_silences.append("sil-001")
        return httpx.Response(200, json={})
    return None


def _build_full_handler(
    posted_silences: list[dict[str, Any]],
    deleted_silences: list[str],
) -> Any:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "loki.example.com":
            res = _handle_loki(request.url.path)
            if res is not None:
                return res
        elif request.url.host == "prometheus.example.com":
            res = _handle_prometheus(request)
            if res is not None:
                return res
        elif request.url.host == "alertmanager.example.com":
            res = _handle_alertmanager(request, posted_silences, deleted_silences)
            if res is not None:
                return res
        return httpx.Response(404)

    return handler


def test_observability_settings_and_logql_builder_security() -> None:
    with pytest.raises(ValidationError):
        ObservabilitySettings(loki_url="ftp://loki.example.com")
    cleaned = ObservabilitySettings(loki_url="  ", ca_bundle_path="  ")
    assert cleaned.loki_url is None
    assert cleaned.ca_bundle_path is None

    assert escape_logql_literal('a"b\\c\nd') == 'a\\"b\\\\c\\nd'

    query = build_logql_query(
        namespace='default"} |~ ".*',
        app="web\\api",
        pod='web-"0',
        level="error",
        search='panic" |~ ".*\\d+',
    )
    selector, pipeline = query.split(" |= ", maxsplit=1)
    assert selector.startswith("{") and selector.endswith("}")
    assert 'namespace="default\\"} |~ \\".*"' in selector
    assert 'app="web\\\\api"' in selector
    assert 'pod="web-\\"0"' in selector
    assert 'level="error"' in selector
    assert pipeline == '"panic\\" |~ \\".*\\\\d+"'

    empty_selector_query = build_logql_query(search="timeout")
    assert empty_selector_query == '{namespace!=""} |= "timeout"'
    assert "|~" not in empty_selector_query


def test_observability_unconfigured_and_partial_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL",
        "RELIAFORGE_OBSERVABILITY_LOKI_URL",
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "RELIAFORGE_OBSERVABILITY_GRAFANA_URL",
        "RELIAFORGE_OBSERVABILITY_TEMPO_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    none_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    with TestClient(create_app(none_settings)) as client:
        view = client.get("/api/v1/plugins/observability").json()
        assert view["state"] == "running"
        assert view["health"]["status"] == "degraded"
        assert view["health"]["details"]["configured"] is False

        status_res = client.get("/api/v1/plugins/observability/status").json()
        assert status_res == {
            "prometheus": {"configured": False, "healthy": False},
            "loki": {"configured": False, "healthy": False},
            "alertmanager": {"configured": False, "healthy": False},
            "links": [],
        }
        assert client.get("/api/v1/plugins/observability/metrics/summary").json() == {
            "configured": False,
            "cards": [],
        }
        assert client.get("/api/v1/plugins/observability/alerts").json() == {
            "configured": False,
            "read_only": True,
            "firing_count": 0,
            "silenced_count": 0,
            "meta_count": 0,
            "alerts": [],
            "silences": [],
        }
        assert client.get("/api/v1/plugins/observability/logs/labels").status_code == 503

    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_LOKI_URL", "https://loki.example.com")

    async def loki_only_handler(request: httpx.Request) -> httpx.Response:
        return _handle_loki(request.url.path) or httpx.Response(404)

    factory = _mock_client_factory(loki_only_handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        with TestClient(create_app(none_settings)) as client:
            status_res = client.get("/api/v1/plugins/observability/status").json()
            assert status_res["loki"] == {"configured": True, "healthy": True}
            assert status_res["prometheus"] == {"configured": False, "healthy": False}
            assert status_res["alertmanager"] == {"configured": False, "healthy": False}
            assert client.get("/api/v1/plugins/observability/logs/labels").json() == {
                "labels": ["namespace", "pod"]
            }


def _configure_all_obs_env(monkeypatch: pytest.MonkeyPatch, *, read_only: str = "false") -> None:
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL", "https://prometheus.example.com")
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_LOKI_URL", "https://loki.example.com")
    monkeypatch.setenv(
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "https://alertmanager.example.com",
    )
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_GRAFANA_URL", "https://grafana.example.com")
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_TEMPO_URL", "https://tempo.example.com")
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_MAX_LOG_LIMIT", "300")
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_READ_ONLY", read_only)


def test_observability_fail_closed_and_read_only_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    handler = _build_full_handler([], [])
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(create_app(settings)) as client:
            res = client.post(
                "/api/v1/plugins/observability/silences/preview",
                json={
                    "matchers": [{"name": "alertname", "value": "DiskHigh", "is_regex": False}],
                    "duration_minutes": 60,
                    "comment": "maintenance",
                },
            )
            assert res.status_code == 403

    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_READ_ONLY", "false")
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(create_app(settings)) as client:
            res = client.post(
                "/api/v1/plugins/observability/silences/preview",
                json={
                    "matchers": [{"name": "alertname", "value": "DiskHigh", "is_regex": False}],
                    "duration_minutes": 60,
                    "comment": "maintenance",
                },
            )
            assert res.status_code == 503
            assert res.json()["detail"] == "audit_unavailable"


async def test_observability_logs_metrics_alerts_and_silence_workflow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="false")
    posted_silences: list[dict[str, Any]] = []
    deleted_silences: list[str] = []
    handler = _build_full_handler(posted_silences, deleted_silences)

    _ = tmp_path
    full_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "observability"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        app = create_app(full_settings)
        with TestClient(app) as client:
            status_res = client.get("/api/v1/plugins/observability/status")
            assert status_res.status_code == 200
            assert status_res.json()["links"] == [
                {"label": "Grafana", "href": "https://grafana.example.com"},
                {"label": "Tempo", "href": "https://tempo.example.com"},
            ]
            health = app.state.plugin_manager._records["observability"].instance.health()
            assert "example.com" not in json.dumps(health.model_dump(mode="json"))

            bad_label = client.get("/api/v1/plugins/observability/logs/label/bad-label/values")
            assert bad_label.status_code == 400
            vals = client.get("/api/v1/plugins/observability/logs/label/namespace/values")
            assert vals.status_code == 200
            assert vals.json()["values"] == ["default", "monitoring"]

            bad_range = client.get("/api/v1/plugins/observability/logs/query?range=30d")
            assert bad_range.status_code == 422
            bad_limit = client.get("/api/v1/plugins/observability/logs/query?limit=301")
            assert bad_limit.status_code == 422

            log_res = client.get(
                "/api/v1/plugins/observability/logs/query",
                params={
                    "namespace": 'default"x',
                    "search": 'err" |~ ".*',
                    "range": "1h",
                    "limit": 50,
                },
            )
            assert log_res.status_code == 200
            log_body = log_res.json()
            assert 'namespace="default\\"x"' in log_body["query"]
            assert log_body["query"].endswith('|= "err\\" |~ \\".*"')
            assert log_body["entries"][0]["line"] == "boom error"

            metrics_res = client.get("/api/v1/plugins/observability/metrics/summary")
            assert metrics_res.status_code == 200
            cards = {c["id"]: c for c in metrics_res.json()["cards"]}
            assert cards["node_cpu"]["value"] == "12.5%"
            assert cards["http_error_ratio"]["value"] == "N/A"
            assert cards["http_error_ratio"]["tone"] == "neutral"

            alerts_res = client.get("/api/v1/plugins/observability/alerts")
            assert alerts_res.status_code == 200
            alerts_body = alerts_res.json()
            assert alerts_body["firing_count"] == 1
            assert alerts_body["silenced_count"] == 1
            assert alerts_body["meta_count"] == 3
            assert len(alerts_body["alerts"]) == 6
            by_fp = {item["fingerprint"]: item for item in alerts_body["alerts"]}
            assert by_fp["fp-001"]["is_meta"] is False
            assert by_fp["fp-meta-1"]["is_meta"] is True
            assert by_fp["fp-meta-2"]["is_meta"] is True
            assert by_fp["fp-meta-3"]["is_meta"] is True
            silence_item = alerts_body["silences"][0]
            assert silence_item["id"] == "sil-001"
            assert silence_item["matchers"][1] == {
                "name": "env",
                "value": "",
                "is_regex": True,
                "is_equal": False,
            }

            obs_plugin = app.state.plugin_manager._records["observability"].instance
            assert obs_plugin is not None and obs_plugin.service is not None
            assert await obs_plugin.service.get_alert_counts() == {
                "configured": True,
                "firing": 1,
                "silenced": 1,
                "meta": 3,
            }
            alert_summary = await obs_plugin.service.get_alert_summary()
            assert alert_summary["firing"] == 1
            assert alert_summary["silenced"] == 1
            assert alert_summary["meta"] == 3
            assert [item["fingerprint"] for item in alert_summary["active_alerts"]] == ["fp-001"]

            _verify_silence_mutations(app, client, posted_silences, deleted_silences)


def _verify_silence_mutations(
    app: Any,
    client: TestClient,
    posted_silences: list[dict[str, Any]],
    deleted_silences: list[str],
) -> None:
    app.dependency_overrides[current_principal] = lambda: ManagementPrincipal(
        identity="operator@example.com",
        source="proxy",
    )
    try:
        sil_preview = client.post(
            "/api/v1/plugins/observability/silences/preview",
            json={
                "matchers": [
                    {"name": "alertname", "value": "KubePodCrashLooping", "is_regex": False}
                ],
                "duration_minutes": 60,
                "comment": "investigating",
            },
        )
        assert sil_preview.status_code == 200
        token = sil_preview.json()["token"]

        app.dependency_overrides[current_principal] = lambda: ManagementPrincipal(
            identity="other@example.com",
            source="proxy",
        )
        rejected = client.post(
            "/api/v1/plugins/observability/silences/execute",
            json={"token": token},
        )
        assert rejected.status_code == 403

        app.dependency_overrides[current_principal] = lambda: ManagementPrincipal(
            identity="operator@example.com",
            source="proxy",
        )
        sil_preview2 = client.post(
            "/api/v1/plugins/observability/silences/preview",
            json={
                "matchers": [
                    {"name": "alertname", "value": "KubePodCrashLooping", "is_regex": False}
                ],
                "duration_minutes": 60,
                "comment": "investigating",
            },
        )
        sil_exec = client.post(
            "/api/v1/plugins/observability/silences/execute",
            json={"token": sil_preview2.json()["token"]},
        )
        assert sil_exec.status_code == 200
        assert sil_exec.json()["status"] == "succeeded"
        assert sil_exec.json()["details"] == {"silence_id": "sil-002"}
        assert posted_silences[-1]["createdBy"] == "operator@example.com"

        exp_preview = client.post(
            "/api/v1/plugins/observability/silences/sil-001/expire/preview",
        )
        assert exp_preview.status_code == 200
        exp_exec = client.post(
            "/api/v1/plugins/observability/silences/sil-001/expire/execute",
            json={"token": exp_preview.json()["token"]},
        )
        assert exp_exec.status_code == 200
        assert exp_exec.json()["status"] == "succeeded"
        assert deleted_silences == ["sil-001"]

        # Replay and invalid silence_id rejected cleanly
        replay_exp = client.post(
            "/api/v1/plugins/observability/silences/sil-001/expire/execute",
            json={"token": exp_preview.json()["token"]},
        )
        assert replay_exp.status_code == 404
        assert (
            client.post("/api/v1/plugins/observability/silences/bad!id/expire/preview").status_code
            == 400
        )

        # Cross-action token misuse (create_silence token sent to expire/execute) rejected 403
        cross_preview = client.post(
            "/api/v1/plugins/observability/silences/preview",
            json={
                "matchers": [{"name": "alertname", "value": "DiskHigh", "is_regex": False}],
                "duration_minutes": 30,
                "comment": "cross-check",
            },
        )
        cross_exec = client.post(
            "/api/v1/plugins/observability/silences/sil-001/expire/execute",
            json={"token": cross_preview.json()["token"]},
        )
        assert cross_exec.status_code == 403
    finally:
        app.dependency_overrides.clear()


async def test_observability_upstream_failures_and_poll_degradation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="false")

    async def failing_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "backend failure"})

    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    factory = _mock_client_factory(failing_handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        app = create_app(settings)
        with TestClient(app) as client:
            assert client.get("/api/v1/plugins/observability/logs/labels").status_code == 502
            assert client.get("/api/v1/plugins/observability/metrics/summary").status_code == 502
            assert client.get("/api/v1/plugins/observability/alerts").status_code == 502

            obs_plugin = app.state.plugin_manager._records["observability"].instance
            assert obs_plugin is not None and obs_plugin.service is not None
            await obs_plugin.service.poll_health_once()
            health = obs_plugin.health()
            assert health.status.value == "degraded"
            assert health.details == {
                "configured": True,
                "prometheus_configured": True,
                "prometheus_healthy": False,
                "loki_configured": True,
                "loki_healthy": False,
                "alertmanager_configured": True,
                "alertmanager_healthy": False,
            }


def test_observability_default_limit_clamp_and_strict_2xx_mutations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="false")
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_MAX_LOG_LIMIT", "100")

    captured_loki_limits: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.host == "loki.example.com"
            and request.url.path == "/loki/api/v1/query_range"
        ):
            captured_loki_limits.append(request.url.params.get("limit", ""))
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        if (
            request.url.host == "alertmanager.example.com"
            and request.url.path == "/api/v2/silences"
            and request.method == "POST"
        ):
            return httpx.Response(307, headers={"Location": "https://alertmanager.example.com/sso"})
        return httpx.Response(200, json=[])

    _ = tmp_path
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "observability"],
    )
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(create_app(settings)) as client:
            omitted_limit = client.get("/api/v1/plugins/observability/logs/query")
            assert omitted_limit.status_code == 200
            assert captured_loki_limits == ["100"]

            explicit_over = client.get("/api/v1/plugins/observability/logs/query?limit=101")
            assert explicit_over.status_code == 422

            preview = client.post(
                "/api/v1/plugins/observability/silences/preview",
                json={
                    "matchers": [{"name": "alertname", "value": "DiskHigh", "is_regex": False}],
                    "duration_minutes": 30,
                    "comment": "redirect test",
                },
            )
            assert preview.status_code == 200
            executed = client.post(
                "/api/v1/plugins/observability/silences/execute",
                json={"token": preview.json()["token"]},
            )
            assert executed.status_code == 200
            assert executed.json()["status"] == "failed"
