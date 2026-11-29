"""Pydantic API models for the observability plugin."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from reliaforge_plugins._shared.intents import RiskLevel

from .log_enrich import LogVolumeBucket


class DeepLink(BaseModel):
    """External observability console deep link matching frozen contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    href: str


class BackendStatus(BaseModel):
    """Configuration and health state of one sub-backend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    healthy: bool


class ObservabilityStatusResponse(BaseModel):
    """Sub-backend status summary and external tool deep links."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prometheus: BackendStatus
    loki: BackendStatus
    alertmanager: BackendStatus
    tempo: BackendStatus
    hubble: BackendStatus = Field(
        default_factory=lambda: BackendStatus(configured=False, healthy=False)
    )
    links: list[DeepLink]


class LogLabelsResponse(BaseModel):
    """Available Loki stream label names."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    labels: list[str]


class LogLabelValuesResponse(BaseModel):
    """Available values for one Loki label."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    values: list[str]


class LokiLogEntry(BaseModel):
    """Single normalized log line returned by Loki query_range."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: str
    line: str
    labels: dict[str, str]
    level: str | None = None
    trace_id: str | None = None


class LogQueryResponse(BaseModel):
    """Executed safe LogQL query and normalized log entries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    query: str
    entries: list[LokiLogEntry]
    volume_buckets: list[LogVolumeBucket] = Field(default_factory=list)


class MetricSeriesPoint(BaseModel):
    """One timestamped numeric sample for sparkline rendering."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int
    value: float


class MetricCard(BaseModel):
    """One curated Prometheus metric summary card."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    value: str
    tone: Literal["healthy", "warning", "danger", "neutral"]
    series: list[MetricSeriesPoint]


class MetricsSummaryResponse(BaseModel):
    """Curated Prometheus metrics summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    cards: list[MetricCard]


class SilenceMatcher(BaseModel):
    """Alertmanager silence label matcher for write requests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    value: str = Field(min_length=1, max_length=256)
    is_regex: bool = False

    @field_validator("value")
    @classmethod
    def require_non_blank_value(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("matcher value must not be blank")
        return value


class ReadSilenceMatcher(BaseModel):
    """Alertmanager silence matcher returned when reading existing silences."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    value: str = ""
    is_regex: bool = False
    is_equal: bool = True


class AlertItem(BaseModel):
    """Normalized Alertmanager alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fingerprint: str
    alertname: str
    severity: str
    namespace: str
    state: str
    summary: str
    starts_at: str
    labels: dict[str, str]
    is_meta: bool = False
    silenced_by: list[str] = Field(default_factory=list)
    inhibited_by: list[str] = Field(default_factory=list)


class SilenceItem(BaseModel):
    """Normalized Alertmanager silence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    created_by: str
    comment: str
    starts_at: str
    ends_at: str
    state: str
    matchers: list[ReadSilenceMatcher]


class AlertsResponse(BaseModel):
    """Alertmanager active alerts and silences inventory."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    firing_count: int = 0
    silenced_count: int = 0
    inhibited_count: int = 0
    meta_count: int = 0
    alerts: list[AlertItem]
    silences: list[SilenceItem]


class CreateSilencePreviewRequest(BaseModel):
    """Parameters to preview creating an Alertmanager silence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    matchers: list[SilenceMatcher] = Field(min_length=1, max_length=20)
    duration_minutes: int = Field(default=60, ge=1, le=10080)
    comment: str = Field(min_length=1, max_length=500)

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("comment must not be blank")
        return cleaned


class ObsActionPreviewResponse(BaseModel):
    """Two-step preview response matching the frozen plugin HTTP contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str]
    expires_at: datetime


class ObsActionExecuteRequest(BaseModel):
    """Single-use confirmation token submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)


class ObsActionExecuteResponse(BaseModel):
    """Executed Alertmanager silence action outcome."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


DiagnosticQueryId = Literal[
    "cpu_throttling",
    "mem_working_set",
    "disk_io_latency",
    "network_errors",
]
DiagnosticTimeRange = Literal["15m", "1h", "6h", "24h"]
ProviderCorrelationStatus = Literal["ok", "unavailable", "error"]


class CorrelatedKubeEvent(BaseModel):
    """Kubernetes warning/probe event matched during alert triage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = "Warning"
    reason: str = ""
    message: str = ""
    involved_object: str = ""
    count: int = 1
    last_seen: str = ""


class CorrelatedKubeContext(BaseModel):
    """Correlated Kubernetes Pod status and warning events for an alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    pod: str
    phase: str
    ready: str
    restarts: int = 0
    waiting_reason: str | None = None
    last_terminated_at: str | None = None
    node_name: str | None = None
    warning_events: list[CorrelatedKubeEvent] = Field(default_factory=list)
    route: str = "/p/kubernetes"


class CorrelatedArgoContext(BaseModel):
    """Correlated Argo CD application status for an alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    project: str = ""
    namespace: str = ""
    sync_status: str
    health_status: str
    revision: str = ""
    self_heal: bool = False
    out_of_sync_count: int = 0
    route: str = "/p/gitops_argocd"


class CorrelatedProxmoxGuest(BaseModel):
    """Matched Proxmox VM/LXC guest summary for an alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    vmid: int
    kind: str
    name: str
    status: str
    node: str
    cpu_ratio: float | None = None
    mem_ratio: float | None = None


class CorrelatedProxmoxContext(BaseModel):
    """Correlated Proxmox host load and optional guest summary for an alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    status: str
    cpu_ratio: float
    mem_ratio: float
    guest: CorrelatedProxmoxGuest | None = None
    route: str = "/p/proxmox"


class AlertCorrelationResponse(BaseModel):
    """Resilient cross-plugin alert correlation context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alertname: str | None = None
    fingerprint: str | None = None
    kubernetes: CorrelatedKubeContext | None = None
    argocd: CorrelatedArgoContext | None = None
    proxmox: CorrelatedProxmoxContext | None = None
    provider_statuses: dict[str, ProviderCorrelationStatus] = Field(default_factory=dict)


class DiagnosticQueryOption(BaseModel):
    """Static curated diagnostic PromQL template descriptor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: DiagnosticQueryId
    label: str
    label_zh: str
    description: str
    description_zh: str
    unit: str


class DiagnosticMetricResult(BaseModel):
    """Evaluated curated diagnostic PromQL series and summary value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: DiagnosticQueryId
    label: str
    label_zh: str
    unit: str
    current_value: str
    tone: Literal["healthy", "warning", "danger", "neutral"]
    series: list[MetricSeriesPoint]
    promql_preview: str


class DiagnosticMetricsResponse(BaseModel):
    """Curated diagnostic PromQL selector response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    range: str
    available_queries: list[DiagnosticQueryOption]
    selected: DiagnosticMetricResult | None = None
