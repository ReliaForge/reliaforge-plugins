"""Tests for the observability plugin (Loki LogQL safety, Prometheus, Alertmanager)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import shutil
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from reliaforge.app import create_app
from reliaforge.auth import ManagementPrincipal, current_principal
from reliaforge.config import AppSettings
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.services import ServiceContainer

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins.plugins.observability.correlation import (
    build_kube_context,
    clean_optional_str,
    merge_kube_events,
    optional_ratio,
    select_matching_argo_app,
    select_matching_pod,
    select_matching_proxmox_context,
    to_list,
    to_mapping,
)
from reliaforge_plugins.plugins.observability.logql import build_logql_query, escape_logql_literal
from reliaforge_plugins.plugins.observability.models import CorrelatedKubeEvent
from reliaforge_plugins.plugins.observability.service import ObservabilityService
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


def _b64_bytes(hex_str: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_str)).decode("ascii")


def _handle_loki(request: httpx.Request) -> httpx.Response | None:
    path = request.url.path
    if path == "/ready":
        return httpx.Response(200, text="ready")
    if path == "/loki/api/v1/labels":
        return httpx.Response(200, json={"status": "success", "data": ["namespace", "pod"]})
    if path == "/loki/api/v1/label/namespace/values":
        return httpx.Response(200, json={"status": "success", "data": ["default", "monitoring"]})
    if path == "/loki/api/v1/query_range":
        query_text = request.url.params.get("query", "")
        if "count_over_time" in query_text:
            start_ts = int(request.url.params.get("start", "1732705200"))
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "resultType": "matrix",
                        "result": [
                            {
                                "metric": {"detected_level": "error"},
                                "values": [[start_ts + 60, "2"]],
                            },
                            {
                                "metric": {"detected_level": "info"},
                                "values": [[start_ts + 120, "4"]],
                            },
                        ],
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "streams",
                    "result": [
                        {
                            "stream": {
                                "namespace": "default",
                                "pod": "web-0",
                                "level": "error",
                                "trace_id": "0123456789abcdef0123456789abcdef",
                            },
                            "values": [["1732708800000000000", "boom error"]],
                        }
                    ],
                },
            },
        )
    return None


def _handle_prometheus_query(query_text: str) -> httpx.Response:
    assert "clamp_min" not in query_text
    if query_text == "bad((":
        return httpx.Response(
            400,
            json={"status": "error", "error": "parse error: unclosed left paren"},
        )
    if "http_requests_total" in query_text:
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})
    if "container_memory_working_set_bytes" in query_text and "topk(" in query_text:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"namespace": "prod", "pod": "api-0"},
                            "value": [1732708800, "536870912"],
                        }
                    ],
                },
            },
        )
    if "container_cpu_usage_seconds_total" in query_text:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"namespace": "prod", "pod": "api-0"},
                            "value": [1732708800, "0.45"],
                        }
                    ],
                },
            },
        )
    if "kube_pod_container_status_restarts_total" in query_text and "24h" in query_text:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"namespace": "prod", "pod": "worker-0"},
                            "value": [1732708800, "3"],
                        }
                    ],
                },
            },
        )
    if "node_filesystem_avail_bytes" in query_text:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"nodename": "node-1", "mountpoint": "/"},
                            "value": [1732708800, "78.5"],
                        }
                    ],
                },
            },
        )
    return httpx.Response(
        200,
        json={
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {"__name__": "up"}, "value": [1732708800, "12.5"]}],
            },
        },
    )


def _handle_prometheus(request: httpx.Request) -> httpx.Response | None:
    path = request.url.path
    if path == "/-/ready":
        return httpx.Response(200, text="ready")
    if path == "/api/v1/query":
        return _handle_prometheus_query(request.url.params.get("query", ""))
    if path == "/api/v1/query_range":
        query_text = request.url.params.get("query", "")
        if query_text == "bad((":
            return httpx.Response(
                400,
                json={"status": "error", "error": "parse error: unclosed left paren"},
            )
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [
                        {
                            "metric": {"__name__": "up", "job": "api"},
                            "values": [[1732708500, "10.0"], [1732708800, "12.5"]],
                        }
                    ],
                },
            },
        )
    if path == "/api/v1/targets":
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "activeTargets": [
                        {
                            "labels": {"job": "api", "instance": "203.0.113.10:8080"},
                            "scrapeUrl": (
                                "https://svc:example-token-placeholder@203.0.113.10:8080"
                                "/metrics?format=prom#top"
                            ),
                            "health": "up",
                            "lastScrapeDuration": 0.015,
                            "lastError": "",
                        },
                        {
                            "labels": {"job": "db", "instance": "203.0.113.11:9187"},
                            "scrapeUrl": "http://203.0.113.11:9187/metrics",
                            "health": "down",
                            "lastScrapeDuration": 0.25,
                            "lastError": "dial tcp timeout",
                        },
                    ]
                },
            },
        )
    if path == "/api/v1/rules":
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "groups": [
                        {
                            "name": "platform",
                            "rules": [
                                {
                                    "type": "alerting",
                                    "name": "PodCrashLooping",
                                    "state": "firing",
                                    "query": "increase(restarts[15m]) > 0",
                                    "duration": 300,
                                    "labels": {"severity": "critical"},
                                    "annotations": {"summary": "Pod restarting"},
                                    "alerts": [{"state": "firing"}],
                                    "health": "ok",
                                    "evaluationTime": 0.012,
                                },
                                {
                                    "type": "recording",
                                    "name": "job:http_requests:rate5m",
                                    "query": "sum(rate(http_requests_total[5m]))",
                                    "health": "ok",
                                    "evaluationTime": 0.004,
                                },
                            ],
                        }
                    ]
                },
            },
        )
    return None


def _handle_tempo(request: httpx.Request) -> httpx.Response | None:
    path = request.url.path
    if path == "/ready":
        return httpx.Response(200, text="ready")
    if path == "/api/search/tag/service.name/values":
        return httpx.Response(
            200,
            json={
                "tagValues": [
                    {"type": "string", "value": "checkout"},
                    "api-gateway",
                ]
            },
        )
    if path == "/api/search":
        trace_hex = "0123456789abcdef0123456789abcdef"
        return httpx.Response(
            200,
            json={
                "traces": [
                    {
                        "traceID": _b64_bytes(trace_hex),
                        "rootServiceName": "checkout",
                        "rootTraceName": "POST /pay",
                        "startTimeUnixNano": "1732708800000000000",
                        "durationMs": 85.4,
                        "spanSets": [
                            {
                                "matched": 2,
                                "spans": [
                                    {"spanID": "1111111111111111", "status": "ok"},
                                    {"spanID": "2222222222222222", "status": "error"},
                                ],
                            }
                        ],
                    }
                ]
            },
        )
    if path == "/api/traces/0123456789abcdef0123456789abcdef":
        trace_hex = "0123456789abcdef0123456789abcdef"
        root_id = "1111111111111111"
        child_id = "2222222222222222"
        return httpx.Response(
            200,
            json={
                "batches": [
                    {
                        "resource": {
                            "attributes": [
                                {"key": "service.name", "value": {"stringValue": "checkout"}},
                                {"key": "k8s.namespace.name", "value": {"stringValue": "prod"}},
                                {"key": "k8s.pod.name", "value": {"stringValue": "checkout-0"}},
                            ]
                        },
                        "scopeSpans": [
                            {
                                "spans": [
                                    {
                                        "traceId": _b64_bytes(trace_hex),
                                        "spanId": _b64_bytes(child_id),
                                        "parentSpanId": _b64_bytes(root_id),
                                        "name": "db.query",
                                        "startTimeUnixNano": "1732708800010000000",
                                        "endTimeUnixNano": "1732708800050000000",
                                        "status": {"code": 2, "message": "deadlock"},
                                        "attributes": [
                                            {
                                                "key": "http.request.header.authorization",
                                                "value": {
                                                    "stringValue": "example-bearer-placeholder"
                                                },
                                            },
                                            {
                                                "key": "db.password",
                                                "value": {
                                                    "stringValue": "example-password-placeholder"
                                                },
                                            },
                                            {
                                                "key": "db.system",
                                                "value": {"stringValue": "postgresql"},
                                            },
                                        ],
                                    },
                                    {
                                        "traceId": _b64_bytes(trace_hex),
                                        "spanId": _b64_bytes(root_id),
                                        "name": "POST /pay",
                                        "startTimeUnixNano": "1732708800000000000",
                                        "endTimeUnixNano": "1732708800085400000",
                                        "status": {"code": 1},
                                    },
                                ]
                            }
                        ],
                    }
                ]
            },
        )
    if path.startswith("/api/traces/"):
        return httpx.Response(404, json={"error": "trace not found"})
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
) -> Callable[[httpx.Request], Awaitable[httpx.Response]]:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "loki.example.com":
            res = _handle_loki(request)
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
        elif request.url.host == "tempo.example.com":
            res = _handle_tempo(request)
            if res is not None:
                return res
        return httpx.Response(404)

    return handler


def test_observability_settings_and_logql_builder_security() -> None:
    with pytest.raises(ValidationError):
        ObservabilitySettings(loki_url="ftp://loki.example.com")
    cleaned = ObservabilitySettings(loki_url="  ", ca_bundle_path="  ", hubble_relay_url="  ")
    assert cleaned.loki_url is None
    assert cleaned.ca_bundle_path is None
    assert cleaned.hubble_relay_url is None

    for valid_hubble in (
        "hubble-relay.kube-system.svc:80",
        "tcp://hubble-relay.kube-system.svc:4245",
        "grpc://198.51.100.10:4245",
        "grpcs://hubble.example.com:443",
        "http://hubble.example.com:80",
        "https://hubble.example.com:8443",
        "[2001:db8::1]:4245",
    ):
        assert ObservabilitySettings(hubble_relay_url=valid_hubble).hubble_relay_url is not None

    for invalid_hubble in (
        "ftp://hubble.example.com:80",
        "hubble.example.com",
        ":80",
        "hubble.example.com:0",
        "hubble.example.com:70000",
        "user:example-pass-placeholder@example.com:80",
        "grpc://hubble.example.com:80/extra",
    ):
        with pytest.raises(ValidationError):
            ObservabilitySettings(hubble_relay_url=invalid_hubble)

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
    assert "level=" not in selector
    assert pipeline == (
        '"panic\\" |~ \\".*\\\\d+" | detected_level=~"(?i)(error|err|fatal|critical)"'
    )

    stream_label_query = build_logql_query(
        namespace="default",
        level="error",
        level_in_stream_labels=True,
    )
    assert stream_label_query == '{namespace="default",level="error"}'

    err_warn_query = build_logql_query(
        namespace="prod",
        level="errors_warnings",
        exclude_noise=True,
    )
    assert '!= "kube-probe" != "/loki/api/v1/push" !~ "\\\\s(200|204)\\\\s"' in err_warn_query
    assert '| detected_level=~"(?i)(error|err|fatal|critical|warn|warning)"' in err_warn_query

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
        "RELIAFORGE_OBSERVABILITY_HUBBLE_RELAY_URL",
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
            "tempo": {"configured": False, "healthy": False},
            "hubble": {"configured": False, "healthy": False},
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
            "inhibited_count": 0,
            "meta_count": 0,
            "alerts": [],
            "silences": [],
        }
        assert client.get("/api/v1/plugins/observability/logs/labels").status_code == 503

    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_LOKI_URL", "https://loki.example.com")

    async def loki_only_handler(request: httpx.Request) -> httpx.Response:
        return _handle_loki(request) or httpx.Response(404)

    factory = _mock_client_factory(loki_only_handler)
    with patch.object(shared_http, "build_async_client", side_effect=factory):
        with TestClient(create_app(none_settings)) as client:
            status_res = client.get("/api/v1/plugins/observability/status").json()
            assert status_res["loki"] == {"configured": True, "healthy": True}
            assert status_res["prometheus"] == {"configured": False, "healthy": False}
            assert status_res["alertmanager"] == {"configured": False, "healthy": False}
            assert status_res["tempo"] == {"configured": False, "healthy": False}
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
            status_body = status_res.json()
            assert status_body["tempo"] == {"configured": True, "healthy": True}
            assert status_body["links"] == [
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
            assert log_body["entries"][0]["level"] == "error"
            assert log_body["entries"][0]["trace_id"] == "0123456789abcdef0123456789abcdef"
            assert len(log_body["volume_buckets"]) == 24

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
            assert alerts_body["inhibited_count"] == 1
            assert alerts_body["meta_count"] == 3
            assert len(alerts_body["alerts"]) == 6
            by_fp = {item["fingerprint"]: item for item in alerts_body["alerts"]}
            assert by_fp["fp-001"]["is_meta"] is False
            assert by_fp["fp-002"]["silenced_by"] == ["sil-001"]
            assert by_fp["fp-002"]["inhibited_by"] == []
            assert by_fp["fp-003"]["silenced_by"] == []
            assert by_fp["fp-003"]["inhibited_by"] == ["fp-001"]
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
                "tempo_configured": True,
                "tempo_healthy": False,
                "hubble_configured": False,
                "hubble_healthy": False,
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
            if "limit" in request.url.params:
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


def _copy_observability_plugin(dest_root: Path) -> None:
    src = PLUGINS_ROOT / "observability"
    dst = dest_root / "observability"
    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns("node_modules", "__pycache__", "*.pyc"),
    )


def _write_correlation_stubs(
    root: Path,
    *,
    kube_delay: float = 0.0,
    argo_fail: bool = False,
    unconfigured: bool = False,
) -> Path:
    _copy_observability_plugin(root)
    stubs: dict[str, tuple[list[str], str]] = {
        "kubernetes": (
            ["kubernetes.inventory"],
            f"""from __future__ import annotations
import asyncio
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth

class _StubKube:
    async def get_summary(self) -> dict[str, object]:
        return {{"configured": {not unconfigured}}}

    async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, object]]:
        if {kube_delay} > 0:
            await asyncio.sleep({kube_delay})
        if {unconfigured}:
            return []
        pods = [
            {{
                "namespace": "payments",
                "name": "checkout-7f9b",
                "phase": "Running",
                "ready": "0/1",
                "restarts": 4,
                "waiting_reason": "CrashLoopBackOff",
                "last_terminated_at": "2026-11-27T10:59:00Z",
                "node_name": "k8s-worker-1",
            }},
            {{
                "namespace": "payments",
                "name": "worker-healthy",
                "phase": "Running",
                "ready": "1/1",
                "restarts": 0,
                "node_name": "k8s-worker-1",
            }},
        ]
        if namespace:
            return [p for p in pods if p["namespace"] == namespace]
        return pods

    async def list_events(self, *, namespace: str | None = None) -> dict[str, object]:
        return {{
            "events": [
                {{
                    "type": "Warning",
                    "reason": "BackOff",
                    "involved_object": "Pod/checkout-7f9b",
                    "message": "Back-off restarting failed container",
                    "count": 5,
                    "last_seen": "2026-11-27T11:00:00Z",
                }},
                {{
                    "type": "Normal",
                    "reason": "Started",
                    "involved_object": "Pod/checkout-7f9b",
                    "message": "Started container",
                    "count": 1,
                    "last_seen": "2026-11-27T10:00:00Z",
                }},
            ]
        }}

    async def get_pod_diagnostics(self, *, namespace: str, pod: str) -> dict[str, object]:
        return {{
            "namespace": namespace,
            "pod": pod,
            "containers": [
                {{
                    "name": "app",
                    "waiting_reason": "CrashLoopBackOff",
                    "last_state": {{"finished_at": "2026-11-27T10:59:00Z"}},
                }}
            ],
            "probe_events": [
                {{
                    "type": "Warning",
                    "reason": "Unhealthy",
                    "involved_object": f"Pod/{{pod}}",
                    "message": "Readiness probe failed",
                    "count": 2,
                    "last_seen": "2026-11-27T10:59:30Z",
                }}
            ],
            "recent_events": [],
        }}

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        assert self.context is not None
        self.context.register_service("kubernetes.inventory", _StubKube())
    async def _on_start(self) -> None: return None
    async def _on_stop(self) -> None: return None
    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY)
""",
        ),
        "gitops_argocd": (
            ["argocd.applications"],
            f"""from __future__ import annotations
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth

class _StubArgo:
    async def list_applications(self) -> dict[str, object]:
        if {argo_fail}:
            raise RuntimeError("argocd unavailable")
        if {unconfigured}:
            return {{"configured": False, "applications": []}}
        return {{
            "configured": True,
            "applications": [
                {{
                    "name": "checkout",
                    "project": "core",
                    "namespace": "payments",
                    "sync_status": "OutOfSync",
                    "health_status": "Degraded",
                    "revision": "abcdef123456",
                    "self_heal": True,
                    "out_of_sync_count": 2,
                }}
            ],
        }}

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        assert self.context is not None
        self.context.register_service("argocd.applications", _StubArgo())
    async def _on_start(self) -> None: return None
    async def _on_stop(self) -> None: return None
    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY)
""",
        ),
        "proxmox": (
            ["proxmox.inventory"],
            f"""from __future__ import annotations
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth

class _StubProxmox:
    async def get_overview(self) -> dict[str, object]:
        if {unconfigured}:
            return {{"configured": False, "nodes": []}}
        return {{
            "configured": True,
            "nodes": [
                {{
                    "node": "pve-01",
                    "status": "online",
                    "cpu_ratio": 0.72,
                    "mem_used_bytes": 24000000000,
                    "mem_total_bytes": 32000000000,
                }}
            ],
        }}

    async def list_all_guests(self) -> list[dict[str, object]]:
        return [
            {{
                "vmid": 105,
                "kind": "qemu",
                "name": "checkout-vm",
                "status": "running",
                "node": "pve-01",
                "cpu_ratio": 0.55,
                "mem_used_bytes": 6000000000,
                "mem_total_bytes": 8000000000,
            }}
        ]

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        assert self.context is not None
        self.context.register_service("proxmox.inventory", _StubProxmox())
    async def _on_start(self) -> None: return None
    async def _on_stop(self) -> None: return None
    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY)
""",
        ),
    }
    for plugin_id, (caps, body) in stubs.items():
        pdir = root / plugin_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": plugin_id,
                    "name": plugin_id,
                    "version": "1.0.0",
                    "description": f"Stub {plugin_id}",
                    "api_version": "v1",
                    "entrypoint": "plugin:Plugin",
                    "dependencies": [],
                    "capabilities": caps,
                }
            ),
            encoding="utf-8",
        )
        (pdir / "__init__.py").write_text("", encoding="utf-8")
        (pdir / "plugin.py").write_text(body, encoding="utf-8")
    return root


def test_observability_silence_rbac_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_all_obs_env(monkeypatch, read_only="false")
    posted_silences: list[dict[str, Any]] = []
    deleted_silences: list[str] = []
    handler = _build_full_handler(posted_silences, deleted_silences)
    settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["ops_audit", "observability"],
    )
    silence_body = {
        "matchers": [{"name": "alertname", "value": "DiskHigh", "is_regex": False}],
        "duration_minutes": 30,
        "comment": "rbac test",
    }

    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        app = create_app(settings)
        with TestClient(app) as client:
            try:
                app.dependency_overrides[current_principal] = lambda: SimpleNamespace(
                    identity="viewer@example.com",
                    source="proxy",
                    role="viewer",
                )
                assert (
                    client.post(
                        "/api/v1/plugins/observability/silences/preview",
                        json=silence_body,
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/api/v1/plugins/observability/silences/execute",
                        json={"token": "example-token-placeholder-0001"},
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/api/v1/plugins/observability/silences/sil-001/expire/preview",
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        "/api/v1/plugins/observability/silences/sil-001/expire/execute",
                        json={"token": "example-token-placeholder-0001"},
                    ).status_code
                    == 403
                )

                app.dependency_overrides[current_principal] = lambda: SimpleNamespace(
                    identity="op@example.com",
                    source="proxy",
                    role="operator",
                )
                preview = client.post(
                    "/api/v1/plugins/observability/silences/preview",
                    json=silence_body,
                )
                assert preview.status_code == 200
                executed = client.post(
                    "/api/v1/plugins/observability/silences/execute",
                    json={"token": preview.json()["token"]},
                )
                assert executed.status_code == 200
                assert executed.json()["status"] == "succeeded"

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
            finally:
                app.dependency_overrides.clear()


def test_observability_diagnostic_promql_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL",
        "RELIAFORGE_OBSERVABILITY_LOKI_URL",
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "RELIAFORGE_OBSERVABILITY_TEMPO_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    base_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    with TestClient(create_app(base_settings)) as client:
        unconf = client.get("/api/v1/plugins/observability/metrics/diagnostics")
        assert unconf.status_code == 200
        unconf_body = unconf.json()
        assert unconf_body["configured"] is False
        assert unconf_body["selected"] is None
        assert [q["id"] for q in unconf_body["available_queries"]] == [
            "cpu_throttling",
            "mem_working_set",
            "disk_io_latency",
            "network_errors",
        ]

    _configure_all_obs_env(monkeypatch, read_only="true")
    handler = _build_full_handler([], [])
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(create_app(base_settings)) as client:
            default_res = client.get("/api/v1/plugins/observability/metrics/diagnostics")
            assert default_res.status_code == 200
            default_body = default_res.json()
            assert default_body["configured"] is True
            assert default_body["range"] == "1h"
            assert default_body["selected"]["id"] == "cpu_throttling"
            assert default_body["selected"]["current_value"] == "12.5%"
            assert default_body["selected"]["tone"] == "warning"
            assert (
                "container_cpu_cfs_throttled_periods_total"
                in (default_body["selected"]["promql_preview"])
            )
            assert len(default_body["selected"]["series"]) == 2

            expected_values = {
                "cpu_throttling": "12.5%",
                "mem_working_set": "12.5 MiB",
                "disk_io_latency": "12.5 ms",
                "network_errors": "12.50/s",
            }
            for query_id, expected_val in expected_values.items():
                res = client.get(
                    "/api/v1/plugins/observability/metrics/diagnostics",
                    params={"query": query_id, "range": "24h"},
                )
                assert res.status_code == 200
                body = res.json()
                assert body["range"] == "24h"
                assert body["selected"]["id"] == query_id
                assert body["selected"]["current_value"] == expected_val

            bad_query = client.get(
                "/api/v1/plugins/observability/metrics/diagnostics",
                params={"query": "up{job='evil'}"},
            )
            assert bad_query.status_code == 422
            bad_range = client.get(
                "/api/v1/plugins/observability/metrics/diagnostics",
                params={"range": "30d"},
            )
            assert bad_range.status_code == 422


def test_observability_alert_correlation_providers_and_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for var in (
        "RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL",
        "RELIAFORGE_OBSERVABILITY_LOKI_URL",
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "RELIAFORGE_OBSERVABILITY_TEMPO_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    # Zero optional providers enabled -> graceful unavailable statuses
    no_providers_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    with TestClient(create_app(no_providers_settings)) as client:
        res = client.get(
            "/api/v1/plugins/observability/alerts/correlate",
            params={"alertname": "KubePodCrashLooping", "namespace": "payments", "pod": "web-0"},
        )
        assert res.status_code == 200
        assert res.json() == {
            "alertname": "KubePodCrashLooping",
            "fingerprint": None,
            "kubernetes": None,
            "argocd": None,
            "proxmox": None,
            "provider_statuses": {
                "kubernetes": "unavailable",
                "argocd": "unavailable",
                "proxmox": "unavailable",
            },
        }

    # All 3 providers matched
    full_root = _write_correlation_stubs(tmp_path / "full")
    full_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(full_root),
        plugin_entry_points=False,
        enabled_plugins=["kubernetes", "gitops_argocd", "proxmox", "observability"],
    )
    with TestClient(create_app(full_settings)) as client:
        res = client.get(
            "/api/v1/plugins/observability/alerts/correlate",
            params={
                "alertname": "KubePodCrashLooping",
                "fingerprint": "fp-001",
                "namespace": "payments",
                "pod": "checkout-7f9b",
                "node": "pve-01",
                "vmid": "105",
                "app": "checkout",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["provider_statuses"] == {
            "kubernetes": "ok",
            "argocd": "ok",
            "proxmox": "ok",
        }
        assert body["kubernetes"]["pod"] == "checkout-7f9b"
        assert body["kubernetes"]["waiting_reason"] == "CrashLoopBackOff"
        assert body["kubernetes"]["restarts"] == 4
        assert body["kubernetes"]["route"] == "/p/kubernetes"
        reasons = {ev["reason"] for ev in body["kubernetes"]["warning_events"]}
        assert {"Unhealthy", "BackOff"} <= reasons

        assert body["argocd"]["name"] == "checkout"
        assert body["argocd"]["sync_status"] == "OutOfSync"
        assert body["argocd"]["health_status"] == "Degraded"
        assert body["argocd"]["self_heal"] is True
        assert body["argocd"]["out_of_sync_count"] == 2
        assert body["argocd"]["route"] == "/p/gitops_argocd"

        assert body["proxmox"]["host"] == "pve-01"
        assert body["proxmox"]["cpu_ratio"] == 0.72
        assert body["proxmox"]["mem_ratio"] == 0.75
        assert body["proxmox"]["guest"]["vmid"] == 105
        assert body["proxmox"]["guest"]["name"] == "checkout-vm"
        assert body["proxmox"]["route"] == "/p/proxmox"

    # Timeout + error isolation: slow k8s + failing argocd never break proxmox or HTTP 200
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_QUERY_TIMEOUT_SECONDS", "0.05")
    degraded_root = _write_correlation_stubs(
        tmp_path / "degraded",
        kube_delay=0.5,
        argo_fail=True,
    )
    degraded_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(degraded_root),
        plugin_entry_points=False,
        enabled_plugins=["kubernetes", "gitops_argocd", "proxmox", "observability"],
    )
    with TestClient(create_app(degraded_settings)) as client:
        res = client.get(
            "/api/v1/plugins/observability/alerts/correlate",
            params={"namespace": "payments", "pod": "checkout-7f9b", "node": "pve-01"},
        )
        assert res.status_code == 200
        degraded_body = res.json()
        assert degraded_body["provider_statuses"] == {
            "kubernetes": "error",
            "argocd": "error",
            "proxmox": "ok",
        }
        assert degraded_body["kubernetes"] is None
        assert degraded_body["argocd"] is None
        assert degraded_body["proxmox"]["host"] == "pve-01"

    # Unconfigured providers report unavailable cleanly
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_QUERY_TIMEOUT_SECONDS", "10")
    unconf_root = _write_correlation_stubs(tmp_path / "unconfigured", unconfigured=True)
    unconf_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(unconf_root),
        plugin_entry_points=False,
        enabled_plugins=["kubernetes", "gitops_argocd", "proxmox", "observability"],
    )
    with TestClient(create_app(unconf_settings)) as client:
        res = client.get(
            "/api/v1/plugins/observability/alerts/correlate",
            params={"namespace": "payments"},
        )
        assert res.status_code == 200
        assert res.json()["provider_statuses"] == {
            "kubernetes": "unavailable",
            "argocd": "unavailable",
            "proxmox": "unavailable",
        }


def test_correlation_normalization_helpers() -> None:
    class _Envelope(BaseModel):
        name: str
        items: list[dict[str, str]] | None = None

    assert to_mapping(_Envelope(name="pod-a")) == {"name": "pod-a", "items": None}
    assert to_mapping({"a": 1}) == {"a": 1}
    assert to_mapping("not-a-mapping") == {}

    assert to_list(_Envelope(name="x", items=[{"id": "1"}]), wrapper_key="items") == [{"id": "1"}]
    assert to_list(_Envelope(name="x", items=None), wrapper_key="items") == []
    assert to_list({"pods": [{"name": "web-0"}]}, wrapper_key="pods") == [{"name": "web-0"}]
    assert to_list({"pods": "bad"}, wrapper_key="pods") == []
    assert to_list([1, 2], wrapper_key="pods") == [1, 2]
    assert to_list(42, wrapper_key="pods") == []

    assert optional_ratio(None, 10) is None
    assert optional_ratio(10, None) is None
    assert optional_ratio("not-num", 10) is None
    assert optional_ratio(object(), 10) is None
    assert optional_ratio(5, 0) is None
    assert optional_ratio(5, -2) is None
    assert optional_ratio(1, 3) == 0.3333

    assert clean_optional_str(None) is None
    assert clean_optional_str("   \t ") is None
    assert clean_optional_str("  checkout-0  ") == "checkout-0"


def test_correlation_select_matching_pod() -> None:
    pods: list[dict[str, Any]] = [
        {
            "namespace": "payments",
            "name": "api-healthy",
            "phase": "Running",
            "restarts": 0,
            "node_name": "node-a",
        },
        {
            "namespace": "payments",
            "name": "api-pending",
            "phase": "Pending",
            "restarts": 1,
            "node_name": "node-a",
        },
        {
            "namespace": "payments",
            "name": "api-waiting",
            "phase": "Running",
            "restarts": 5,
            "waiting_reason": "CrashLoopBackOff",
            "node_name": "node-b",
        },
        {
            "namespace": "default",
            "name": "worker",
            "phase": "Running",
            "restarts": 0,
            "node_name": "node-b",
        },
    ]

    exact = select_matching_pod(
        pods,
        namespace="payments",
        pod="api-healthy",
        app="api",
        node="node-b",
    )
    assert exact is not None and exact["name"] == "api-healthy"
    assert select_matching_pod(pods, namespace=None, pod="worker", app=None, node=None) is not None
    # When supplied pod (e.g. kube-state-metrics-*) is absent from scoped namespace, fall through
    fallthrough = select_matching_pod(
        pods,
        namespace="payments",
        pod="kube-state-metrics-7f9b",
        app=None,
        node=None,
    )
    assert fallthrough is not None and fallthrough["name"] == "api-waiting"
    by_job = select_matching_pod(
        pods,
        namespace="payments",
        pod="kube-state-metrics-7f9b",
        app="other",
        node=None,
        job_name="api",
    )
    assert by_job is not None and by_job["name"] == "api-waiting"

    by_prefix = select_matching_pod(pods, namespace="payments", pod=None, app="api", node=None)
    assert by_prefix is not None and by_prefix["name"] == "api-waiting"
    by_exact_app = select_matching_pod(
        pods,
        namespace="default",
        pod=None,
        app="worker",
        node=None,
    )
    assert by_exact_app is not None and by_exact_app["name"] == "worker"
    app_miss_fallthrough = select_matching_pod(
        pods,
        namespace="payments",
        pod=None,
        app="other",
        node=None,
    )
    assert app_miss_fallthrough is not None and app_miss_fallthrough["name"] == "api-waiting"

    restarted_pods: list[dict[str, Any]] = [
        {"namespace": "ns", "name": "a-healthy", "phase": "Running", "restarts": 0},
        {"namespace": "ns", "name": "z-restarted", "phase": "Running", "restarts": 3},
    ]
    by_ns = select_matching_pod(restarted_pods, namespace="ns", pod=None, app=None, node=None)
    assert by_ns is not None and by_ns["name"] == "z-restarted"
    assert select_matching_pod(pods, namespace="empty-ns", pod=None, app=None, node=None) is None

    by_node = select_matching_pod(pods, namespace=None, pod=None, app=None, node="node-a")
    assert by_node is not None and by_node["name"] == "api-pending"
    assert select_matching_pod(pods, namespace=None, pod=None, app=None, node="missing") is None
    assert select_matching_pod(pods, namespace=None, pod=None, app=None, node=None) is None


def test_correlation_kube_events_and_context() -> None:
    diag_map: dict[str, Any] = {
        "containers": [
            {"name": "sidecar"},
            {
                "name": "app",
                "waiting_reason": "ImagePullBackOff",
                "last_state": {"finished_at": "2026-11-27T10:55:00Z"},
            },
        ],
        "probe_events": [
            {"type": "Normal", "reason": "ProbeOK", "message": "ok", "involved_object": ""},
            {
                "type": "Warning",
                "reason": "Unhealthy",
                "involved_object": "Pod/web-0",
                "message": "Readiness probe failed",
            },
            {
                "type": "Warning",
                "reason": "Unrelated",
                "involved_object": "Pod/other-0",
                "message": "Ignored pod",
            },
        ],
        "recent_events": [
            {
                "type": "Warning",
                "reason": "Unhealthy",
                "involved_object": "Pod/web-0",
                "message": "Readiness probe failed",
            },
            {
                "type": "Normal",
                "reason": "Pulled",
                "involved_object": "web-0",
                "message": "Pulled image",
            },
            {
                "type": "Warning",
                "reason": "BackOff",
                "involved_object": "web-0",
                "message": "Back-off restarting",
            },
        ],
    }
    raw_events: list[dict[str, Any]] = [
        {"type": "Normal", "reason": "Scheduled", "involved_object": "web-0", "message": "ok"},
        {
            "type": "Warning",
            "reason": "BackOff",
            "involved_object": "web-0",
            "message": "Back-off restarting",
        },
        *[
            {
                "type": "Warning",
                "reason": f"Warn{idx}",
                "involved_object": "Pod/web-0",
                "message": f"msg-{idx}",
            }
            for idx in range(8)
        ],
    ]

    merged = merge_kube_events(raw_events, diag_map, pod_name="web-0")
    assert len(merged) == 8
    assert all(isinstance(ev, CorrelatedKubeEvent) for ev in merged)
    assert [ev.reason for ev in merged[:3]] == ["ProbeOK", "Unhealthy", "BackOff"]

    ctx_from_diag = build_kube_context(
        {
            "namespace": "payments",
            "name": "web-0",
            "phase": "Running",
            "ready": "0/1",
            "restarts": 2,
        },
        diag_map,
        merged,
    )
    assert ctx_from_diag.waiting_reason == "ImagePullBackOff"
    assert ctx_from_diag.last_terminated_at == "2026-11-27T10:55:00Z"
    assert ctx_from_diag.node_name is None
    assert ctx_from_diag.route == "/p/kubernetes"

    ctx_from_pod = build_kube_context(
        {
            "namespace": "payments",
            "name": "web-0",
            "phase": "Running",
            "ready": "0/1",
            "restarts": 4,
            "waiting_reason": "CrashLoopBackOff",
            "last_terminated_at": "2026-11-27T10:50:00Z",
            "node_name": "worker-1",
        },
        diag_map,
        merged,
    )
    assert ctx_from_pod.waiting_reason == "CrashLoopBackOff"
    assert ctx_from_pod.last_terminated_at == "2026-11-27T10:50:00Z"
    assert ctx_from_pod.node_name == "worker-1"


def test_correlation_select_matching_argo_app() -> None:
    apps: list[dict[str, Any]] = [
        {
            "name": "orders",
            "project": "core",
            "namespace": "commerce",
            "sync_status": "Synced",
            "health_status": "Healthy",
            "revision": "rev-1",
            "self_heal": True,
            "out_of_sync_count": 0,
        },
        {
            "name": "payments-api",
            "project": "core",
            "namespace": "payments",
            "sync_status": "Synced",
            "health_status": "Healthy",
        },
        {
            "name": "payments-worker",
            "project": "core",
            "namespace": "payments",
            "sync_status": "OutOfSync",
            "health_status": "Degraded",
            "out_of_sync_count": 3,
        },
    ]

    by_app = select_matching_argo_app(apps, app="ORDERS", pod=None, namespace=None)
    assert by_app is not None and by_app.name == "orders" and by_app.route == "/p/gitops_argocd"

    by_pod = select_matching_argo_app(
        apps,
        app="unknown",
        pod="payments-worker-7f9b",
        namespace="payments",
    )
    assert by_pod is not None and by_pod.name == "payments-worker"

    by_ns = select_matching_argo_app(apps, app=None, pod="unrelated-0", namespace="payments")
    assert by_ns is not None and by_ns.name == "payments-worker"
    assert by_ns.out_of_sync_count == 3

    assert select_matching_argo_app(apps, app=None, pod=None, namespace="missing") is None


def test_correlation_select_matching_proxmox_context() -> None:
    nodes: list[dict[str, Any]] = [
        {"node": "pve-01", "status": "online", "cpu_ratio": 0.45, "mem_ratio": 0.625},
        {
            "node": "pve-02",
            "status": "online",
            "cpu_ratio": 0.25,
            "mem_used_bytes": 16000,
            "mem_total_bytes": 32000,
        },
    ]
    guests: list[dict[str, Any]] = [
        {
            "vmid": 101,
            "kind": "qemu",
            "name": "k8s-worker-1",
            "status": "running",
            "node": "pve-01",
            "cpu_ratio": 0.5,
            "mem_ratio": 0.75,
        },
        {
            "vmid": 102,
            "kind": "lxc",
            "name": "ingress-proxy",
            "status": "running",
            "node": "pve-02",
            "cpu_ratio": None,
            "mem_used_bytes": 2048,
            "mem_total_bytes": 4096,
        },
        {"vmid": 103, "kind": "qemu", "name": "orphan-vm", "status": "stopped", "node": "pve-99"},
        {"vmid": 104, "kind": "qemu", "name": "nodeless-vm", "status": "running", "node": ""},
    ]

    by_vmid = select_matching_proxmox_context(
        nodes,
        guests,
        node=None,
        vmid=101,
        pod=None,
        app=None,
    )
    assert by_vmid is not None and by_vmid.host == "pve-01" and by_vmid.mem_ratio == 0.625
    assert by_vmid.guest is not None and by_vmid.guest.vmid == 101

    by_guest_ratio = select_matching_proxmox_context(
        nodes,
        guests,
        node=None,
        vmid=102,
        pod=None,
        app=None,
    )
    assert by_guest_ratio is not None and by_guest_ratio.mem_ratio == 0.5
    assert by_guest_ratio.guest is not None
    assert by_guest_ratio.guest.cpu_ratio is None and by_guest_ratio.guest.mem_ratio == 0.5

    by_node_guest = select_matching_proxmox_context(
        nodes,
        guests,
        node="k8s-worker-1:9100",
        vmid=None,
        pod=None,
        app=None,
    )
    assert by_node_guest is not None and by_node_guest.guest is not None
    assert by_node_guest.guest.name == "k8s-worker-1"

    orphan = select_matching_proxmox_context(
        nodes,
        guests,
        node=None,
        vmid=None,
        pod=None,
        app="orphan-vm",
    )
    assert orphan is not None and orphan.host == "pve-99" and orphan.status == "unknown"

    host_only = select_matching_proxmox_context(
        nodes,
        guests,
        node="pve-02:9100",
        vmid=999,
        pod=None,
        app=None,
    )
    assert host_only is not None and host_only.host == "pve-02" and host_only.guest is None

    assert (
        select_matching_proxmox_context(nodes, guests, node=None, vmid=999, pod=None, app=None)
        is None
    )
    assert (
        select_matching_proxmox_context(
            nodes,
            guests,
            node=None,
            vmid=None,
            pod="nodeless-vm",
            app=None,
        )
        is None
    )
    assert (
        select_matching_proxmox_context(nodes, guests, node="none", vmid=None, pod=None, app=None)
        is None
    )


def _build_direct_correlation_service(
    *,
    kube: object | None = None,
    argo: object | None = None,
    proxmox: object | None = None,
    dependencies: tuple[str, ...] = ("kubernetes", "gitops_argocd", "proxmox"),
    timeout_seconds: float = 2.0,
) -> ObservabilityService:
    services = ServiceContainer()
    if kube is not None:
        services.register("kubernetes.inventory", "kubernetes", kube)
    if argo is not None:
        services.register("argocd.applications", "gitops_argocd", argo)
    if proxmox is not None:
        services.register("proxmox.inventory", "proxmox", proxmox)
    settings = ObservabilitySettings(query_timeout_seconds=timeout_seconds)
    ctx = PluginContext(
        "observability",
        services,
        EventBus(1.0),
        ("observability.logs", "observability.metrics", "observability.alerts"),
        settings,
        dependencies=dependencies,
    )
    return ObservabilityService(settings, context=ctx)


async def test_service_correlate_alert_direct_matched_and_zero_providers() -> None:
    no_ctx_service = ObservabilityService(ObservabilitySettings(), context=None)
    no_ctx_res = await no_ctx_service.correlate_alert(alertname="  PodDown ", fingerprint=" ")
    assert no_ctx_res.alertname == "PodDown"
    assert no_ctx_res.fingerprint is None
    assert no_ctx_res.provider_statuses == {
        "kubernetes": "unavailable",
        "argocd": "unavailable",
        "proxmox": "unavailable",
    }

    zero_service = _build_direct_correlation_service()
    zero_res = await zero_service.correlate_alert(alertname="PodDown")
    assert zero_res.provider_statuses == {
        "kubernetes": "unavailable",
        "argocd": "unavailable",
        "proxmox": "unavailable",
    }

    class _KubeProvider:
        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            return [
                {
                    "namespace": "payments",
                    "name": "checkout-7f9b",
                    "phase": "Running",
                    "ready": "0/1",
                    "restarts": 4,
                    "node_name": "pve-01",
                }
            ]

        async def list_events(self, *, namespace: str | None = None) -> dict[str, Any]:
            _ = namespace
            return {
                "events": [
                    {
                        "type": "Warning",
                        "reason": "BackOff",
                        "involved_object": "Pod/checkout-7f9b",
                        "message": "Back-off restarting",
                    }
                ]
            }

        async def get_pod_diagnostics(self, *, namespace: str, pod: str) -> dict[str, Any]:
            _ = (namespace, pod)
            return {
                "containers": [
                    {
                        "name": "app",
                        "waiting_reason": "CrashLoopBackOff",
                        "last_state": {"finished_at": "2026-11-27T10:59:00Z"},
                    }
                ],
                "probe_events": [],
                "recent_events": [],
            }

    class _ArgoProvider:
        async def list_applications(self) -> dict[str, Any]:
            return {
                "configured": True,
                "applications": [
                    {
                        "name": "checkout",
                        "project": "core",
                        "namespace": "payments",
                        "sync_status": "OutOfSync",
                        "health_status": "Degraded",
                    }
                ],
            }

    class _ProxmoxProvider:
        async def get_overview(self) -> dict[str, Any]:
            return {
                "configured": True,
                "nodes": [
                    {"node": "pve-01", "status": "online", "cpu_ratio": 0.6, "mem_ratio": 0.5}
                ],
            }

        async def list_all_guests(self) -> list[dict[str, Any]]:
            return [
                {
                    "vmid": 105,
                    "kind": "qemu",
                    "name": "checkout-vm",
                    "status": "running",
                    "node": "pve-01",
                }
            ]

    matched_service = _build_direct_correlation_service(
        kube=_KubeProvider(),
        argo=_ArgoProvider(),
        proxmox=_ProxmoxProvider(),
    )
    matched = await matched_service.correlate_alert(
        alertname="KubePodCrashLooping",
        fingerprint="fp-001",
        namespace="payments",
        pod="checkout-7f9b",
        node="pve-01",
        vmid=105,
        app="checkout",
    )
    assert matched.provider_statuses == {"kubernetes": "ok", "argocd": "ok", "proxmox": "ok"}
    assert matched.kubernetes is not None
    assert matched.kubernetes.waiting_reason == "CrashLoopBackOff"
    assert [ev.reason for ev in matched.kubernetes.warning_events] == ["BackOff"]
    assert matched.argocd is not None and matched.argocd.name == "checkout"
    assert matched.proxmox is not None and matched.proxmox.guest is not None
    assert matched.proxmox.guest.vmid == 105


async def test_service_correlate_alert_direct_unconfigured() -> None:
    class _UnconfKube:
        async def get_summary(self) -> dict[str, Any]:
            return {"configured": False}

        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            return []

    class _UnconfArgo:
        async def list_applications(self) -> dict[str, Any]:
            return {"configured": False, "applications": []}

    class _UnconfProxmox:
        async def get_overview(self) -> dict[str, Any]:
            return {"configured": False, "nodes": []}

        async def list_all_guests(self) -> list[dict[str, Any]]:
            return []

    unconf_res = await _build_direct_correlation_service(
        kube=_UnconfKube(),
        argo=_UnconfArgo(),
        proxmox=_UnconfProxmox(),
    ).correlate_alert(namespace="payments")
    assert unconf_res.provider_statuses == {
        "kubernetes": "unavailable",
        "argocd": "unavailable",
        "proxmox": "unavailable",
    }

    class _EmptyNoSummaryKube:
        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            return []

    no_summary_res = await _build_direct_correlation_service(
        kube=_EmptyNoSummaryKube(),
    ).correlate_alert(namespace="payments")
    assert no_summary_res.provider_statuses["kubernetes"] == "ok"
    assert no_summary_res.kubernetes is None

    class _EmptyFailingSummaryKube:
        async def get_summary(self) -> dict[str, Any]:
            raise RuntimeError("summary unavailable")

        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            return []

    empty_res = await _build_direct_correlation_service(
        kube=_EmptyFailingSummaryKube(),
    ).correlate_alert(namespace="payments")
    assert empty_res.provider_statuses["kubernetes"] == "ok"
    assert empty_res.kubernetes is None


async def test_service_correlate_alert_direct_kube_enrichment_fallbacks() -> None:
    class _MinimalKube:
        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            return [{"namespace": "payments", "name": "api-0", "phase": "Running", "ready": "1/1"}]

    no_match_res = await _build_direct_correlation_service(kube=_MinimalKube()).correlate_alert(
        namespace="empty-ns",
        pod="missing",
    )
    assert no_match_res.provider_statuses["kubernetes"] == "ok"
    assert no_match_res.kubernetes is None

    fallthrough_res = await _build_direct_correlation_service(kube=_MinimalKube()).correlate_alert(
        namespace="payments",
        pod="kube-state-metrics-0",
    )
    assert fallthrough_res.provider_statuses["kubernetes"] == "ok"
    assert fallthrough_res.kubernetes is not None and fallthrough_res.kubernetes.pod == "api-0"

    minimal_match = await _build_direct_correlation_service(kube=_MinimalKube()).correlate_alert(
        namespace="payments",
        pod="api-0",
    )
    assert minimal_match.kubernetes is not None and minimal_match.kubernetes.warning_events == []

    class _FailingEnrichmentKube(_MinimalKube):
        async def list_events(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            raise RuntimeError("events failed")

        async def get_pod_diagnostics(self, *, namespace: str, pod: str) -> dict[str, Any]:
            _ = (namespace, pod)
            raise RuntimeError("diag failed")

    enrichment_fail = await _build_direct_correlation_service(
        kube=_FailingEnrichmentKube(),
    ).correlate_alert(namespace="payments", pod="api-0")
    assert enrichment_fail.provider_statuses["kubernetes"] == "ok"
    assert enrichment_fail.kubernetes is not None
    assert enrichment_fail.kubernetes.warning_events == []


async def test_service_correlate_alert_direct_isolation_timeouts_and_interfaces() -> None:
    class _SlowKube:
        async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
            _ = namespace
            await asyncio.sleep(0.5)
            return []

    class _FailingArgo:
        async def list_applications(self) -> dict[str, Any]:
            raise RuntimeError("argocd crashed")

    class _HealthyProxmox:
        async def get_overview(self) -> dict[str, Any]:
            return {
                "configured": True,
                "nodes": [
                    {"node": "pve-01", "status": "online", "cpu_ratio": 0.4, "mem_ratio": 0.5}
                ],
            }

        async def list_all_guests(self) -> list[dict[str, Any]]:
            return []

    degraded = await _build_direct_correlation_service(
        kube=_SlowKube(),
        argo=_FailingArgo(),
        proxmox=_HealthyProxmox(),
        timeout_seconds=0.05,
    ).correlate_alert(node="pve-01")
    assert degraded.provider_statuses == {"kubernetes": "error", "argocd": "error", "proxmox": "ok"}
    assert degraded.kubernetes is None
    assert degraded.argocd is None
    assert degraded.proxmox is not None and degraded.proxmox.host == "pve-01"

    class _FailingProxmox:
        async def get_overview(self) -> dict[str, Any]:
            raise RuntimeError("proxmox unreachable")

        async def list_all_guests(self) -> list[dict[str, Any]]:
            return []

    class _ValidArgo:
        async def list_applications(self) -> dict[str, Any]:
            return {"configured": True, "applications": []}

    iface_and_pve_err = await _build_direct_correlation_service(
        kube=object(),
        argo=_ValidArgo(),
        proxmox=_FailingProxmox(),
        dependencies=("kubernetes", "proxmox"),
    ).correlate_alert(node="pve-01")
    assert iface_and_pve_err.provider_statuses == {
        "kubernetes": "error",
        "argocd": "error",
        "proxmox": "error",
    }


def _clear_obs_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "RELIAFORGE_OBSERVABILITY_PROMETHEUS_URL",
        "RELIAFORGE_OBSERVABILITY_LOKI_URL",
        "RELIAFORGE_OBSERVABILITY_ALERTMANAGER_URL",
        "RELIAFORGE_OBSERVABILITY_GRAFANA_URL",
        "RELIAFORGE_OBSERVABILITY_TEMPO_URL",
        "RELIAFORGE_OBSERVABILITY_HUBBLE_RELAY_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def _v3_app_settings() -> AppSettings:
    return AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )


def test_observability_v3_unconfigured_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_obs_urls(monkeypatch)
    with TestClient(create_app(_v3_app_settings())) as client:
        top = client.get("/api/v1/plugins/observability/metrics/top?limit=5")
        assert top.status_code == 200
        assert top.json() == {
            "configured": False,
            "limit": 5,
            "memory_pods": [],
            "cpu_pods": [],
            "pod_restarts_24h": [],
            "filesystem_usage": [],
        }

        explore = client.get("/api/v1/plugins/observability/metrics/explore?query=up")
        assert explore.status_code == 200
        assert explore.json() == {
            "configured": False,
            "query": "up",
            "mode": "range",
            "range": "1h",
            "result_type": "",
            "duration_ms": 0.0,
            "truncated": False,
            "series": [],
        }

        targets = client.get("/api/v1/plugins/observability/metrics/targets")
        assert targets.status_code == 200
        assert targets.json() == {
            "configured": False,
            "total": 0,
            "up": 0,
            "down": 0,
            "targets": [],
        }

        rules = client.get("/api/v1/plugins/observability/alerts/rules")
        assert rules.status_code == 200
        assert rules.json() == {
            "configured": False,
            "groups_count": 0,
            "firing_count": 0,
            "meta_firing_count": 0,
            "pending_count": 0,
            "healthy_count": 0,
            "recording_count": 0,
            "rules": [],
        }

        services = client.get("/api/v1/plugins/observability/traces/services")
        assert services.status_code == 200
        assert services.json() == {"configured": False, "services": []}

        traces = client.get("/api/v1/plugins/observability/traces/search")
        assert traces.status_code == 200
        assert traces.json() == {"configured": False, "traces": []}

        bad_id = client.get("/api/v1/plugins/observability/traces/not-hex-id")
        assert bad_id.status_code == 400

        unconf_detail = client.get(
            "/api/v1/plugins/observability/traces/0123456789abcdef0123456789abcdef"
        )
        assert unconf_detail.status_code == 503


def test_observability_v3_prometheus_explore_targets_rules_and_top(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    base_handler = _build_full_handler([], [])

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "prometheus.example.com" and request.url.path in {
            "/api/v1/query",
            "/api/v1/query_range",
        }:
            query_text = request.url.params.get("query", "")
            if query_text == "err422((":
                return httpx.Response(422, text="unprocessable promql")
            if query_text == "crash500":
                return httpx.Response(500, json={"error": "prom down"})
        return await base_handler(request)

    app = create_app(_v3_app_settings())
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(app) as client:
            obs_plugin = app.state.plugin_manager._records["observability"].instance
            assert obs_plugin is not None and obs_plugin.service is not None

            top = client.get("/api/v1/plugins/observability/metrics/top?limit=5")
            assert top.status_code == 200
            top_body = top.json()
            assert top_body["configured"] is True
            assert top_body["limit"] == 5
            assert top_body["memory_pods"][0]["display_value"] == "512.0 MiB"
            assert top_body["cpu_pods"][0]["display_value"] == "450m"
            assert top_body["pod_restarts_24h"][0]["display_value"] == "3"
            assert top_body["filesystem_usage"][0]["display_value"] == "78.5%"
            assert (
                client.get("/api/v1/plugins/observability/metrics/top?limit=0").status_code == 422
            )
            assert (
                client.get("/api/v1/plugins/observability/metrics/top?limit=26").status_code == 422
            )

            explore_range = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "up", "mode": "range", "range": "15m"},
            )
            assert explore_range.status_code == 200
            range_body = explore_range.json()
            assert range_body["result_type"] == "matrix"
            assert len(range_body["series"][0]["points"]) == 2

            explore_instant = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "up", "mode": "instant"},
            )
            assert explore_instant.status_code == 200
            assert explore_instant.json()["series"][0]["instant_value"] == 12.5

            empty_q = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "   "},
            )
            assert empty_q.status_code == 422

            bad_promql = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "bad(("},
            )
            assert bad_promql.status_code == 422
            assert "parse error" in bad_promql.json()["detail"]
            assert obs_plugin.service._prom_healthy is True

            bad_422 = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "err422((", "mode": "instant"},
            )
            assert bad_422.status_code == 422
            assert bad_422.json()["detail"] == "prometheus returned HTTP 422"
            assert obs_plugin.service._prom_healthy is True

            targets = client.get("/api/v1/plugins/observability/metrics/targets")
            assert targets.status_code == 200
            targets_body = targets.json()
            assert (targets_body["total"], targets_body["up"], targets_body["down"]) == (2, 1, 1)
            assert [t["state"] for t in targets_body["targets"]] == ["down", "up"]
            assert targets_body["targets"][1]["endpoint"] == "https://203.0.113.10:8080/metrics"

            rules = client.get("/api/v1/plugins/observability/alerts/rules")
            assert rules.status_code == 200
            rules_body = rules.json()
            assert rules_body["groups_count"] == 1
            assert rules_body["firing_count"] == 1
            assert rules_body["recording_count"] == 1
            assert [r["state"] for r in rules_body["rules"]] == ["firing", "recording"]

            crash = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "crash500", "mode": "instant"},
            )
            assert crash.status_code == 502
            assert obs_plugin.service._prom_healthy is False


def test_observability_v3_tempo_traces_and_waterfall(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    base_handler = _build_full_handler([], [])
    captured_search: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tempo.example.com":
            if request.url.path == "/api/search":
                captured_search.append(dict(request.url.params))
            if request.url.path == "/api/traces/9999999999999999":
                return httpx.Response(500, json={"error": "tempo backend error"})
        return await base_handler(request)

    app = create_app(_v3_app_settings())
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(app) as client:
            obs_plugin = app.state.plugin_manager._records["observability"].instance
            assert obs_plugin is not None and obs_plugin.service is not None

            services = client.get("/api/v1/plugins/observability/traces/services")
            assert services.status_code == 200
            assert services.json() == {"configured": True, "services": ["api-gateway", "checkout"]}

            search = client.get(
                "/api/v1/plugins/observability/traces/search",
                params={
                    "service": "checkout",
                    "status": "error",
                    "min_duration_ms": 10,
                    "max_duration_ms": 500,
                    "range": "6h",
                    "limit": 10,
                },
            )
            assert search.status_code == 200
            search_body = search.json()
            assert search_body["configured"] is True
            assert len(search_body["traces"]) == 1
            assert search_body["traces"][0]["trace_id"] == "0123456789abcdef0123456789abcdef"
            assert search_body["traces"][0]["span_count"] == 2
            assert search_body["traces"][0]["error_count"] == 1
            assert captured_search[-1]["minDuration"] == "10ms"
            assert captured_search[-1]["maxDuration"] == "500ms"
            assert captured_search[-1]["limit"] == "10"
            assert (
                captured_search[-1]["q"] == '{ resource.service.name="checkout" && status=error }'
            )

            assert (
                client.get("/api/v1/plugins/observability/traces/search?limit=101").status_code
                == 422
            )
            assert (
                client.get("/api/v1/plugins/observability/traces/search?range=7d").status_code
                == 422
            )

            detail = client.get(
                "/api/v1/plugins/observability/traces/0123456789ABCDEF0123456789ABCDEF"
            )
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["trace_id"] == "0123456789abcdef0123456789abcdef"
            assert detail_body["span_count"] == 2
            assert detail_body["error_count"] == 1
            assert detail_body["services"] == ["checkout"]
            assert [(s["span_id"], s["depth"]) for s in detail_body["spans"]] == [
                ("1111111111111111", 0),
                ("2222222222222222", 1),
            ]
            err_span = detail_body["spans"][1]
            assert err_span["k8s_namespace"] == "prod"
            assert err_span["k8s_pod"] == "checkout-0"
            assert err_span["attributes"]["http.request.header.authorization"] == "[REDACTED]"
            assert err_span["attributes"]["db.password"] == "[REDACTED]"
            assert err_span["attributes"]["db.system"] == "postgresql"

            assert client.get("/api/v1/plugins/observability/traces/bad-id").status_code == 400
            missing = client.get(
                "/api/v1/plugins/observability/traces/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            )
            assert missing.status_code == 404
            assert obs_plugin.service._tempo_healthy is True

            failed = client.get("/api/v1/plugins/observability/traces/9999999999999999")
            assert failed.status_code == 502
            assert obs_plugin.service._tempo_healthy is False


async def test_observability_v3_loki_enrichment_and_volume_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    volume_mode = "matrix"
    trace_hex = "fedcba9876543210fedcba9876543210"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host != "loki.example.com" or request.url.path != "/loki/api/v1/query_range":
            return httpx.Response(200, text="ready")
        query_text = request.url.params.get("query", "")
        if "count_over_time" in query_text:
            if volume_mode == "error":
                return httpx.Response(500, json={"error": "metric query disabled"})
            if volume_mode == "streams":
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"resultType": "streams", "result": []}},
                )
            start_ts = int(request.url.params.get("start", "1732705200"))
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "resultType": "matrix",
                        "result": [
                            {"metric": {"detected_level": "error"}, "values": [[start_ts, "7"]]}
                        ],
                    },
                },
            )
        ts_ns = str(int((datetime.now(UTC).timestamp() - 30) * 1_000_000_000))
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "streams",
                    "result": [
                        {
                            "stream": {"namespace": "prod", "pod": "api-0"},
                            "values": [
                                [
                                    ts_ns,
                                    f'{{"level":"error","traceId":"{trace_hex}","msg":"fail"}}',
                                ],
                                [
                                    ts_ns,
                                    "\x1b[33mWARN\x1b[0m trace_id=0123456789abcdef slow query",
                                ],
                            ],
                        }
                    ],
                },
            },
        )

    app = create_app(_v3_app_settings())
    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(app) as client:
            obs_plugin = app.state.plugin_manager._records["observability"].instance
            assert obs_plugin is not None and obs_plugin.service is not None

            matrix_res = client.get("/api/v1/plugins/observability/logs/query?range=1h")
            assert matrix_res.status_code == 200
            matrix_body = matrix_res.json()
            assert len(matrix_body["volume_buckets"]) == 24
            assert sum(b["error"] for b in matrix_body["volume_buckets"]) == 7
            assert matrix_body["entries"][0]["level"] == "error"
            assert matrix_body["entries"][0]["trace_id"] == trace_hex
            assert matrix_body["entries"][1]["level"] == "warn"
            assert matrix_body["entries"][1]["trace_id"] == "0123456789abcdef"

            volume_mode = "streams"
            non_matrix_res = client.get("/api/v1/plugins/observability/logs/query?range=1h")
            assert non_matrix_res.status_code == 200
            non_matrix_buckets = non_matrix_res.json()["volume_buckets"]
            assert len(non_matrix_buckets) == 24
            assert sum(b["error"] for b in non_matrix_buckets) == 1
            assert sum(b["warn"] for b in non_matrix_buckets) == 1

            volume_mode = "error"
            err_fallback_res = client.get("/api/v1/plugins/observability/logs/query?range=1h")
            assert err_fallback_res.status_code == 200
            err_buckets = err_fallback_res.json()["volume_buckets"]
            assert sum(b["total"] for b in err_buckets) == 2
            assert obs_plugin.service._loki_healthy is True


async def test_observability_v3_service_tempo_lifecycle_and_poll_edges() -> None:
    from reliaforge_plugins._shared.http import BoundedClient
    from reliaforge_plugins.plugins.observability.service import ObservabilityServiceError

    async def ok_tempo(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ready")

    tempo_raw = httpx.AsyncClient(
        base_url="https://tempo.example.com",
        transport=httpx.MockTransport(ok_tempo),
    )
    settings = ObservabilitySettings(
        tempo_url="https://tempo.example.com",
        poll_interval_seconds=60.0,
    )
    svc = ObservabilityService(settings)
    svc.set_clients(tempo=BoundedClient(tempo_raw, max_concurrency=2))
    await svc.start()
    try:
        snap = svc.health_snapshot()
        assert snap.status.value == "healthy"
        assert snap.details is not None
        assert snap.details["tempo_configured"] is True
        assert snap.details["tempo_healthy"] is True

        svc._reset_configured_health()
        assert svc.health_snapshot().status.value == "degraded"

        await svc.poll_health_once()
        assert svc.health_snapshot().status.value == "healthy"

        with pytest.raises(ObservabilityServiceError) as exc_info:
            await svc.search_traces(time_range="7d")  # type: ignore[arg-type]
        assert exc_info.value.status_code == 422
    finally:
        await svc.stop()
    final_details = svc.health_snapshot().details
    assert final_details is not None
    assert final_details["tempo_healthy"] is False


def _make_proto_flow_payload(
    *,
    uuid_str: str,
    verdict: int,
    src_ns: str,
    src_pod: str,
    src_wk: str,
    dst_ns: str,
    dst_pod: str,
    dst_wk: str,
    dst_port: int,
    tcp_flags: tuple[int, ...] = (),
    http_code: int = 0,
    drop_reason_desc: int = 0,
    is_reply: bool | None = None,
    dns_query: str = "",
    dns_rcode: int = 0,
) -> bytes:
    from reliaforge_plugins.plugins.observability.hubble import (
        encode_bool_field,
        encode_bytes_field,
        encode_string_field,
        encode_tag,
        encode_uint64_field,
        encode_varint,
    )

    ts_msg = encode_uint64_field(1, 1732708800) + encode_uint64_field(2, 500_000_000)
    ip_msg = encode_string_field(1, "198.51.100.10") + encode_string_field(2, "203.0.113.20")
    if dns_query:
        udp_msg = encode_uint64_field(1, 53 if is_reply else 41234) + encode_uint64_field(
            2, 41234 if is_reply else dst_port
        )
        l4_msg = encode_bytes_field(2, udp_msg)
    else:
        flags_msg = b"".join(encode_bool_field(bit, True) for bit in tcp_flags)
        tcp_msg = encode_uint64_field(1, dst_port if is_reply else 45123) + encode_uint64_field(
            2, 45123 if is_reply else dst_port
        )
        if flags_msg:
            tcp_msg += encode_bytes_field(3, flags_msg)
        l4_msg = encode_bytes_field(1, tcp_msg)

    def _ep(ns: str, pod: str, wk: str) -> bytes:
        wk_msg = encode_string_field(1, wk) + encode_string_field(2, "Deployment")
        return (
            encode_uint64_field(1, 10)
            + encode_uint64_field(2, 100)
            + encode_string_field(3, ns)
            + encode_string_field(4, f"k8s:app={wk}")
            + encode_string_field(5, pod)
            + (encode_bytes_field(6, wk_msg) if wk else b"")
            + encode_string_field(7, "default")
        )

    parts = [
        encode_bytes_field(1, ts_msg),
        encode_uint64_field(2, verdict),
        encode_bytes_field(5, ip_msg),
        encode_bytes_field(6, l4_msg),
        encode_bytes_field(8, _ep(src_ns, src_pod, src_wk)),
        encode_bytes_field(9, _ep(dst_ns, dst_pod, dst_wk)),
        encode_string_field(11, "worker-node-1"),
        encode_uint64_field(22, 2),
        encode_uint64_field(25, drop_reason_desc),
        encode_string_field(34, uuid_str),
        encode_tag(120, 1) + b"\x00" * 8,
        encode_tag(121, 5) + b"\x00" * 4,
    ]
    if http_code > 0:
        http_msg = (
            encode_uint64_field(1, http_code)
            + encode_string_field(2, "GET")
            + encode_string_field(3, "/api/orders")
        )
        l7_msg = encode_uint64_field(1, 2) + encode_bytes_field(101, http_msg)
        parts.append(encode_bytes_field(15, l7_msg))
    if dns_query:
        dns_msg = (
            encode_string_field(1, dns_query)
            + encode_uint64_field(6, dns_rcode)
            + encode_string_field(7, "A")
        )
        l7_msg = encode_uint64_field(1, 2 if is_reply else 1) + encode_bytes_field(100, dns_msg)
        parts.append(encode_bytes_field(15, l7_msg))
    if is_reply is not None:
        parts.append(encode_bytes_field(26, encode_bool_field(1, is_reply)))
    if not drop_reason_desc and verdict == 2:
        parts.append(encode_tag(3, 0) + encode_varint(181))
    flow_msg = b"".join(parts)
    return encode_bytes_field(1, flow_msg) + encode_string_field(1000, "fallback-node")


def test_hubble_protobuf_wire_and_cilium_codecs() -> None:
    from reliaforge_plugins.plugins.observability.hubble import (
        decode_get_flows_response,
        decode_server_status_response,
        decode_varint,
        decode_zigzag,
        encode_bytes_field,
        encode_get_flows_request,
        encode_server_status_request,
        encode_string_field,
        encode_tag,
        encode_uint64_field,
        encode_varint,
        encode_zigzag,
        iter_proto_fields,
    )

    for raw in (0, 1, 127, 128, 16384, 2**32 - 1):
        val, next_pos = decode_varint(encode_varint(raw), 0)
        assert val == raw
        assert next_pos == len(encode_varint(raw))
    for signed in (-1000, -1, 0, 1, 1000):
        assert decode_zigzag(encode_zigzag(signed)) == signed

    with pytest.raises(ValueError, match="Truncated"):
        decode_varint(b"\x80", 0)
    with pytest.raises(ValueError, match="Unsupported protobuf wire type"):
        list(iter_proto_fields(encode_tag(1, 3)))

    assert encode_server_status_request() == b""
    req = encode_get_flows_request(250, follow=True, first=True)
    req_fields = {f: v for f, _, v in iter_proto_fields(req)}
    assert req_fields == {1: 250, 3: 1, 9: 1}

    status_bytes = (
        encode_uint64_field(1, 420)
        + encode_uint64_field(2, 4096)
        + encode_string_field(8, "1.16.0")
    )
    parsed_status = decode_server_status_response(status_bytes)
    assert (parsed_status.num_flows, parsed_status.max_flows, parsed_status.version) == (
        420,
        4096,
        "1.16.0",
    )

    http_resp = decode_get_flows_response(
        _make_proto_flow_payload(
            uuid_str="flow-http-1",
            verdict=1,
            src_ns="payments",
            src_pod="gateway-abc12",
            src_wk="gateway",
            dst_ns="payments",
            dst_pod="checkout-7f9b",
            dst_wk="checkout",
            dst_port=8080,
            tcp_flags=(2, 5),
            http_code=503,
        )
    )
    assert http_resp is not None
    assert http_resp.verdict == "FORWARDED"
    assert http_resp.protocol == "TCP"
    assert http_resp.tcp_flags == ["SYN", "ACK"]
    assert http_resp.http_code == 503
    assert http_resp.l7_summary == "HTTP GET /api/orders -> 503"

    drop_resp = decode_get_flows_response(
        _make_proto_flow_payload(
            uuid_str="flow-drop-1",
            verdict=2,
            src_ns="payments",
            src_pod="web-0",
            src_wk="web",
            dst_ns="data",
            dst_pod="postgres-0",
            dst_wk="postgres",
            dst_port=5432,
            drop_reason_desc=133,
        )
    )
    assert drop_resp is not None
    assert drop_resp.verdict == "DROPPED"
    assert drop_resp.drop_reason == "POLICY_DENIED"

    dns_reply = decode_get_flows_response(
        _make_proto_flow_payload(
            uuid_str="flow-dns-1",
            verdict=1,
            src_ns="kube-system",
            src_pod="coredns-0",
            src_wk="coredns",
            dst_ns="payments",
            dst_pod="api-0",
            dst_wk="api",
            dst_port=53,
            is_reply=True,
            dns_query="missing.example.com.",
            dns_rcode=3,
        )
    )
    assert dns_reply is not None
    assert dns_reply.is_reply is True
    assert dns_reply.dns_rcode == 3
    assert dns_reply.l7_summary == "DNS A missing.example.com (NXDOMAIN)"

    # Non-flow notification (field 1 missing) returns None cleanly
    assert decode_get_flows_response(encode_bytes_field(2, b"\x08\x01")) is None


def _grpc_frame_bytes(payload: bytes) -> bytes:
    import struct

    return struct.pack(">BI", 0, len(payload)) + payload


async def _dispatch_h2_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    conn: Any,
    stream_id: int,
    req_path: str,
    fail_status: str,
    stream_blob: bytes,
    window_updates_seen: list[int],
) -> None:
    from reliaforge_plugins.plugins.observability.hubble import (
        encode_string_field,
        encode_uint64_field,
    )

    conn.send_headers(stream_id, [(":status", "200"), ("content-type", "application/grpc")])
    if fail_status != "0":
        conn.send_headers(
            stream_id,
            [("grpc-status", fail_status), ("grpc-message", "denied")],
            end_stream=True,
        )
        return
    if req_path == "/observer.Observer/ServerStatus":
        resp = encode_uint64_field(1, 300) + encode_string_field(8, "1.16.0")
        conn.send_data(stream_id, _grpc_frame_bytes(resp))
        conn.send_headers(stream_id, [("grpc-status", "0")], end_stream=True)
        return
    await _stream_chunks_with_flow_control(
        reader,
        writer,
        conn,
        stream_id,
        stream_blob,
        window_updates_seen,
    )
    conn.send_headers(stream_id, [("grpc-status", "0")], end_stream=True)


async def _serve_h2_connection(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    fail_mode: dict[str, str],
    stream_blob: bytes,
    received_paths: list[str],
    window_updates_seen: list[int],
) -> None:
    import h2.config
    import h2.connection
    import h2.events

    conn = h2.connection.H2Connection(
        config=h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
    )
    conn.initiate_connection()
    writer.write(conn.data_to_send())
    await writer.drain()
    req_path = ""
    req_stream_id: int | None = None
    done = False
    try:
        while not done:
            chunk = await reader.read(65536)
            if not chunk:
                break
            for event in conn.receive_data(chunk):
                if isinstance(event, h2.events.RequestReceived):
                    req_stream_id = event.stream_id
                    headers_map = {str(k): str(v) for k, v in (event.headers or [])}
                    req_path = headers_map.get(":path", "")
                    received_paths.append(req_path)
                elif isinstance(event, h2.events.WindowUpdated) and event.stream_id:
                    window_updates_seen.append(event.delta)
                elif isinstance(event, h2.events.StreamEnded) and req_stream_id is not None:
                    await _dispatch_h2_stream(
                        reader,
                        writer,
                        conn,
                        req_stream_id,
                        req_path,
                        fail_mode["status"],
                        stream_blob,
                        window_updates_seen,
                    )
                    done = True
            out = conn.data_to_send()
            if out:
                writer.write(out)
                await writer.drain()
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def test_hubble_relay_client_h2_grpc_streaming_and_window_updates() -> None:
    from reliaforge_plugins.plugins.observability.hubble import (
        HubbleClientError,
        HubbleRelayClient,
    )

    received_paths: list[str] = []
    window_updates_seen: list[int] = []
    fail_mode = {"status": "0"}

    # Construct >96KB payload (300 flow frames) to force HTTP/2 flow-control WINDOW_UPDATEs
    large_flow = _make_proto_flow_payload(
        uuid_str="flow-stream-" + ("x" * 180),
        verdict=1,
        src_ns="payments",
        src_pod="api-0",
        src_wk="api",
        dst_ns="data",
        dst_pod="postgres-0",
        dst_wk="postgres",
        dst_port=5432,
        tcp_flags=(5,),
    )
    stream_blob = b"".join(_grpc_frame_bytes(large_flow) for _ in range(300))
    assert len(stream_blob) > 90_000

    async def _handle_h2_client(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        await _serve_h2_connection(
            reader,
            writer,
            fail_mode=fail_mode,
            stream_blob=stream_blob,
            received_paths=received_paths,
            window_updates_seen=window_updates_seen,
        )

    server = await asyncio.start_server(_handle_h2_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = HubbleRelayClient(f"grpc://127.0.0.1:{port}", timeout=4.0)
        assert await client.check_health() is True
        flows = await client.get_flows(limit=300)
        assert len(flows) == 300
        assert len(window_updates_seen) >= 1
        assert received_paths == [
            "/observer.Observer/ServerStatus",
            "/observer.Observer/GetFlows",
        ]

        fail_mode["status"] = "7"
        assert await client.check_health() is False
        with pytest.raises(HubbleClientError, match="grpc-status=7"):
            await client.get_flows(limit=10)


async def _stream_chunks_with_flow_control(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    conn: Any,
    stream_id: int,
    blob: bytes,
    window_updates_seen: list[int],
) -> None:
    import h2.events

    offset = 0
    while offset < len(blob):
        avail = conn.local_flow_control_window(stream_id)
        if avail <= 0:
            writer.write(conn.data_to_send())
            await writer.drain()
            chunk = await reader.read(65536)
            if not chunk:
                break
            for event in conn.receive_data(chunk):
                if isinstance(event, h2.events.WindowUpdated) and event.stream_id:
                    window_updates_seen.append(event.delta)
            continue
        step = min(avail, conn.max_outbound_frame_size, len(blob) - offset)
        conn.send_data(stream_id, blob[offset : offset + step])
        offset += step
        out = conn.data_to_send()
        if out:
            writer.write(out)
            await writer.drain()


def test_hubble_flow_map_roles_noise_anomalies_and_filters() -> None:
    from reliaforge_plugins.plugins.observability.hubble import (
        HubbleEndpoint,
        ParsedHubbleFlow,
        build_hubble_flow_map,
    )

    def _flow(
        uid: str,
        *,
        src: HubbleEndpoint,
        dst: HubbleEndpoint,
        verdict: Any = "FORWARDED",
        port: int | None = 8080,
        src_port: int | None = 45000,
        protocol: str = "TCP",
        tcp_flags: list[str] | None = None,
        drop_reason: str | None = None,
        http_code: int | None = None,
        dns_rcode: int | None = None,
        is_reply: bool | None = None,
        dst_names: list[str] | None = None,
    ) -> ParsedHubbleFlow:
        return ParsedHubbleFlow(
            uuid=uid,
            timestamp="2026-11-29T10:00:00.000Z",
            verdict=verdict,
            drop_reason=drop_reason,
            ip_source="198.51.100.5",
            ip_destination="203.0.113.9",
            protocol=protocol,
            source_port=src_port,
            dest_port=port,
            tcp_flags=tcp_flags or [],
            source=src,
            destination=dst,
            source_service=None,
            destination_service=None,
            source_names=[],
            destination_names=dst_names or [],
            node_name="node-1",
            traffic_direction="EGRESS",
            is_reply=is_reply,
            l7_type=None,
            l7_protocol="DNS" if dns_rcode is not None else ("HTTP" if http_code else None),
            l7_summary=None,
            http_code=http_code,
            dns_rcode=dns_rcode,
        )

    world_ep = HubbleEndpoint(identity=2, labels=["reserved:world"])
    traefik_ep = HubbleEndpoint(
        namespace="traefik", pod_name="traefik-0", workloads=[("traefik", "Deployment")]
    )
    checkout_ep = HubbleEndpoint(
        namespace="payments", pod_name="checkout-0", workloads=[("checkout", "Deployment")]
    )
    postgres_ep = HubbleEndpoint(
        namespace="data", pod_name="postgres-0", workloads=[("postgres", "StatefulSet")]
    )
    coredns_ep = HubbleEndpoint(
        namespace="kube-system", pod_name="coredns-0", workloads=[("coredns", "Deployment")]
    )
    prom_ep = HubbleEndpoint(
        namespace="monitoring", pod_name="prometheus-0", workloads=[("prometheus", "StatefulSet")]
    )
    cilium_ep = HubbleEndpoint(
        namespace="kube-system", pod_name="cilium-0", workloads=[("cilium", "DaemonSet")]
    )
    relay_ep = HubbleEndpoint(
        namespace="kube-system",
        pod_name="hubble-relay-0",
        workloads=[("hubble-relay", "Deployment")],
    )

    flows = [
        _flow("f1", src=world_ep, dst=traefik_ep, port=443),
        _flow("f2", src=traefik_ep, dst=checkout_ep, port=8080, http_code=502),
        _flow(
            "f3",
            src=checkout_ep,
            dst=postgres_ep,
            port=5432,
            verdict="DROPPED",
            drop_reason="POLICY_DENIED",
        ),
        _flow(
            "f4",
            src=coredns_ep,
            dst=checkout_ep,
            src_port=53,
            port=51111,
            protocol="UDP",
            dns_rcode=3,
            is_reply=True,
        ),
        _flow("f5", src=checkout_ep, dst=world_ep, port=443, dst_names=["api.example.com"]),
        _flow("f6-noise", src=prom_ep, dst=checkout_ep, port=9090),
        _flow("f7-noise", src=cilium_ep, dst=relay_ep, port=4245),
        # DROPPED system flow must NEVER be hidden as system noise
        _flow(
            "f8-sys-drop",
            src=cilium_ep,
            dst=relay_ep,
            port=4245,
            verdict="DROPPED",
            drop_reason="POLICY_DENY",
        ),
    ]

    resp = build_hubble_flow_map(flows, hide_system_noise=True)
    assert resp.configured is True
    assert resp.source == "hubble"
    assert resp.summary.hidden_noise_flows == 2
    assert resp.summary.total_flows == 6
    assert resp.summary.dropped == 2
    assert resp.summary.anomalies == 4
    assert "payments" in resp.namespaces

    nodes_by_id = {n.id: n for n in resp.nodes}
    assert nodes_by_id["ext:world"].role == "ingress"
    assert nodes_by_id["traefik/traefik"].role == "ingress"
    assert nodes_by_id["payments/checkout"].role == "service"
    assert nodes_by_id["data/postgres"].role == "external"
    assert nodes_by_id["kube-system/coredns"].role == "external"
    assert nodes_by_id["ext:api.example.com"].role == "external"

    # Reply DNS NXDOMAIN folded onto logical payments/checkout -> kube-system/coredns edge port 53
    edges_by_id = {e.id: e for e in resp.edges}
    dns_edge = edges_by_id["payments/checkout->kube-system/coredns:UDP"]
    assert dns_edge.ports == [53]
    assert dns_edge.health == "warning"
    assert edges_by_id["payments/checkout->data/postgres:TCP"].health == "dropped"
    assert edges_by_id["payments/checkout->data/postgres:TCP"].top_drop_reason == "POLICY_DENIED"

    unfiltered = build_hubble_flow_map(flows, hide_system_noise=False)
    assert unfiltered.summary.hidden_noise_flows == 0
    assert unfiltered.summary.total_flows == 8

    dropped_only = build_hubble_flow_map(flows, verdict="dropped", hide_system_noise=True)
    assert dropped_only.summary.total_flows == 2
    assert all(f.verdict == "DROPPED" for f in dropped_only.recent_flows)

    ns_filtered = build_hubble_flow_map(flows, namespace="data", hide_system_noise=True)
    assert ns_filtered.summary.total_flows == 1
    assert "payments" in ns_filtered.namespaces


async def test_observability_flows_map_endpoint_hubble_and_k8s_tempo_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from reliaforge_plugins.plugins.observability.hubble import HubbleEndpoint, ParsedHubbleFlow

    _clear_obs_urls(monkeypatch)
    empty_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(PLUGINS_ROOT),
        plugin_entry_points=False,
        enabled_plugins=["observability"],
    )
    with TestClient(create_app(empty_settings)) as client:
        res = client.get("/api/v1/plugins/observability/flows/map")
        assert res.status_code == 200
        assert res.json()["configured"] is False
        assert res.json()["source"] == "none"

    class _FakeHubbleClient:
        def __init__(self, *, fail: bool = False) -> None:
            self.fail = fail

        async def check_health(self) -> bool:
            return not self.fail

        async def get_flows(self, limit: int = 1500) -> list[ParsedHubbleFlow]:
            _ = limit
            if self.fail:
                raise TimeoutError("hubble timed out")
            return [
                ParsedHubbleFlow(
                    uuid="f-100",
                    timestamp="2026-11-29T10:00:00.000Z",
                    verdict="FORWARDED",
                    drop_reason=None,
                    ip_source="198.51.100.1",
                    ip_destination="203.0.113.2",
                    protocol="TCP",
                    source_port=40000,
                    dest_port=8080,
                    tcp_flags=["ACK"],
                    source=HubbleEndpoint(namespace="payments", workloads=[("web", "Deployment")]),
                    destination=HubbleEndpoint(
                        namespace="payments", workloads=[("api", "Deployment")]
                    ),
                    source_service=None,
                    destination_service=None,
                    source_names=[],
                    destination_names=[],
                    node_name="node-1",
                    traffic_direction="EGRESS",
                    is_reply=False,
                    l7_type=None,
                    l7_protocol="HTTP",
                    l7_summary="HTTP GET /health -> 200",
                    http_code=200,
                    dns_rcode=None,
                )
            ]

    monkeypatch.setenv(
        "RELIAFORGE_OBSERVABILITY_HUBBLE_RELAY_URL", "hubble-relay.kube-system.svc:80"
    )
    app = create_app(empty_settings)
    with TestClient(app) as client:
        obs_plugin = app.state.plugin_manager._records["observability"].instance
        assert obs_plugin is not None
        fake = _FakeHubbleClient()
        obs_plugin.set_hubble_client(fake)
        status_body = client.get("/api/v1/plugins/observability/status").json()
        assert status_body["hubble"] == {"configured": True, "healthy": True}

        map_body = client.get("/api/v1/plugins/observability/flows/map").json()
        assert map_body["configured"] is True
        assert map_body["source"] == "hubble"
        assert map_body["summary"]["total_flows"] == 1
        assert map_body["error"] is None

        fake.fail = True
        err_body = client.get("/api/v1/plugins/observability/flows/map").json()
        assert err_body["configured"] is True
        assert err_body["source"] == "hubble"
        assert "TimeoutError" in (err_body["error"] or "")

    # Fallback mode: K8s workloads + network + Tempo traces
    _clear_obs_urls(monkeypatch)
    monkeypatch.setenv("RELIAFORGE_OBSERVABILITY_TEMPO_URL", "https://tempo.example.com")
    fallback_root = tmp_path / "fallback"
    _copy_observability_plugin(fallback_root)
    kube_dir = fallback_root / "kubernetes"
    kube_dir.mkdir(parents=True)
    (kube_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "kubernetes",
                "name": "kubernetes",
                "version": "1.0.0",
                "description": "Stub kube",
                "api_version": "v1",
                "entrypoint": "plugin:Plugin",
                "dependencies": [],
                "capabilities": ["kubernetes.inventory"],
            }
        ),
        encoding="utf-8",
    )
    (kube_dir / "__init__.py").write_text("", encoding="utf-8")
    (kube_dir / "plugin.py").write_text(
        """from __future__ import annotations
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth

class _StubKube:
    async def list_workloads(self, *, namespace: str | None = None) -> dict[str, object]:
        _ = namespace
        return {
            "workloads": [
                {"kind": "Deployment", "namespace": "prod", "name": "checkout", "status": "healthy"}
            ]
        }

    async def get_network(self, *, namespace: str | None = None) -> dict[str, object]:
        _ = namespace
        return {
            "services": [{"namespace": "prod", "name": "checkout", "ports": ["8080/TCP"]}],
            "http_routes": [
                {
                    "namespace": "prod",
                    "name": "checkout",
                    "hostnames": ["pay.example.com"],
                    "gateways": ["kube-system/gw"],
                    "accepted": True,
                }
            ],
        }

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        assert self.context is not None
        self.context.register_service("kubernetes.inventory", _StubKube())
    async def _on_start(self) -> None: return None
    async def _on_stop(self) -> None: return None
    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY)
""",
        encoding="utf-8",
    )
    fb_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(fallback_root),
        plugin_entry_points=False,
        enabled_plugins=["kubernetes", "observability"],
    )
    base_handler = _build_full_handler([], [])
    with patch.object(
        shared_http, "build_async_client", side_effect=_mock_client_factory(base_handler)
    ):
        with TestClient(create_app(fb_settings)) as client:
            fb_res = client.get("/api/v1/plugins/observability/flows/map")
            assert fb_res.status_code == 200
            fb_body = fb_res.json()
            assert fb_body["configured"] is True
            assert fb_body["source"] == "k8s_tempo"
            node_ids = {n["id"] for n in fb_body["nodes"]}
            assert "ingress:prod/checkout" in node_ids
            assert "prod/checkout" in node_ids
            assert any(e["source"] == "ingress:prod/checkout" for e in fb_body["edges"])


def test_observability_logs_start_end_detected_level_and_noise_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    captured: list[dict[str, str]] = []
    label_mode = {"labels": ["namespace", "pod"]}
    base_handler = _build_full_handler([], [])

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "loki.example.com":
            if request.url.path == "/loki/api/v1/labels":
                return httpx.Response(200, json={"status": "success", "data": label_mode["labels"]})
            if request.url.path == "/loki/api/v1/query_range":
                captured.append(dict(request.url.params))
        return await base_handler(request)

    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        app = create_app(_v3_app_settings())
        with TestClient(app) as client:
            res = client.get(
                "/api/v1/plugins/observability/logs/query",
                params={
                    "namespace": "prod",
                    "level": "errors_warnings",
                    "exclude_noise": "true",
                    "start": "1732705200",
                    "end": "2024-11-27T11:10:00Z",
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert "level=" not in body["query"].split("}", 1)[0]
            assert '!= "kube-probe"' in body["query"]
            assert (
                '| detected_level=~"(?i)(error|err|fatal|critical|warn|warning)"' in body["query"]
            )
            assert captured[0]["start"] == "1732705200000000000"
            assert captured[0]["end"] == "1732705800000000000"
            first_bucket = body["volume_buckets"][0]
            assert first_bucket["end_timestamp"] is not None
            assert first_bucket["end_timestamp"] > first_bucket["timestamp"]

            # Invalid / inverted window rejected with 422
            bad_window = client.get(
                "/api/v1/plugins/observability/logs/query",
                params={"start": "1732706000", "end": "1732705000"},
            )
            assert bad_window.status_code == 422
            bad_ts = client.get(
                "/api/v1/plugins/observability/logs/query",
                params={"start": "not-a-timestamp"},
            )
            assert bad_ts.status_code == 422

            # When Loki indexes 'level' as stream label, refresh cache via /logs/labels
            label_mode["labels"] = ["namespace", "pod", "level"]
            assert client.get("/api/v1/plugins/observability/logs/labels").status_code == 200
            stream_res = client.get(
                "/api/v1/plugins/observability/logs/query",
                params={"namespace": "prod", "level": "warn", "start": "1732705200000"},
            )
            assert stream_res.status_code == 200
            assert 'level="warn"' in stream_res.json()["query"].split("}", 1)[0]


def test_observability_wave_c_metrics_rules_alerts_and_job_correlation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_all_obs_env(monkeypatch, read_only="true")
    base_handler = _build_full_handler([], [])

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "prometheus.example.com":
            if request.url.path == "/api/v1/query_range":
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "resultType": "matrix",
                            "result": [
                                {
                                    "metric": {},
                                    "values": [[1732708500, "42.0"], [1732708800, "43.0"]],
                                }
                            ],
                        },
                    },
                )
            if request.url.path == "/api/v1/rules":
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "groups": [
                                {
                                    "name": "g1",
                                    "rules": [
                                        {
                                            "type": "alerting",
                                            "name": "Watchdog",
                                            "state": "firing",
                                            "query": "vector(1)",
                                            "labels": {"severity": "none"},
                                        },
                                        {
                                            "type": "alerting",
                                            "name": "InfoInhibitor",
                                            "state": "firing",
                                            "query": "vector(1)",
                                            "labels": {"severity": "warning"},
                                        },
                                        {
                                            "type": "alerting",
                                            "name": "RealOutage",
                                            "state": "firing",
                                            "query": "up == 0",
                                            "labels": {"severity": "critical"},
                                        },
                                        {
                                            "type": "alerting",
                                            "name": "DiskWarn",
                                            "state": "inactive",
                                            "query": "disk > 80",
                                            "labels": {"severity": "warning"},
                                        },
                                    ],
                                }
                            ]
                        },
                    },
                )
        return await base_handler(request)

    with patch.object(shared_http, "build_async_client", side_effect=_mock_client_factory(handler)):
        with TestClient(create_app(_v3_app_settings())) as client:
            cpu_explore = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'},
            )
            assert cpu_explore.status_code == 200
            assert cpu_explore.json()["series"][0]["name"] == "Node CPU"

            custom_explore = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "sum(custom_metric_total)"},
            )
            assert custom_explore.json()["series"][0]["name"] == "custom_metric_total"

            literal_explore = client.get(
                "/api/v1/plugins/observability/metrics/explore",
                params={"query": "1 + 1"},
            )
            assert literal_explore.json()["series"][0]["name"] == "PromQL Result"

            rules = client.get("/api/v1/plugins/observability/alerts/rules").json()
            assert rules["firing_count"] == 1
            assert rules["meta_firing_count"] == 2
            assert [(r["name"], r["is_meta"]) for r in rules["rules"]] == [
                ("RealOutage", False),
                ("DiskWarn", False),
                ("InfoInhibitor", True),
                ("Watchdog", True),
            ]

    # Correlation via job_name when exporter pod (kube-state-metrics-*) is not in scoped namespace
    corr_root = tmp_path / "job_corr"
    _copy_observability_plugin(corr_root)
    kube_dir = corr_root / "kubernetes"
    kube_dir.mkdir(parents=True)
    (kube_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "kubernetes",
                "name": "kubernetes",
                "version": "1.0.0",
                "description": "Stub kube",
                "api_version": "v1",
                "entrypoint": "plugin:Plugin",
                "dependencies": [],
                "capabilities": ["kubernetes.inventory"],
            }
        ),
        encoding="utf-8",
    )
    (kube_dir / "__init__.py").write_text("", encoding="utf-8")
    (kube_dir / "plugin.py").write_text(
        """from __future__ import annotations
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth

class _JobKube:
    async def list_pods(self, *, namespace: str | None = None) -> list[dict[str, object]]:
        _ = namespace
        return [
            {"namespace": "payments", "name": "api-0", "phase": "Running", "ready": "1/1"},
            {
                "namespace": "payments",
                "name": "nightly-etl-9xk2p",
                "phase": "Failed",
                "ready": "0/1",
                "restarts": 1,
            },
        ]

class Plugin(BasePlugin):
    async def _on_initialize(self) -> None:
        assert self.context is not None
        self.context.register_service("kubernetes.inventory", _JobKube())
    async def _on_start(self) -> None: return None
    async def _on_stop(self) -> None: return None
    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.HEALTHY)
""",
        encoding="utf-8",
    )
    corr_settings = AppSettings(
        environment="test",
        host="127.0.0.1",
        auth_mode="development",
        plugin_paths=str(corr_root),
        plugin_entry_points=False,
        enabled_plugins=["kubernetes", "observability"],
    )
    with TestClient(create_app(corr_settings)) as client:
        corr = client.get(
            "/api/v1/plugins/observability/alerts/correlate",
            params={
                "alertname": "KubeJobFailed",
                "namespace": "payments",
                "pod": "kube-state-metrics-789ab",
                "job_name": "nightly-etl",
            },
        )
        assert corr.status_code == 200
        assert corr.json()["kubernetes"]["pod"] == "nightly-etl-9xk2p"
