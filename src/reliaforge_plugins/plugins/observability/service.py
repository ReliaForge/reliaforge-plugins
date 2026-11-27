"""Observability service backing Loki logs, Prometheus metrics, and Alertmanager silences."""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)

from .logql import ALLOWED_LOG_RANGES, LABEL_NAME_PATTERN, build_logql_query
from .models import (
    AlertItem,
    AlertsResponse,
    BackendStatus,
    CreateSilencePreviewRequest,
    DeepLink,
    LogLabelsResponse,
    LogLabelValuesResponse,
    LogQueryResponse,
    LokiLogEntry,
    MetricCard,
    MetricSeriesPoint,
    MetricsSummaryResponse,
    ObsActionExecuteResponse,
    ObsActionPreviewResponse,
    ObservabilityStatusResponse,
    ReadSilenceMatcher,
    SilenceItem,
    SilenceMatcher,
)
from .settings import ObservabilitySettings

_SILENCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_META_ALERT_NAMES = frozenset({"Watchdog", "InfoInhibitor"})


@dataclass(frozen=True)
class _CuratedMetricSpec:
    metric_id: str
    label: str
    instant_query: str
    range_query: str
    unit: Literal["percent", "count"]
    warn_threshold: float
    danger_threshold: float


_CURATED_METRICS: tuple[_CuratedMetricSpec, ...] = (
    _CuratedMetricSpec(
        metric_id="node_cpu",
        label="Node CPU",
        instant_query='100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
        range_query='100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
        unit="percent",
        warn_threshold=75.0,
        danger_threshold=90.0,
    ),
    _CuratedMetricSpec(
        metric_id="node_memory",
        label="Node Memory",
        instant_query=(
            "100 * (1 - sum(node_memory_MemAvailable_bytes) / sum(node_memory_MemTotal_bytes))"
        ),
        range_query=(
            "100 * (1 - sum(node_memory_MemAvailable_bytes) / sum(node_memory_MemTotal_bytes))"
        ),
        unit="percent",
        warn_threshold=80.0,
        danger_threshold=92.0,
    ),
    _CuratedMetricSpec(
        metric_id="pod_restarts",
        label="Pod Restarts (1h)",
        instant_query="sum(increase(kube_pod_container_status_restarts_total[1h]))",
        range_query="sum(increase(kube_pod_container_status_restarts_total[1h]))",
        unit="count",
        warn_threshold=1.0,
        danger_threshold=5.0,
    ),
    _CuratedMetricSpec(
        metric_id="http_error_ratio",
        label="HTTP 5xx Ratio",
        instant_query=(
            '100 * ((sum(rate(http_requests_total{status=~"5.."}[5m])) or vector(0)) '
            "/ (sum(rate(http_requests_total[5m])) > 0) or vector(0))"
        ),
        range_query=(
            '100 * ((sum(rate(http_requests_total{status=~"5.."}[5m])) or vector(0)) '
            "/ (sum(rate(http_requests_total[5m])) > 0) or vector(0))"
        ),
        unit="percent",
        warn_threshold=1.0,
        danger_threshold=5.0,
    ),
)


class ObservabilityServiceError(Exception):
    """Domain error mapped cleanly to HTTP responses by the router."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _format_loki_timestamp(ns_raw: object) -> str:
    try:
        ns = int(str(ns_raw))
    except ValueError:
        return str(ns_raw)
    seconds, rem_ns = divmod(ns, 1_000_000_000)
    dt = datetime.fromtimestamp(seconds, tz=UTC).replace(microsecond=rem_ns // 1000)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_loki_entries(
    payload: dict[str, Any],
    *,
    direction: str,
    limit: int,
) -> list[LokiLogEntry]:
    data = _as_dict(payload.get("data"))
    streams = data.get("result")
    if not isinstance(streams, list):
        return []
    sortable: list[tuple[int, LokiLogEntry]] = []
    for stream_raw in streams:
        stream_obj = _as_dict(stream_raw)
        raw_labels = _as_dict(stream_obj.get("stream"))
        labels = {str(k): str(v) for k, v in raw_labels.items()}
        values = stream_obj.get("values")
        if not isinstance(values, list):
            continue
        for pair in values:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            ts_raw, line_raw = pair[0], pair[1]
            try:
                ts_ns = int(str(ts_raw))
            except ValueError:
                ts_ns = 0
            sortable.append(
                (
                    ts_ns,
                    LokiLogEntry(
                        timestamp=_format_loki_timestamp(ts_raw),
                        line=str(line_raw),
                        labels=labels,
                    ),
                )
            )
    sortable.sort(key=lambda item: item[0], reverse=(direction == "backward"))
    return [entry for _, entry in sortable[:limit]]


def _extract_instant_scalar(payload: dict[str, Any]) -> float | None:
    data = _as_dict(payload.get("data"))
    results = data.get("result")
    if not isinstance(results, list) or not results:
        return None
    first = _as_dict(results[0])
    value_pair = first.get("value")
    if not isinstance(value_pair, (list, tuple)) or len(value_pair) < 2:
        return None
    try:
        numeric = float(value_pair[1])
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def _extract_range_series(payload: dict[str, Any]) -> list[MetricSeriesPoint]:
    data = _as_dict(payload.get("data"))
    results = data.get("result")
    if not isinstance(results, list) or not results:
        return []
    first = _as_dict(results[0])
    raw_values = first.get("values")
    if not isinstance(raw_values, list):
        return []
    points: list[MetricSeriesPoint] = []
    for pair in raw_values:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        try:
            ts = int(float(pair[0]))
            val = float(pair[1])
        except (TypeError, ValueError):
            continue
        if math.isfinite(val):
            points.append(MetricSeriesPoint(time=ts, value=round(val, 2)))
    return points


def _format_metric_card(
    spec: _CuratedMetricSpec,
    instant_value: float | None,
    series: list[MetricSeriesPoint],
) -> MetricCard:
    if instant_value is None:
        return MetricCard(
            id=spec.metric_id,
            label=spec.label,
            value="N/A",
            tone="neutral",
            series=series,
        )
    if spec.unit == "percent":
        formatted = f"{instant_value:.1f}%"
    else:
        formatted = f"{instant_value:.0f}"
    tone: Literal["healthy", "warning", "danger", "neutral"] = "healthy"
    if instant_value >= spec.danger_threshold:
        tone = "danger"
    elif instant_value >= spec.warn_threshold:
        tone = "warning"
    return MetricCard(
        id=spec.metric_id,
        label=spec.label,
        value=formatted,
        tone=tone,
        series=series,
    )


def _is_meta_alert(alertname: str, severity: str) -> bool:
    return alertname in _META_ALERT_NAMES or severity.strip().lower() == "none"


def _analyze_alertmanager_alerts(raw: object) -> tuple[list[AlertItem], int, int, int]:
    if not isinstance(raw, list):
        return [], 0, 0, 0
    alerts: list[AlertItem] = []
    firing_count = 0
    silenced_count = 0
    meta_count = 0
    for item in raw:
        obj = _as_dict(item)
        labels = {str(k): str(v) for k, v in _as_dict(obj.get("labels")).items()}
        annotations = _as_dict(obj.get("annotations"))
        status_block = _as_dict(obj.get("status"))
        alertname = labels.get("alertname", "UnknownAlert")
        severity = labels.get("severity", "unknown")
        state = str(status_block.get("state") or "active")
        is_meta = _is_meta_alert(alertname, severity)
        alerts.append(
            AlertItem(
                fingerprint=str(obj.get("fingerprint") or ""),
                alertname=alertname,
                severity=severity,
                namespace=labels.get("namespace", ""),
                state=state,
                summary=str(annotations.get("summary") or annotations.get("description") or ""),
                starts_at=str(obj.get("startsAt") or ""),
                labels=labels,
                is_meta=is_meta,
            )
        )
        if is_meta:
            meta_count += 1
            continue
        if state == "active":
            firing_count += 1
        silenced_by = status_block.get("silencedBy")
        if isinstance(silenced_by, list) and len(silenced_by) > 0:
            silenced_count += 1
    return alerts, firing_count, silenced_count, meta_count


def _parse_alertmanager_silences(raw: object) -> list[SilenceItem]:
    if not isinstance(raw, list):
        return []
    silences: list[SilenceItem] = []
    for item in raw:
        obj = _as_dict(item)
        status_block = _as_dict(obj.get("status"))
        raw_matchers = obj.get("matchers")
        matchers: list[ReadSilenceMatcher] = []
        if isinstance(raw_matchers, list):
            for matcher_raw in raw_matchers:
                m = _as_dict(matcher_raw)
                name = str(m.get("name") or "")
                value = str(m.get("value") if m.get("value") is not None else "")
                if name:
                    matchers.append(
                        ReadSilenceMatcher(
                            name=name,
                            value=value,
                            is_regex=bool(m.get("isRegex", m.get("is_regex", False))),
                            is_equal=bool(m.get("isEqual", m.get("is_equal", True))),
                        )
                    )
        silences.append(
            SilenceItem(
                id=str(obj.get("id") or ""),
                created_by=str(obj.get("createdBy") or ""),
                comment=str(obj.get("comment") or ""),
                starts_at=str(obj.get("startsAt") or ""),
                ends_at=str(obj.get("endsAt") or ""),
                state=str(status_block.get("state") or "active"),
                matchers=matchers,
            )
        )
    return silences


def _silence_target_label(matchers: list[SilenceMatcher]) -> str:
    joined = ", ".join(f"{m.name}{'=~' if m.is_regex else '='}{m.value}" for m in matchers)
    return joined[:253] + "..." if len(joined) > 256 else joined


class ObservabilityService:
    """Orchestrates optional Prometheus, Loki, and Alertmanager backends."""

    def __init__(self, settings: ObservabilitySettings) -> None:
        self._settings = settings
        self._intents = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, tuple[str, str, dict[str, Any]]] = {}
        self._prom_client: BoundedClient | None = None
        self._loki_client: BoundedClient | None = None
        self._am_client: BoundedClient | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._prom_healthy = False
        self._loki_healthy = False
        self._am_healthy = False

    def set_clients(
        self,
        *,
        prometheus: BoundedClient | None = None,
        loki: BoundedClient | None = None,
        alertmanager: BoundedClient | None = None,
    ) -> None:
        """Replace sub-backend HTTP clients (primarily for deterministic testing)."""

        if prometheus is not None:
            self._prom_client = prometheus
        if loki is not None:
            self._loki_client = loki
        if alertmanager is not None:
            self._am_client = alertmanager

    def _build_client(self, base_url: str) -> BoundedClient:
        raw = shared_http.build_async_client(
            base_url,
            timeout_seconds=self._settings.query_timeout_seconds,
            verify_tls=self._settings.verify_tls,
            ca_bundle_path=self._settings.ca_bundle_path,
            headers={"Accept": "application/json"},
        )
        return BoundedClient(raw, max_concurrency=8)

    async def start(self) -> None:
        """Initialize configured sub-backend clients and start background polling."""

        if self._settings.prometheus_url and self._prom_client is None:
            self._prom_client = self._build_client(self._settings.prometheus_url)
        if self._settings.loki_url and self._loki_client is None:
            self._loki_client = self._build_client(self._settings.loki_url)
        if self._settings.alertmanager_url and self._am_client is None:
            self._am_client = self._build_client(self._settings.alertmanager_url)

        self._prom_healthy = self._prom_client is not None
        self._loki_healthy = self._loki_client is not None
        self._am_healthy = self._am_client is not None

        if any((self._prom_client, self._loki_client, self._am_client)):
            self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """Cancel polling, clear pending intents, and close all HTTP clients."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        self._pending_actions.clear()
        for client in (self._prom_client, self._loki_client, self._am_client):
            if client is not None:
                await client.aclose()
        self._prom_client = None
        self._loki_client = None
        self._am_client = None
        self._prom_healthy = False
        self._loki_healthy = False
        self._am_healthy = False

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot without URLs or hostnames."""

        prom_cfg = self._settings.prometheus_url is not None
        loki_cfg = self._settings.loki_url is not None
        am_cfg = self._settings.alertmanager_url is not None
        any_configured = prom_cfg or loki_cfg or am_cfg

        details: dict[str, bool] = {
            "configured": any_configured,
            "prometheus_configured": prom_cfg,
            "prometheus_healthy": self._prom_healthy if prom_cfg else False,
            "loki_configured": loki_cfg,
            "loki_healthy": self._loki_healthy if loki_cfg else False,
            "alertmanager_configured": am_cfg,
            "alertmanager_healthy": self._am_healthy if am_cfg else False,
        }
        if not any_configured:
            return PluginHealth(status=HealthStatus.DEGRADED, details=details)

        all_healthy = (
            (not prom_cfg or self._prom_healthy)
            and (not loki_cfg or self._loki_healthy)
            and (not am_cfg or self._am_healthy)
        )
        return PluginHealth(
            status=HealthStatus.HEALTHY if all_healthy else HealthStatus.DEGRADED,
            details=details,
        )

    async def _probe_backend(self, client: BoundedClient | None, path: str) -> bool:
        if client is None:
            return False
        try:
            response = await client.get(path)
        except (httpx.HTTPError, ValueError):
            return False
        return 200 <= response.status_code < 300

    async def poll_health_once(self) -> None:
        """Probe all configured sub-backends concurrently and update cached flags."""

        prom_ok, loki_ok, am_ok = await asyncio.gather(
            self._probe_backend(self._prom_client, "/-/ready"),
            self._probe_backend(self._loki_client, "/ready"),
            self._probe_backend(self._am_client, "/-/ready"),
        )
        if self._prom_client is not None:
            self._prom_healthy = prom_ok
        if self._loki_client is not None:
            self._loki_healthy = loki_ok
        if self._am_client is not None:
            self._am_healthy = am_ok

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_health_once()
            except Exception:
                if self._prom_client is not None:
                    self._prom_healthy = False
                if self._loki_client is not None:
                    self._loki_healthy = False
                if self._am_client is not None:
                    self._am_healthy = False
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def get_status(self) -> ObservabilityStatusResponse:
        """Probe configured backends and return sub-backend statuses plus deep links."""

        await self.poll_health_once()
        links: list[DeepLink] = []
        if self._settings.grafana_url:
            links.append(DeepLink(label="Grafana", href=self._settings.grafana_url))
        if self._settings.tempo_url:
            links.append(DeepLink(label="Tempo", href=self._settings.tempo_url))
        return ObservabilityStatusResponse(
            prometheus=BackendStatus(
                configured=self._settings.prometheus_url is not None,
                healthy=self._prom_healthy if self._settings.prometheus_url else False,
            ),
            loki=BackendStatus(
                configured=self._settings.loki_url is not None,
                healthy=self._loki_healthy if self._settings.loki_url else False,
            ),
            alertmanager=BackendStatus(
                configured=self._settings.alertmanager_url is not None,
                healthy=self._am_healthy if self._settings.alertmanager_url else False,
            ),
            links=links,
        )

    async def get_log_labels(self) -> LogLabelsResponse:
        """Return available Loki stream label names."""

        client = self._require_loki()
        payload = await self._request_json(client, "GET", "/loki/api/v1/labels")
        raw_labels = payload.get("data")
        labels = [str(item) for item in raw_labels] if isinstance(raw_labels, list) else []
        self._loki_healthy = True
        return LogLabelsResponse(labels=labels)

    async def get_log_label_values(self, label_name: str) -> LogLabelValuesResponse:
        """Return values for a validated Loki stream label."""

        if LABEL_NAME_PATTERN.fullmatch(label_name) is None:
            raise ObservabilityServiceError(status.HTTP_400_BAD_REQUEST, "Invalid Loki label name")
        client = self._require_loki()
        payload = await self._request_json(
            client,
            "GET",
            f"/loki/api/v1/label/{quote(label_name, safe='')}/values",
        )
        raw_values = payload.get("data")
        values = [str(item) for item in raw_values] if isinstance(raw_values, list) else []
        self._loki_healthy = True
        return LogLabelValuesResponse(label=label_name, values=values)

    async def query_logs(
        self,
        *,
        namespace: str | None,
        app: str | None,
        pod: str | None,
        search: str | None,
        level: str | None,
        time_range: str,
        limit: int | None,
        direction: Literal["backward", "forward"],
    ) -> LogQueryResponse:
        """Validate bounds, construct a safe literal LogQL query, and query Loki."""

        if time_range not in ALLOWED_LOG_RANGES:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"Unsupported log range: {time_range}",
            )
        effective_limit = min(200, self._settings.max_log_limit) if limit is None else limit
        if effective_limit < 1 or effective_limit > self._settings.max_log_limit:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"limit must be between 1 and {self._settings.max_log_limit}",
            )
        client = self._require_loki()
        query = build_logql_query(
            namespace=namespace,
            app=app,
            pod=pod,
            level=level,
            search=search,
        )
        end_dt = datetime.now(UTC)
        start_dt = end_dt - ALLOWED_LOG_RANGES[time_range]
        params = {
            "query": query,
            "start": str(int(start_dt.timestamp() * 1_000_000_000)),
            "end": str(int(end_dt.timestamp() * 1_000_000_000)),
            "limit": str(effective_limit),
            "direction": direction,
        }
        payload = await self._request_json(client, "GET", "/loki/api/v1/query_range", params=params)
        self._loki_healthy = True
        entries = _parse_loki_entries(payload, direction=direction, limit=effective_limit)
        return LogQueryResponse(query=query, entries=entries)

    async def get_metrics_summary(self) -> MetricsSummaryResponse:
        """Run curated safe Prometheus instant and range queries."""

        if self._settings.prometheus_url is None or self._prom_client is None:
            return MetricsSummaryResponse(configured=False, cards=[])

        now = datetime.now(UTC)
        start = now - timedelta(hours=1)
        cards = await asyncio.gather(
            *(
                self._fetch_metric_card(self._prom_client, spec, start=start, end=now)
                for spec in _CURATED_METRICS
            )
        )
        self._prom_healthy = True
        return MetricsSummaryResponse(configured=True, cards=list(cards))

    async def _fetch_metric_card(
        self,
        client: BoundedClient,
        spec: _CuratedMetricSpec,
        *,
        start: datetime,
        end: datetime,
    ) -> MetricCard:
        instant_payload, range_payload = await asyncio.gather(
            self._request_json(
                client,
                "GET",
                "/api/v1/query",
                params={"query": spec.instant_query},
                backend="prometheus",
            ),
            self._request_json(
                client,
                "GET",
                "/api/v1/query_range",
                params={
                    "query": spec.range_query,
                    "start": str(int(start.timestamp())),
                    "end": str(int(end.timestamp())),
                    "step": "300",
                },
                backend="prometheus",
            ),
        )
        return _format_metric_card(
            spec,
            _extract_instant_scalar(instant_payload),
            _extract_range_series(range_payload),
        )

    async def get_alerts(self) -> AlertsResponse:
        """Fetch active alerts and silences from Alertmanager."""

        if self._settings.alertmanager_url is None or self._am_client is None:
            return AlertsResponse(
                configured=False,
                read_only=self._settings.read_only,
                firing_count=0,
                silenced_count=0,
                meta_count=0,
                alerts=[],
                silences=[],
            )
        alerts_raw, silences_raw = await asyncio.gather(
            self._request_raw_json(
                self._am_client,
                "GET",
                "/api/v2/alerts",
                backend="alertmanager",
            ),
            self._request_raw_json(
                self._am_client,
                "GET",
                "/api/v2/silences",
                backend="alertmanager",
            ),
        )
        self._am_healthy = True
        alerts, firing_count, silenced_count, meta_count = _analyze_alertmanager_alerts(alerts_raw)
        return AlertsResponse(
            configured=True,
            read_only=self._settings.read_only,
            firing_count=firing_count,
            silenced_count=silenced_count,
            meta_count=meta_count,
            alerts=alerts,
            silences=_parse_alertmanager_silences(silences_raw),
        )

    async def _fetch_analyzed_alerts(self) -> tuple[list[AlertItem], int, int, int] | None:
        if self._settings.alertmanager_url is None or self._am_client is None:
            return None
        raw_alerts = await self._request_raw_json(
            self._am_client,
            "GET",
            "/api/v2/alerts",
            backend="alertmanager",
        )
        self._am_healthy = True
        return _analyze_alertmanager_alerts(raw_alerts)

    async def get_alert_counts(self) -> dict[str, int | bool]:
        """Capability method consumed by infra_overview (observability.alerts)."""

        analyzed = await self._fetch_analyzed_alerts()
        if analyzed is None:
            return {"configured": False, "firing": 0, "silenced": 0, "meta": 0}
        _, firing, silenced, meta = analyzed
        return {"configured": True, "firing": firing, "silenced": silenced, "meta": meta}

    async def get_alert_summary(self) -> dict[str, Any]:
        """Extended summary returning counts and active non-meta alerts for infra_overview."""

        analyzed = await self._fetch_analyzed_alerts()
        if analyzed is None:
            return {
                "configured": False,
                "firing": 0,
                "silenced": 0,
                "meta": 0,
                "active_alerts": [],
            }
        alerts, firing, silenced, meta = analyzed
        return {
            "configured": True,
            "firing": firing,
            "silenced": silenced,
            "meta": meta,
            "active_alerts": [
                alert.model_dump()
                for alert in alerts
                if not alert.is_meta and alert.state == "active"
            ],
        }

    def preview_create_silence(
        self,
        *,
        req: CreateSilencePreviewRequest,
        actor: str,
        plugin: object,
    ) -> ObsActionPreviewResponse:
        """Issue a single-use intent to create an Alertmanager silence."""

        self._enforce_alertmanager_write(plugin)
        target = _silence_target_label(req.matchers)
        payload = req.model_dump(mode="json")
        intent = self._intents.issue(
            actor=actor,
            plugin_id="observability",
            action_id="create_silence",
            target=target,
            risk=RiskLevel.REVERSIBLE,
            payload=payload,
        )
        self._store_pending_action(intent.token, "create_silence", target, payload)
        return ObsActionPreviewResponse(
            token=intent.token,
            action_id="create_silence",
            target=target,
            risk=RiskLevel.REVERSIBLE,
            summary=f"Create {req.duration_minutes}m silence for {target}",
            warnings=[],
            expires_at=intent.expires_at_utc,
        )

    async def execute_create_silence(
        self,
        *,
        token: str,
        actor: str,
        plugin: object,
    ) -> ObsActionExecuteResponse:
        """Consume intent, force createdBy=principal.identity, post silence, and audit."""

        recorder = self._enforce_alertmanager_write(plugin)
        pending = self._pending_actions.pop(token, None)
        if pending is None:
            raise ObservabilityServiceError(
                status.HTTP_404_NOT_FOUND,
                "Confirmation intent was not found or already used",
            )
        action_id, target, payload = pending
        if action_id != "create_silence":
            raise ObservabilityServiceError(
                status.HTTP_403_FORBIDDEN,
                "confirmation intent binding mismatch",
            )
        self._consume_intent(
            token,
            actor=actor,
            action_id="create_silence",
            target=target,
            payload=payload,
        )
        req = CreateSilencePreviewRequest.model_validate(payload)
        starts_at = datetime.now(UTC)
        ends_at = starts_at + timedelta(minutes=req.duration_minutes)
        am_body: dict[str, Any] = {
            "matchers": [
                {
                    "name": matcher.name,
                    "value": matcher.value,
                    "isRegex": matcher.is_regex,
                    "isEqual": True,
                }
                for matcher in req.matchers
            ],
            "startsAt": starts_at.isoformat().replace("+00:00", "Z"),
            "endsAt": ends_at.isoformat().replace("+00:00", "Z"),
            # Security invariant: createdBy is always forced to authenticated principal.
            "createdBy": actor,
            "comment": req.comment,
        }
        return await self._execute_am_mutation(
            method="POST",
            path="/api/v2/silences",
            json_body=am_body,
            action_id="create_silence",
            target=target,
            actor=actor,
            recorder=recorder,
            success_message=f"Silence created by {actor}",
        )

    def preview_expire_silence(
        self,
        *,
        silence_id: str,
        actor: str,
        plugin: object,
    ) -> ObsActionPreviewResponse:
        """Issue a single-use intent to expire an existing Alertmanager silence."""

        cleaned_id = self._validate_silence_id(silence_id)
        self._enforce_alertmanager_write(plugin)
        payload = {"silence_id": cleaned_id}
        intent = self._intents.issue(
            actor=actor,
            plugin_id="observability",
            action_id="expire_silence",
            target=cleaned_id,
            risk=RiskLevel.REVERSIBLE,
            payload=payload,
        )
        self._store_pending_action(intent.token, "expire_silence", cleaned_id, payload)
        return ObsActionPreviewResponse(
            token=intent.token,
            action_id="expire_silence",
            target=cleaned_id,
            risk=RiskLevel.REVERSIBLE,
            summary=f"Expire Alertmanager silence '{cleaned_id}'",
            warnings=[],
            expires_at=intent.expires_at_utc,
        )

    async def execute_expire_silence(
        self,
        *,
        silence_id: str,
        token: str,
        actor: str,
        plugin: object,
    ) -> ObsActionExecuteResponse:
        """Consume intent, delete Alertmanager silence, and record audit entry."""

        cleaned_id = self._validate_silence_id(silence_id)
        recorder = self._enforce_alertmanager_write(plugin)
        pending = self._pending_actions.pop(token, None)
        if pending is None:
            raise ObservabilityServiceError(
                status.HTTP_404_NOT_FOUND,
                "Confirmation intent was not found or already used",
            )
        self._consume_intent(
            token,
            actor=actor,
            action_id="expire_silence",
            target=cleaned_id,
            payload={"silence_id": cleaned_id},
        )
        return await self._execute_am_mutation(
            method="DELETE",
            path=f"/api/v2/silence/{quote(cleaned_id, safe='')}",
            json_body=None,
            action_id="expire_silence",
            target=cleaned_id,
            actor=actor,
            recorder=recorder,
            success_message=f"Silence {cleaned_id} expired",
        )

    def _store_pending_action(
        self,
        token: str,
        action_id: str,
        target: str,
        payload: dict[str, Any],
    ) -> None:
        if len(self._pending_actions) >= 1024:
            oldest = next(iter(self._pending_actions))
            self._pending_actions.pop(oldest, None)
        self._pending_actions[token] = (action_id, target, payload)

    def _consume_intent(
        self,
        token: str,
        *,
        actor: str,
        action_id: str,
        target: str,
        payload: dict[str, Any],
    ) -> None:
        try:
            self._intents.consume(
                token,
                actor=actor,
                plugin_id="observability",
                action_id=action_id,
                target=target,
                payload=payload,
            )
        except IntentNotFoundError as exc:
            raise ObservabilityServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise ObservabilityServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise ObservabilityServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

    async def _execute_am_mutation(
        self,
        *,
        method: str,
        path: str,
        json_body: dict[str, Any] | None,
        action_id: str,
        target: str,
        actor: str,
        recorder: AuditRecorderProtocol,
        success_message: str,
    ) -> ObsActionExecuteResponse:
        client = self._require_alertmanager()
        try:
            response = await client.request(method, path, json=json_body)
        except httpx.HTTPError as exc:
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="observability",
                    actor=actor,
                    action=f"observability.{action_id}",
                    target=target,
                    risk=RiskLevel.REVERSIBLE,
                    outcome="failed",
                    reason=f"Alertmanager request failed ({type(exc).__name__})",
                )
            )
            return ObsActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action_id,
                target=target,
                status="failed",
                message="Alertmanager request failed",
                details={},
            )

        if not (200 <= response.status_code < 300):
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="observability",
                    actor=actor,
                    action=f"observability.{action_id}",
                    target=target,
                    risk=RiskLevel.REVERSIBLE,
                    outcome="failed",
                    reason=f"Alertmanager returned HTTP {response.status_code}",
                    metadata={"upstream_status": response.status_code},
                )
            )
            return ObsActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action_id,
                target=target,
                status="failed",
                message=f"Alertmanager returned HTTP {response.status_code}",
                details={"upstream_status": response.status_code},
            )

        details: dict[str, Any] = {}
        if response.content:
            with contextlib.suppress(ValueError):
                parsed = _as_dict(response.json())
                silence_id = parsed.get("silenceID") or parsed.get("id")
                if silence_id:
                    details["silence_id"] = str(silence_id)
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="observability",
                actor=actor,
                action=f"observability.{action_id}",
                target=target,
                risk=RiskLevel.REVERSIBLE,
                outcome="succeeded",
                reason=success_message,
                metadata=details,
            )
        )
        return ObsActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action_id,
            target=target,
            status="succeeded",
            message=success_message,
            details=details,
        )

    @staticmethod
    def _validate_silence_id(silence_id: str) -> str:
        cleaned = silence_id.strip()
        if _SILENCE_ID_PATTERN.fullmatch(cleaned) is None:
            raise ObservabilityServiceError(status.HTTP_400_BAD_REQUEST, "Invalid silence_id")
        return cleaned

    def _require_loki(self) -> BoundedClient:
        if self._settings.loki_url is None or self._loki_client is None:
            raise ObservabilityServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Loki backend is not configured",
            )
        return self._loki_client

    def _require_alertmanager(self) -> BoundedClient:
        if self._settings.alertmanager_url is None or self._am_client is None:
            raise ObservabilityServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Alertmanager backend is not configured",
            )
        return self._am_client

    def _enforce_alertmanager_write(self, plugin: object) -> AuditRecorderProtocol:
        self._require_alertmanager()
        if self._settings.read_only:
            raise ObservabilityServiceError(
                status.HTTP_403_FORBIDDEN,
                "Observability plugin is in read-only mode",
            )
        recorder = require_audit_recorder(plugin, self._settings.read_only)
        if recorder is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="audit_unavailable",
            )
        return recorder

    async def _request_json(
        self,
        client: BoundedClient,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        backend: str = "loki",
    ) -> dict[str, Any]:
        return _as_dict(
            await self._request_raw_json(
                client,
                method,
                path,
                params=params,
                backend=backend,
            )
        )

    async def _request_raw_json(
        self,
        client: BoundedClient,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        backend: str,
    ) -> object:
        try:
            response = await client.request(method, path, params=params)
        except httpx.HTTPError as exc:
            self._mark_backend_unhealthy(backend)
            raise ObservabilityServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"{backend} upstream request failed ({type(exc).__name__})",
            ) from exc
        if not (200 <= response.status_code < 300):
            self._mark_backend_unhealthy(backend)
            raise ObservabilityServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"{backend} returned upstream status {response.status_code}",
            )
        try:
            return response.json()
        except ValueError as exc:
            self._mark_backend_unhealthy(backend)
            raise ObservabilityServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"{backend} returned invalid JSON payload",
            ) from exc

    def _mark_backend_unhealthy(self, backend: str) -> None:
        if backend == "prometheus":
            self._prom_healthy = False
        elif backend == "loki":
            self._loki_healthy = False
        elif backend == "alertmanager":
            self._am_healthy = False
