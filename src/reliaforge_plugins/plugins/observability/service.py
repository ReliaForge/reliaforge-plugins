"""Observability service backing Loki logs, Prometheus metrics, and Alertmanager silences."""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from reliaforge.plugins.context import (
    PluginContext,
    RuntimeInterface,
    ServiceInterfaceError,
    UndeclaredDependencyError,
)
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

from .correlation import (
    build_kube_context,
    clean_optional_str,
    merge_kube_events,
    select_matching_argo_app,
    select_matching_pod,
    select_matching_proxmox_context,
    to_list,
    to_mapping,
)
from .hubble import (
    FlowMapSummary,
    HubbleClientProtocol,
    HubbleRelayClient,
    ServiceFlowMapResponse,
    build_hubble_flow_map,
    build_k8s_tempo_flow_map,
)
from .log_enrich import (
    LogVolumeBucket,
    bucket_log_entries,
    build_loki_volume_query,
    extract_log_level,
    extract_trace_id,
    parse_loki_volume_matrix,
)
from .logql import ALLOWED_LOG_RANGES, LABEL_NAME_PATTERN, build_logql_query
from .models import (
    AlertCorrelationResponse,
    AlertItem,
    AlertsResponse,
    BackendStatus,
    CorrelatedArgoContext,
    CorrelatedKubeContext,
    CorrelatedProxmoxContext,
    CreateSilencePreviewRequest,
    DeepLink,
    DiagnosticMetricResult,
    DiagnosticMetricsResponse,
    DiagnosticQueryId,
    DiagnosticQueryOption,
    DiagnosticTimeRange,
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
    ProviderCorrelationStatus,
    ReadSilenceMatcher,
    SilenceItem,
    SilenceMatcher,
)
from .prom_explore import (
    PrometheusRulesResponse,
    PromJsonRequester,
    PromqlExploreMode,
    PromqlExploreRange,
    PromqlExploreResponse,
    ScrapeTargetsResponse,
    TopConsumersResponse,
    derive_promql_series_hint,
    execute_promql_explore,
    fetch_prometheus_rules,
    fetch_scrape_targets,
    fetch_top_consumers,
)
from .settings import ObservabilitySettings
from .tempo import (
    TraceDetailResponse,
    TraceSearchResponse,
    TraceServicesResponse,
    TraceStatusFilter,
    TraceTimeRange,
    build_tempo_search_params,
    parse_tempo_search,
    parse_tempo_services,
    parse_tempo_trace,
    validate_trace_id,
)

_SILENCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_META_ALERT_NAMES = frozenset({"Watchdog", "InfoInhibitor"})
_CORRELATION_TIMEOUT_CAP_SECONDS = 3.0
_T = TypeVar("_T")


@runtime_checkable
class _KubernetesCorrelationProtocol(Protocol):
    """Caller-owned interface for kubernetes.inventory capability."""

    async def list_pods(self, *, namespace: str | None = None) -> Any: ...


@runtime_checkable
class _KubernetesFlowMapProtocol(Protocol):
    """Caller-owned interface for kubernetes.inventory fallback topology."""

    async def list_workloads(self, *, namespace: str | None = None) -> Any: ...


@runtime_checkable
class _ArgoCdCorrelationProtocol(Protocol):
    """Caller-owned interface for argocd.applications capability."""

    async def list_applications(self) -> Any: ...


@runtime_checkable
class _ProxmoxCorrelationProtocol(Protocol):
    """Caller-owned interface for proxmox.inventory capability."""

    async def get_overview(self) -> Any: ...

    async def list_all_guests(self) -> Any: ...


@dataclass(frozen=True)
class _DiagnosticMetricSpec:
    metric_id: DiagnosticQueryId
    label: str
    label_zh: str
    description: str
    description_zh: str
    unit: str
    query: str
    warn_threshold: float
    danger_threshold: float

    def to_option(self) -> DiagnosticQueryOption:
        return DiagnosticQueryOption(
            id=self.metric_id,
            label=self.label,
            label_zh=self.label_zh,
            description=self.description,
            description_zh=self.description_zh,
            unit=self.unit,
        )


_DIAGNOSTIC_SPECS: tuple[_DiagnosticMetricSpec, ...] = (
    _DiagnosticMetricSpec(
        metric_id="cpu_throttling",
        label="CPU Throttling Ratio",
        label_zh="CPU 限流率",
        description="Percentage of container CFS quota periods throttled",
        description_zh="容器 CFS 配额周期被限流的比例",
        unit="%",
        query=(
            "100 * (sum(rate(container_cpu_cfs_throttled_periods_total[5m])) "
            "/ (sum(rate(container_cpu_cfs_periods_total[5m])) > 0) or vector(0))"
        ),
        warn_threshold=10.0,
        danger_threshold=25.0,
    ),
    _DiagnosticMetricSpec(
        metric_id="mem_working_set",
        label="Memory Working Set",
        label_zh="内存工作集",
        description="Active container working set memory footprint in MiB",
        description_zh="容器活跃工作集内存占用 (MiB)",
        unit="MiB",
        query='sum(container_memory_working_set_bytes{container!=""}) / 1048576',
        warn_threshold=8192.0,
        danger_threshold=16384.0,
    ),
    _DiagnosticMetricSpec(
        metric_id="disk_io_latency",
        label="Disk I/O Latency",
        label_zh="磁盘 I/O 延迟",
        description="Average node block device I/O operation latency in ms",
        description_zh="节点块设备平均 I/O 操作延迟 (ms)",
        unit="ms",
        query=(
            "1000 * ((sum(rate(node_disk_read_time_seconds_total[5m]) "
            "+ rate(node_disk_write_time_seconds_total[5m]))) "
            "/ (sum(rate(node_disk_reads_completed_total[5m]) "
            "+ rate(node_disk_writes_completed_total[5m])) > 0) or vector(0))"
        ),
        warn_threshold=20.0,
        danger_threshold=50.0,
    ),
    _DiagnosticMetricSpec(
        metric_id="network_errors",
        label="Network Drop/Error Rate",
        label_zh="网络丢包/错误速率",
        description="Node network interface receive and transmit errors or drops per second",
        description_zh="节点网络接口每秒收发丢包与错误速率",
        unit="/s",
        query=(
            "sum(rate(node_network_receive_errs_total[5m]) "
            "+ rate(node_network_transmit_errs_total[5m]) "
            "+ rate(node_network_receive_drop_total[5m]) "
            "+ rate(node_network_transmit_drop_total[5m]))"
        ),
        warn_threshold=1.0,
        danger_threshold=10.0,
    ),
)
_DIAGNOSTIC_SPEC_BY_ID: dict[DiagnosticQueryId, _DiagnosticMetricSpec] = {
    spec.metric_id: spec for spec in _DIAGNOSTIC_SPECS
}
_DIAGNOSTIC_RANGES: dict[DiagnosticTimeRange, tuple[timedelta, str]] = {
    "15m": (timedelta(minutes=15), "60"),
    "1h": (timedelta(hours=1), "300"),
    "6h": (timedelta(hours=6), "900"),
    "24h": (timedelta(hours=24), "3600"),
}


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


def _append_stream_entries(
    stream_raw: object,
    sortable: list[tuple[int, LokiLogEntry]],
) -> None:
    stream_obj = _as_dict(stream_raw)
    raw_labels = _as_dict(stream_obj.get("stream"))
    labels = {str(k): str(v) for k, v in raw_labels.items()}
    values = stream_obj.get("values")
    if not isinstance(values, list):
        return
    for pair in values:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        ts_raw, line_raw = pair[0], pair[1]
        try:
            ts_ns = int(str(ts_raw))
        except ValueError:
            ts_ns = 0
        line_str = str(line_raw)
        sortable.append(
            (
                ts_ns,
                LokiLogEntry(
                    timestamp=_format_loki_timestamp(ts_raw),
                    line=line_str,
                    labels=labels,
                    level=extract_log_level(labels, line_str),
                    trace_id=extract_trace_id(labels, line_str),
                ),
            )
        )


def _parse_loki_entries(
    payload: dict[str, Any],
    *,
    direction: str,
    limit: int,
) -> tuple[list[LokiLogEntry], list[tuple[int, str | None]]]:
    data = _as_dict(payload.get("data"))
    streams = data.get("result")
    if not isinstance(streams, list):
        return ([], [])
    sortable: list[tuple[int, LokiLogEntry]] = []
    for stream_raw in streams:
        _append_stream_entries(stream_raw, sortable)
    sortable.sort(key=lambda item: item[0], reverse=(direction == "backward"))
    limited = sortable[:limit]
    entries = [entry for _, entry in limited]
    entries_with_ts = [(ts_ns, entry.level) for ts_ns, entry in limited]
    return (entries, entries_with_ts)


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


def _format_diagnostic_result(
    spec: _DiagnosticMetricSpec,
    instant_value: float | None,
    series: list[MetricSeriesPoint],
) -> DiagnosticMetricResult:
    if instant_value is None:
        return DiagnosticMetricResult(
            id=spec.metric_id,
            label=spec.label,
            label_zh=spec.label_zh,
            unit=spec.unit,
            current_value="N/A",
            tone="neutral",
            series=series,
            promql_preview=spec.query,
        )
    if spec.unit == "%":
        formatted = f"{instant_value:.1f}%"
    elif spec.unit == "/s":
        formatted = f"{instant_value:.2f}/s"
    else:
        formatted = f"{instant_value:.1f} {spec.unit}"
    tone: Literal["healthy", "warning", "danger", "neutral"] = "healthy"
    if instant_value >= spec.danger_threshold:
        tone = "danger"
    elif instant_value >= spec.warn_threshold:
        tone = "warning"
    return DiagnosticMetricResult(
        id=spec.metric_id,
        label=spec.label,
        label_zh=spec.label_zh,
        unit=spec.unit,
        current_value=formatted,
        tone=tone,
        series=series,
        promql_preview=spec.query,
    )


def _is_meta_alert(alertname: str, severity: str) -> bool:
    return alertname in _META_ALERT_NAMES or severity.strip().lower() == "none"


def _string_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(val) for val in raw if val is not None and str(val).strip()]


def _analyze_alertmanager_alerts(raw: object) -> tuple[list[AlertItem], int, int, int, int]:
    if not isinstance(raw, list):
        return [], 0, 0, 0, 0
    alerts: list[AlertItem] = []
    firing_count = 0
    silenced_count = 0
    inhibited_count = 0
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
        silenced_by = _string_list(status_block.get("silencedBy"))
        inhibited_by = _string_list(status_block.get("inhibitedBy"))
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
                silenced_by=silenced_by,
                inhibited_by=inhibited_by,
            )
        )
        if is_meta:
            meta_count += 1
            continue
        if state == "active":
            firing_count += 1
        if silenced_by:
            silenced_count += 1
        if inhibited_by or (state == "suppressed" and not silenced_by):
            inhibited_count += 1
    return alerts, firing_count, silenced_count, inhibited_count, meta_count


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


_LOKI_LABEL_CACHE_TTL_SECONDS = 60.0


def _scale_unix_number_to_ns(num: float) -> int:
    if not math.isfinite(num) or num < 0:
        raise ObservabilityServiceError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Log timestamp must be finite and non-negative",
        )
    if num < 1e11:
        return int(num * 1_000_000_000)
    if num < 1e14:
        return int(num * 1_000_000)
    if num < 1e17:
        return int(num * 1_000)
    return int(num)


def _parse_iso_timestamp_ns(cleaned: str) -> int:
    iso = f"{cleaned[:-1]}+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ObservabilityServiceError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Invalid log timestamp format",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    ns = int(dt.timestamp() * 1_000_000_000)
    if ns < 0:
        raise ObservabilityServiceError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Log timestamp must be non-negative",
        )
    return ns


def _parse_log_timestamp_ns(raw: str) -> int:
    cleaned = raw.strip()
    if not cleaned:
        raise ObservabilityServiceError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Log timestamp must not be empty",
        )
    if cleaned.isdigit():
        int_val = int(cleaned)
        if int_val >= 100_000_000_000_000_000:
            return int_val
        return _scale_unix_number_to_ns(float(int_val))
    try:
        num = float(cleaned)
    except ValueError:
        return _parse_iso_timestamp_ns(cleaned)
    return _scale_unix_number_to_ns(num)


def _resolve_log_window_ns(
    time_range: str,
    start: str | None,
    end: str | None,
) -> tuple[int, int, int, int]:
    clean_start = start.strip() if start else ""
    clean_end = end.strip() if end else ""
    now_ns = int(datetime.now(UTC).timestamp() * 1_000_000_000)
    range_ns = int(ALLOWED_LOG_RANGES[time_range].total_seconds() * 1_000_000_000)
    if clean_start and clean_end:
        start_ns = _parse_log_timestamp_ns(clean_start)
        end_ns = _parse_log_timestamp_ns(clean_end)
        if start_ns > end_ns:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "start timestamp must be <= end timestamp",
            )
        if start_ns == end_ns:
            end_ns = start_ns + 1_000_000_000
    elif clean_start:
        start_ns = _parse_log_timestamp_ns(clean_start)
        end_ns = now_ns
        if start_ns > end_ns:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "start timestamp must be <= current time",
            )
    elif clean_end:
        end_ns = _parse_log_timestamp_ns(clean_end)
        start_ns = max(0, end_ns - range_ns)
    else:
        end_ns = now_ns
        start_ns = max(0, end_ns - range_ns)
    start_ts = start_ns // 1_000_000_000
    end_ts = max(start_ts + 1, (end_ns + 999_999_999) // 1_000_000_000)
    return start_ns, end_ns, start_ts, end_ts


class ObservabilityService:
    """Orchestrates optional Prometheus, Loki, Alertmanager, Tempo, and Hubble backends."""

    def __init__(
        self,
        settings: ObservabilitySettings,
        context: PluginContext | None = None,
        *,
        hubble_client: HubbleClientProtocol | None = None,
    ) -> None:
        self._settings = settings
        self._context = context
        self._intents = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, tuple[str, str, dict[str, Any]]] = {}
        self._prom_client: BoundedClient | None = None
        self._loki_client: BoundedClient | None = None
        self._am_client: BoundedClient | None = None
        self._tempo_client: BoundedClient | None = None
        self._hubble_client: HubbleClientProtocol | None = hubble_client
        self._poll_task: asyncio.Task[None] | None = None
        self._prom_healthy = False
        self._loki_healthy = False
        self._am_healthy = False
        self._tempo_healthy = False
        self._hubble_healthy = False
        self._loki_level_in_stream_cache: tuple[float, bool] | None = None

    def set_clients(
        self,
        *,
        prometheus: BoundedClient | None = None,
        loki: BoundedClient | None = None,
        alertmanager: BoundedClient | None = None,
        tempo: BoundedClient | None = None,
        hubble: HubbleClientProtocol | None = None,
        hubble_client: HubbleClientProtocol | None = None,
    ) -> None:
        """Replace sub-backend clients (primarily for deterministic testing)."""

        if prometheus is not None:
            self._prom_client = prometheus
        if loki is not None:
            self._loki_client = loki
        if alertmanager is not None:
            self._am_client = alertmanager
        if tempo is not None:
            self._tempo_client = tempo
        effective_hubble = hubble_client if hubble_client is not None else hubble
        if effective_hubble is not None:
            self._hubble_client = effective_hubble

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
        if self._settings.tempo_url and self._tempo_client is None:
            self._tempo_client = self._build_client(self._settings.tempo_url)
        if self._settings.hubble_relay_url and self._hubble_client is None:
            self._hubble_client = HubbleRelayClient(
                self._settings.hubble_relay_url,
                timeout=min(4.0, self._settings.query_timeout_seconds),
                verify_tls=self._settings.verify_tls,
                ca_bundle_path=self._settings.ca_bundle_path,
            )

        self._prom_healthy = self._prom_client is not None
        self._loki_healthy = self._loki_client is not None
        self._am_healthy = self._am_client is not None
        self._tempo_healthy = self._tempo_client is not None
        self._hubble_healthy = self._hubble_client is not None

        if any(
            (
                self._prom_client,
                self._loki_client,
                self._am_client,
                self._tempo_client,
                self._hubble_client,
            )
        ):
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
        self._loki_level_in_stream_cache = None
        for client in (
            self._prom_client,
            self._loki_client,
            self._am_client,
            self._tempo_client,
        ):
            if client is not None:
                await client.aclose()
        self._prom_client = None
        self._loki_client = None
        self._am_client = None
        self._tempo_client = None
        self._hubble_client = None
        self._prom_healthy = False
        self._loki_healthy = False
        self._am_healthy = False
        self._tempo_healthy = False
        self._hubble_healthy = False

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot without URLs or hostnames."""

        prom_cfg = self._settings.prometheus_url is not None
        loki_cfg = self._settings.loki_url is not None
        am_cfg = self._settings.alertmanager_url is not None
        tempo_cfg = self._settings.tempo_url is not None
        hubble_cfg = self._settings.hubble_relay_url is not None or self._hubble_client is not None
        any_configured = prom_cfg or loki_cfg or am_cfg or tempo_cfg or hubble_cfg

        details: dict[str, bool] = {
            "configured": any_configured,
            "prometheus_configured": prom_cfg,
            "prometheus_healthy": self._prom_healthy if prom_cfg else False,
            "loki_configured": loki_cfg,
            "loki_healthy": self._loki_healthy if loki_cfg else False,
            "alertmanager_configured": am_cfg,
            "alertmanager_healthy": self._am_healthy if am_cfg else False,
            "tempo_configured": tempo_cfg,
            "tempo_healthy": self._tempo_healthy if tempo_cfg else False,
            "hubble_configured": hubble_cfg,
            "hubble_healthy": self._hubble_healthy if hubble_cfg else False,
        }
        if not any_configured:
            return PluginHealth(status=HealthStatus.DEGRADED, details=details)

        all_healthy = (
            (not prom_cfg or self._prom_healthy)
            and (not loki_cfg or self._loki_healthy)
            and (not am_cfg or self._am_healthy)
            and (not tempo_cfg or self._tempo_healthy)
            and (not hubble_cfg or self._hubble_healthy)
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

    async def _probe_hubble(self) -> bool:
        if self._hubble_client is None:
            return False
        try:
            return await self._hubble_client.check_health()
        except Exception:
            return False

    async def poll_health_once(self) -> None:
        """Probe all configured sub-backends concurrently and update cached flags."""

        prom_ok, loki_ok, am_ok, tempo_ok, hubble_ok = await asyncio.gather(
            self._probe_backend(self._prom_client, "/-/ready"),
            self._probe_backend(self._loki_client, "/ready"),
            self._probe_backend(self._am_client, "/-/ready"),
            self._probe_backend(self._tempo_client, "/ready"),
            self._probe_hubble(),
        )
        if self._prom_client is not None:
            self._prom_healthy = prom_ok
        if self._loki_client is not None:
            self._loki_healthy = loki_ok
        if self._am_client is not None:
            self._am_healthy = am_ok
        if self._tempo_client is not None:
            self._tempo_healthy = tempo_ok
        if self._hubble_client is not None:
            self._hubble_healthy = hubble_ok

    def _reset_configured_health(self) -> None:
        if self._prom_client is not None:
            self._prom_healthy = False
        if self._loki_client is not None:
            self._loki_healthy = False
        if self._am_client is not None:
            self._am_healthy = False
        if self._tempo_client is not None:
            self._tempo_healthy = False
        if self._hubble_client is not None:
            self._hubble_healthy = False

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_health_once()
            except Exception:
                self._reset_configured_health()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def get_status(self) -> ObservabilityStatusResponse:
        """Probe configured backends and return sub-backend statuses plus deep links."""

        await self.poll_health_once()
        links: list[DeepLink] = []
        if self._settings.grafana_url:
            links.append(DeepLink(label="Grafana", href=self._settings.grafana_url))
        if self._settings.tempo_url:
            links.append(DeepLink(label="Tempo", href=self._settings.tempo_url))
        hubble_cfg = self._settings.hubble_relay_url is not None or self._hubble_client is not None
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
            tempo=BackendStatus(
                configured=self._settings.tempo_url is not None,
                healthy=self._tempo_healthy if self._settings.tempo_url else False,
            ),
            hubble=BackendStatus(
                configured=hubble_cfg,
                healthy=self._hubble_healthy if hubble_cfg else False,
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
        self._loki_level_in_stream_cache = (time.monotonic(), "level" in labels)
        return LogLabelsResponse(labels=labels)

    async def _loki_has_stream_level(self, client: BoundedClient) -> bool:
        now = time.monotonic()
        cached = self._loki_level_in_stream_cache
        if cached is not None and (now - cached[0]) < _LOKI_LABEL_CACHE_TTL_SECONDS:
            return cached[1]
        try:
            payload = await self._request_json(client, "GET", "/loki/api/v1/labels")
        except ObservabilityServiceError:
            self._loki_level_in_stream_cache = (now, False)
            return False
        raw_labels = payload.get("data")
        has_level = (
            "level" in [str(item) for item in raw_labels] if isinstance(raw_labels, list) else False
        )
        self._loki_level_in_stream_cache = (now, has_level)
        return has_level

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
        start: str | None = None,
        end: str | None = None,
        exclude_noise: bool = False,
        limit: int | None,
        direction: Literal["backward", "forward"],
    ) -> LogQueryResponse:
        """Validate bounds, construct a safe LogQL query, and query Loki."""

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
        start_ns, end_ns, start_ts, end_ts = _resolve_log_window_ns(time_range, start, end)
        client = self._require_loki()
        level_in_stream_labels = (
            await self._loki_has_stream_level(client)
            if (level is not None and level.strip())
            else False
        )
        query = build_logql_query(
            namespace=namespace,
            app=app,
            pod=pod,
            level=level,
            search=search,
            level_in_stream_labels=level_in_stream_labels,
            exclude_noise=exclude_noise,
        )
        params = {
            "query": query,
            "start": str(start_ns),
            "end": str(end_ns),
            "limit": str(effective_limit),
            "direction": direction,
        }
        payload = await self._request_json(client, "GET", "/loki/api/v1/query_range", params=params)
        self._loki_healthy = True
        entries, entries_with_ts = _parse_loki_entries(
            payload,
            direction=direction,
            limit=effective_limit,
        )
        volume_buckets = await self._fetch_loki_volume_buckets(
            client,
            query=query,
            start_ts=start_ts,
            end_ts=end_ts,
            entries_with_ts=entries_with_ts,
        )
        return LogQueryResponse(query=query, entries=entries, volume_buckets=volume_buckets)

    async def _fetch_loki_volume_buckets(
        self,
        client: BoundedClient,
        *,
        query: str,
        start_ts: int,
        end_ts: int,
        entries_with_ts: list[tuple[int, str | None]],
    ) -> list[LogVolumeBucket]:
        step_seconds = max(15, int((end_ts - start_ts) / 24))
        vol_params = {
            "query": build_loki_volume_query(query, step_seconds=step_seconds),
            "start": str(start_ts),
            "end": str(end_ts),
            "step": str(step_seconds),
        }
        try:
            vol_payload = await self._request_json(
                client,
                "GET",
                "/loki/api/v1/query_range",
                params=vol_params,
                backend="loki",
            )
        except ObservabilityServiceError:
            # Primary stream query succeeded; keep Loki healthy on metric fallback.
            self._loki_healthy = True
            return bucket_log_entries(
                entries_with_ts,
                start_ts=start_ts,
                end_ts=end_ts,
                step_seconds=step_seconds,
                include_end_timestamp=True,
            )
        buckets = parse_loki_volume_matrix(
            vol_payload,
            start_ts=start_ts,
            end_ts=end_ts,
            step_seconds=step_seconds,
            include_end_timestamp=True,
        )
        if buckets is not None:
            return buckets
        return bucket_log_entries(
            entries_with_ts,
            start_ts=start_ts,
            end_ts=end_ts,
            step_seconds=step_seconds,
            include_end_timestamp=True,
        )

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

    async def get_diagnostic_metrics(
        self,
        *,
        query: DiagnosticQueryId | None = None,
        time_range: DiagnosticTimeRange = "1h",
    ) -> DiagnosticMetricsResponse:
        """Evaluate one static allowlisted diagnostic PromQL template."""

        available = [spec.to_option() for spec in _DIAGNOSTIC_SPECS]
        if self._settings.prometheus_url is None or self._prom_client is None:
            return DiagnosticMetricsResponse(
                configured=False,
                range=time_range,
                available_queries=available,
                selected=None,
            )

        selected_id: DiagnosticQueryId = query or "cpu_throttling"
        spec = _DIAGNOSTIC_SPEC_BY_ID[selected_id]
        delta, step = _DIAGNOSTIC_RANGES[time_range]
        end = datetime.now(UTC)
        start = end - delta
        instant_payload, range_payload = await asyncio.gather(
            self._request_json(
                self._prom_client,
                "GET",
                "/api/v1/query",
                params={"query": spec.query},
                backend="prometheus",
            ),
            self._request_json(
                self._prom_client,
                "GET",
                "/api/v1/query_range",
                params={
                    "query": spec.query,
                    "start": str(int(start.timestamp())),
                    "end": str(int(end.timestamp())),
                    "step": step,
                },
                backend="prometheus",
            ),
        )
        self._prom_healthy = True
        selected = _format_diagnostic_result(
            spec,
            _extract_instant_scalar(instant_payload),
            _extract_range_series(range_payload),
        )
        return DiagnosticMetricsResponse(
            configured=True,
            range=time_range,
            available_queries=available,
            selected=selected,
        )

    def _prom_requester(
        self,
        client: BoundedClient,
        *,
        status_overrides: Mapping[int, int] | None = None,
    ) -> PromJsonRequester:
        async def _request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
            return await self._request_json(
                client,
                "GET",
                path,
                params=params,
                backend="prometheus",
                status_overrides=status_overrides,
            )

        return _request

    async def get_top_consumers(self, *, limit: int = 8) -> TopConsumersResponse:
        """Query top pod memory, CPU, restarts, and node filesystem consumers."""

        if self._settings.prometheus_url is None or self._prom_client is None:
            return TopConsumersResponse(
                configured=False,
                limit=max(1, min(25, limit)),
                memory_pods=[],
                cpu_pods=[],
                pod_restarts_24h=[],
                filesystem_usage=[],
            )
        result = await fetch_top_consumers(self._prom_requester(self._prom_client), limit=limit)
        self._prom_healthy = True
        return result

    async def explore_promql(
        self,
        *,
        query: str,
        mode: PromqlExploreMode = "range",
        time_range: PromqlExploreRange = "1h",
    ) -> PromqlExploreResponse:
        """Run a read-only ad-hoc PromQL query without degrading health on 400/422."""

        if self._settings.prometheus_url is None or self._prom_client is None:
            return PromqlExploreResponse(
                configured=False,
                query=query.strip(),
                mode=mode,
                range=time_range,
                result_type="",
                duration_ms=0.0,
                truncated=False,
                series=[],
            )
        requester = self._prom_requester(
            self._prom_client,
            status_overrides={
                status.HTTP_400_BAD_REQUEST: status.HTTP_422_UNPROCESSABLE_CONTENT,
                status.HTTP_422_UNPROCESSABLE_CONTENT: status.HTTP_422_UNPROCESSABLE_CONTENT,
            },
        )
        try:
            result = await execute_promql_explore(
                requester,
                query=query,
                mode=mode,
                time_range=time_range,
                query_hint=derive_promql_series_hint(query),
            )
        except ValueError as exc:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                str(exc),
            ) from exc
        self._prom_healthy = True
        return result

    async def get_scrape_targets(self) -> ScrapeTargetsResponse:
        """Fetch active Prometheus scrape target inventory."""

        if self._settings.prometheus_url is None or self._prom_client is None:
            return ScrapeTargetsResponse(
                configured=False,
                total=0,
                up=0,
                down=0,
                targets=[],
            )
        result = await fetch_scrape_targets(self._prom_requester(self._prom_client))
        self._prom_healthy = True
        return result

    async def get_prometheus_rules(self) -> PrometheusRulesResponse:
        """Fetch Prometheus alerting and recording rule groups."""

        if self._settings.prometheus_url is None or self._prom_client is None:
            return PrometheusRulesResponse(
                configured=False,
                groups_count=0,
                firing_count=0,
                meta_firing_count=0,
                pending_count=0,
                healthy_count=0,
                recording_count=0,
                rules=[],
            )
        result = await fetch_prometheus_rules(self._prom_requester(self._prom_client))
        self._prom_healthy = True
        return result

    async def get_trace_services(self) -> TraceServicesResponse:
        """Fetch available Tempo service.name tag values."""

        if self._settings.tempo_url is None or self._tempo_client is None:
            return TraceServicesResponse(configured=False, services=[])
        payload = await self._request_json(
            self._tempo_client,
            "GET",
            "/api/search/tag/service.name/values",
            backend="tempo",
        )
        self._tempo_healthy = True
        return TraceServicesResponse(configured=True, services=parse_tempo_services(payload))

    async def search_traces(
        self,
        *,
        service: str | None = None,
        status_filter: TraceStatusFilter = "all",
        min_duration_ms: int | None = None,
        max_duration_ms: int | None = None,
        time_range: TraceTimeRange = "1h",
        limit: int = 20,
    ) -> TraceSearchResponse:
        """Search Tempo traces using bounded TraceQL filters."""

        if self._settings.tempo_url is None or self._tempo_client is None:
            return TraceSearchResponse(configured=False, traces=[])
        try:
            params = build_tempo_search_params(
                service=service,
                status_filter=status_filter,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
                time_range=time_range,
                limit=limit,
            )
        except ValueError as exc:
            raise ObservabilityServiceError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                str(exc),
            ) from exc
        payload = await self._request_json(
            self._tempo_client,
            "GET",
            "/api/search",
            params=params,
            backend="tempo",
        )
        self._tempo_healthy = True
        return TraceSearchResponse(configured=True, traces=parse_tempo_search(payload))

    async def get_trace_detail(self, trace_id: str) -> TraceDetailResponse:
        """Fetch and parse one Tempo trace waterfall without degrading health on 404."""

        try:
            clean_id = validate_trace_id(trace_id)
        except ValueError as exc:
            raise ObservabilityServiceError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        client = self._require_tempo()
        payload = await self._request_json(
            client,
            "GET",
            f"/api/traces/{quote(clean_id, safe='')}",
            backend="tempo",
            status_overrides={status.HTTP_404_NOT_FOUND: status.HTTP_404_NOT_FOUND},
        )
        self._tempo_healthy = True
        return parse_tempo_trace(clean_id, payload)

    async def get_flows_map(
        self,
        *,
        namespace: str | None = None,
        verdict: Literal["all", "dropped", "anomaly"] = "all",
        limit: int = 1500,
        hide_system_noise: bool = True,
    ) -> ServiceFlowMapResponse:
        """Return Hubble eBPF Service Flow Map, or fallback to K8s inventory + Tempo."""

        if self._hubble_client is not None:
            try:
                flows = await self._hubble_client.get_flows(limit=limit)
            except Exception as exc:
                self._hubble_healthy = False
                return ServiceFlowMapResponse(
                    configured=True,
                    source="hubble",
                    namespaces=[],
                    summary=FlowMapSummary(
                        total_flows=0,
                        forwarded=0,
                        dropped=0,
                        error=0,
                        anomalies=0,
                        services_count=0,
                        edges_count=0,
                        hidden_noise_flows=0,
                    ),
                    nodes=[],
                    edges=[],
                    recent_flows=[],
                    error=f"Hubble Relay request failed ({type(exc).__name__})",
                )
            self._hubble_healthy = True
            return build_hubble_flow_map(
                flows,
                namespace=namespace,
                verdict=verdict,
                hide_system_noise=hide_system_noise,
            )

        workloads, network, traces = await self._fetch_k8s_tempo_fallback_data(
            namespace=namespace,
        )
        return build_k8s_tempo_flow_map(
            workloads,
            network,
            traces,
            namespace=namespace,
            hide_system_noise=hide_system_noise,
        )

    async def _fetch_k8s_flow_inputs(
        self,
        *,
        namespace: str | None,
        timeout_seconds: float,
    ) -> tuple[Any, Any]:
        provider, _ = self._try_resolve_provider(
            "kubernetes.inventory",
            _KubernetesFlowMapProtocol,
        )
        if provider is None:
            return None, None
        clean_ns = clean_optional_str(namespace)
        get_network_fn = getattr(provider, "get_network", None)
        try:
            async with asyncio.timeout(timeout_seconds):
                if callable(get_network_fn):
                    res = await asyncio.gather(
                        provider.list_workloads(namespace=clean_ns),
                        get_network_fn(namespace=clean_ns),
                        return_exceptions=True,
                    )
                    workloads = None if isinstance(res[0], BaseException) else res[0]
                    network = None if isinstance(res[1], BaseException) else res[1]
                    return workloads, network
                return await provider.list_workloads(namespace=clean_ns), None
        except (TimeoutError, Exception):
            return None, None

    async def _fetch_tempo_flow_traces(self, *, timeout_seconds: float) -> list[Any]:
        if self._settings.tempo_url is None or self._tempo_client is None:
            return []
        try:
            async with asyncio.timeout(timeout_seconds):
                searched = await self.search_traces(limit=6)
                if not searched.traces:
                    return []
                details = await asyncio.gather(
                    *(self.get_trace_detail(item.trace_id) for item in searched.traces[:5]),
                    return_exceptions=True,
                )
                return [item for item in details if not isinstance(item, BaseException)]
        except (TimeoutError, Exception):
            return []

    async def _fetch_k8s_tempo_fallback_data(
        self,
        *,
        namespace: str | None,
    ) -> tuple[Any, Any, list[Any]]:
        timeout_seconds = min(
            _CORRELATION_TIMEOUT_CAP_SECONDS,
            self._settings.query_timeout_seconds,
        )
        (workloads, network), traces = await asyncio.gather(
            self._fetch_k8s_flow_inputs(namespace=namespace, timeout_seconds=timeout_seconds),
            self._fetch_tempo_flow_traces(timeout_seconds=timeout_seconds),
        )
        return workloads, network, traces

    async def correlate_alert(
        self,
        *,
        alertname: str | None = None,
        fingerprint: str | None = None,
        namespace: str | None = None,
        pod: str | None = None,
        node: str | None = None,
        vmid: int | None = None,
        app: str | None = None,
        job_name: str | None = None,
    ) -> AlertCorrelationResponse:
        """Concurrently correlate an alert across optional peer plugins with strict timeouts."""

        clean_alertname = clean_optional_str(alertname)
        clean_fp = clean_optional_str(fingerprint)
        clean_ns = clean_optional_str(namespace)
        clean_pod = clean_optional_str(pod)
        clean_node = clean_optional_str(node)
        clean_app = clean_optional_str(app)
        clean_job_name = clean_optional_str(job_name)
        timeout_seconds = min(
            _CORRELATION_TIMEOUT_CAP_SECONDS,
            self._settings.query_timeout_seconds,
        )

        (
            (kube_ctx, kube_status),
            (argo_ctx, argo_status),
            (pve_ctx, pve_status),
        ) = await asyncio.gather(
            self._correlate_kubernetes(
                namespace=clean_ns,
                pod=clean_pod,
                app=clean_app,
                node=clean_node,
                job_name=clean_job_name,
                timeout_seconds=timeout_seconds,
            ),
            self._correlate_argocd(
                namespace=clean_ns,
                pod=clean_pod,
                app=clean_app,
                timeout_seconds=timeout_seconds,
            ),
            self._correlate_proxmox(
                node=clean_node,
                vmid=vmid,
                pod=clean_pod,
                app=clean_app,
                timeout_seconds=timeout_seconds,
            ),
        )
        return AlertCorrelationResponse(
            alertname=clean_alertname,
            fingerprint=clean_fp,
            kubernetes=kube_ctx,
            argocd=argo_ctx,
            proxmox=pve_ctx,
            provider_statuses={
                "kubernetes": kube_status,
                "argocd": argo_status,
                "proxmox": pve_status,
            },
        )

    def _try_resolve_provider(
        self,
        capability: str,
        interface: RuntimeInterface[_T],
    ) -> tuple[_T | None, ProviderCorrelationStatus]:
        if self._context is None:
            return None, "unavailable"
        try:
            service = self._context.try_get_service(capability, interface)
        except (ServiceInterfaceError, UndeclaredDependencyError, LookupError, TypeError):
            return None, "error"
        if service is None:
            return None, "unavailable"
        return service, "ok"

    async def _fetch_kube_enrichment(
        self,
        provider: _KubernetesCorrelationProtocol,
        *,
        namespace: str,
        pod_name: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        list_events_fn = getattr(provider, "list_events", None)
        get_diag_fn = getattr(provider, "get_pod_diagnostics", None)
        tasks: list[Any] = []
        has_events = False
        has_diag = False
        if callable(list_events_fn):
            has_events = True
            tasks.append(list_events_fn(namespace=namespace))
        if callable(get_diag_fn):
            has_diag = True
            tasks.append(get_diag_fn(namespace=namespace, pod=pod_name))
        if not tasks:
            return [], {}
        results = await asyncio.gather(*tasks, return_exceptions=True)
        idx = 0
        raw_events: list[dict[str, Any]] = []
        if has_events:
            ev_res = results[idx]
            idx += 1
            if not isinstance(ev_res, BaseException):
                raw_events = [to_mapping(item) for item in to_list(ev_res, wrapper_key="events")]
        diag_map: dict[str, Any] = {}
        if has_diag:
            diag_res = results[idx]
            if not isinstance(diag_res, BaseException):
                diag_map = to_mapping(diag_res)
        return raw_events, diag_map

    async def _correlate_kubernetes(
        self,
        *,
        namespace: str | None,
        pod: str | None,
        app: str | None,
        node: str | None,
        job_name: str | None = None,
        timeout_seconds: float,
    ) -> tuple[CorrelatedKubeContext | None, ProviderCorrelationStatus]:
        provider, status_flag = self._try_resolve_provider(
            "kubernetes.inventory",
            _KubernetesCorrelationProtocol,
        )
        if provider is None:
            return None, status_flag
        try:
            async with asyncio.timeout(timeout_seconds):
                pods_raw = await provider.list_pods(namespace=namespace)
                pods = [to_mapping(item) for item in to_list(pods_raw, wrapper_key="pods")]
                if not pods:
                    if await self._is_provider_unconfigured(provider):
                        return None, "unavailable"
                    return None, "ok"
                matched_pod = select_matching_pod(
                    pods,
                    namespace=namespace,
                    pod=pod,
                    app=app,
                    node=node,
                    job_name=job_name,
                )
                if matched_pod is None:
                    return None, "ok"
                pod_ns = str(matched_pod.get("namespace") or namespace or "default")
                pod_name = str(matched_pod.get("name") or "")
                raw_events, diag_map = await self._fetch_kube_enrichment(
                    provider,
                    namespace=pod_ns,
                    pod_name=pod_name,
                )
        except (TimeoutError, Exception):
            return None, "error"
        events = merge_kube_events(raw_events, diag_map, pod_name=pod_name)
        return build_kube_context(matched_pod, diag_map, events), "ok"

    @staticmethod
    async def _is_provider_unconfigured(provider: object) -> bool:
        get_summary = getattr(provider, "get_summary", None)
        if not callable(get_summary):
            return False
        with contextlib.suppress(Exception):
            summary = await get_summary()
            return to_mapping(summary).get("configured") is False
        return False

    async def _correlate_argocd(
        self,
        *,
        namespace: str | None,
        pod: str | None,
        app: str | None,
        timeout_seconds: float,
    ) -> tuple[CorrelatedArgoContext | None, ProviderCorrelationStatus]:
        provider, status_flag = self._try_resolve_provider(
            "argocd.applications",
            _ArgoCdCorrelationProtocol,
        )
        if provider is None:
            return None, status_flag
        try:
            async with asyncio.timeout(timeout_seconds):
                raw_payload = await provider.list_applications()
        except (TimeoutError, Exception):
            return None, "error"
        payload = to_mapping(raw_payload)
        if payload.get("configured") is False:
            return None, "unavailable"
        apps = [to_mapping(item) for item in to_list(raw_payload, wrapper_key="applications")]
        matched = select_matching_argo_app(apps, app=app, pod=pod, namespace=namespace)
        return matched, "ok"

    async def _correlate_proxmox(
        self,
        *,
        node: str | None,
        vmid: int | None,
        pod: str | None,
        app: str | None,
        timeout_seconds: float,
    ) -> tuple[CorrelatedProxmoxContext | None, ProviderCorrelationStatus]:
        provider, status_flag = self._try_resolve_provider(
            "proxmox.inventory",
            _ProxmoxCorrelationProtocol,
        )
        if provider is None:
            return None, status_flag
        try:
            async with asyncio.timeout(timeout_seconds):
                overview_raw, guests_raw = await asyncio.gather(
                    provider.get_overview(),
                    provider.list_all_guests(),
                )
        except (TimeoutError, Exception):
            return None, "error"
        overview = to_mapping(overview_raw)
        if overview.get("configured") is False:
            return None, "unavailable"
        nodes = [to_mapping(item) for item in to_list(overview, wrapper_key="nodes")]
        guests = [to_mapping(item) for item in to_list(guests_raw, wrapper_key="guests")]
        matched = select_matching_proxmox_context(
            nodes,
            guests,
            node=node,
            vmid=vmid,
            pod=pod,
            app=app,
        )
        return matched, "ok"

    async def get_alerts(self) -> AlertsResponse:
        """Fetch active alerts and silences from Alertmanager."""

        if self._settings.alertmanager_url is None or self._am_client is None:
            return AlertsResponse(
                configured=False,
                read_only=self._settings.read_only,
                firing_count=0,
                silenced_count=0,
                inhibited_count=0,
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
        alerts, firing_count, silenced_count, inhibited_count, meta_count = (
            _analyze_alertmanager_alerts(alerts_raw)
        )
        return AlertsResponse(
            configured=True,
            read_only=self._settings.read_only,
            firing_count=firing_count,
            silenced_count=silenced_count,
            inhibited_count=inhibited_count,
            meta_count=meta_count,
            alerts=alerts,
            silences=_parse_alertmanager_silences(silences_raw),
        )

    async def _fetch_analyzed_alerts(
        self,
    ) -> tuple[list[AlertItem], int, int, int, int] | None:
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
        _, firing, silenced, _, meta = analyzed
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
        alerts, firing, silenced, _, meta = analyzed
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

    def _require_backend_client(
        self,
        configured_url: str | None,
        client: BoundedClient | None,
        label: str,
    ) -> BoundedClient:
        if configured_url is None or client is None:
            raise ObservabilityServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                f"{label} backend is not configured",
            )
        return client

    def _require_loki(self) -> BoundedClient:
        return self._require_backend_client(self._settings.loki_url, self._loki_client, "Loki")

    def _require_alertmanager(self) -> BoundedClient:
        return self._require_backend_client(
            self._settings.alertmanager_url,
            self._am_client,
            "Alertmanager",
        )

    def _require_tempo(self) -> BoundedClient:
        return self._require_backend_client(self._settings.tempo_url, self._tempo_client, "Tempo")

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

    @staticmethod
    def _extract_upstream_error_detail(response: httpx.Response, backend: str) -> str:
        with contextlib.suppress(ValueError):
            payload = _as_dict(response.json())
            raw_error = payload.get("error") or payload.get("message")
            if isinstance(raw_error, str) and raw_error.strip():
                return raw_error.strip()[:300]
        return f"{backend} returned HTTP {response.status_code}"

    async def _request_json(
        self,
        client: BoundedClient,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        backend: str = "loki",
        status_overrides: Mapping[int, int] | None = None,
    ) -> dict[str, Any]:
        return _as_dict(
            await self._request_raw_json(
                client,
                method,
                path,
                params=params,
                backend=backend,
                status_overrides=status_overrides,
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
        status_overrides: Mapping[int, int] | None = None,
    ) -> object:
        try:
            response = await client.request(method, path, params=params)
        except httpx.HTTPError as exc:
            self._mark_backend_unhealthy(backend)
            raise ObservabilityServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"{backend} upstream request failed ({type(exc).__name__})",
            ) from exc
        if status_overrides and response.status_code in status_overrides:
            raise ObservabilityServiceError(
                status_overrides[response.status_code],
                self._extract_upstream_error_detail(response, backend),
            )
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
        elif backend == "tempo":
            self._tempo_healthy = False
