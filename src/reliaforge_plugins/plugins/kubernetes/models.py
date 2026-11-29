"""Pydantic models for Kubernetes plugin API contracts and internal snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from reliaforge_plugins._shared.intents import RiskLevel
from reliaforge_plugins._shared.targets import TargetInfo

KubeWorkloadKind = Literal["Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job"]
KubeActionId = Literal[
    "rollout_restart",
    "delete_pod",
    "scale",
    "trigger_cronjob",
    "cordon",
    "uncordon",
    "drain",
]


@dataclass(frozen=True)
class KubeHealthSnapshot:
    """In-memory health snapshot updated by the background poller."""

    configured: bool
    nodes_ready: int = 0
    nodes_total: int = 0
    last_poll_ok: bool | None = None


class KubeTargetsResponse(BaseModel):
    """Response envelope for GET /targets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default_target: str | None
    targets: list[TargetInfo]


class KubeDeepLink(BaseModel):
    """External console link matching plugin_api_contracts.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=80)
    href: str = Field(min_length=1, max_length=2048)

    @field_validator("href")
    @classmethod
    def _validate_href(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("link href must use http or https")
        return value.strip()


class KubeNodeSummary(BaseModel):
    """Node entry inside GET /summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    ready: bool
    version: str
    roles: list[str]
    internal_ip: str | None
    cpu_usage_cores: float | None
    cpu_capacity_cores: float
    mem_usage_bytes: int | None
    mem_capacity_bytes: int


class KubeNodeDetail(BaseModel):
    """Detailed node inventory & maintenance entry inside GET /nodes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    ready: bool
    unschedulable: bool = False
    version: str
    roles: list[str]
    internal_ip: str | None
    cpu_usage_cores: float | None
    cpu_capacity_cores: float
    mem_usage_bytes: int | None
    mem_capacity_bytes: int
    pod_count: int = 0
    taints: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)


class KubeNodesResponse(BaseModel):
    """Response envelope for GET /nodes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    nodes: list[KubeNodeDetail]


class KubeSummaryCounts(BaseModel):
    """Cluster-wide resource counters inside GET /summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespaces: int
    pods_running: int
    pods_total: int
    pods_succeeded: int = 0
    pods_failed: int = 0
    pods_pending: int = 0
    pods_unhealthy: int = 0
    deployments: int
    warning_events: int


class KubeSummaryResponse(BaseModel):
    """Response envelope for GET /summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cluster_name: str
    configured: bool
    read_only: bool
    links: list[KubeDeepLink]
    nodes: list[KubeNodeSummary]
    counts: KubeSummaryCounts


class KubeNamespaceItem(BaseModel):
    """Namespace entry in GET /namespaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    phase: str
    pod_count: int
    actions_allowed: bool


class KubeNamespacesResponse(BaseModel):
    """Response envelope for GET /namespaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespaces: list[KubeNamespaceItem]


class KubeWorkloadItem(BaseModel):
    """Workload entry in GET /workloads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: KubeWorkloadKind
    namespace: str
    name: str
    ready: int
    desired: int
    status: Literal["healthy", "progressing", "degraded"]
    images: list[str]
    gitops_managed: bool
    gitops_app: str | None
    allowed_actions: list[str]
    created_at: str


class KubeWorkloadsResponse(BaseModel):
    """Response envelope for GET /workloads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workloads: list[KubeWorkloadItem]


class KubePodItem(BaseModel):
    """Pod entry in GET /pods."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    name: str
    phase: str
    ready: str
    restarts: int
    last_terminated_at: str | None = None
    last_exit_code: int | None = None
    last_termination_reason: str | None = None
    has_previous_logs: bool = False
    waiting_reason: str | None = None
    node_name: str | None
    pod_ip: str | None
    containers: list[str]
    exec_allowed: bool
    delete_allowed: bool
    created_at: str


class KubePodsResponse(BaseModel):
    """Response envelope for GET /pods."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pods: list[KubePodItem]


class KubeServiceItem(BaseModel):
    """Service entry in GET /network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    name: str
    type: str
    cluster_ip: str | None
    ports: list[str]


class KubeHttpRouteItem(BaseModel):
    """Gateway API HTTPRoute summary in GET /network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    name: str
    hostnames: list[str]
    gateways: list[str]
    accepted: bool
    backend_refs: list[str] = Field(default_factory=list)


class KubeCertificateItem(BaseModel):
    """cert-manager Certificate summary in GET /network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    name: str
    ready: bool
    not_after: str | None


class KubeNetworkResponse(BaseModel):
    """Response envelope for GET /network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gateway_api_available: bool
    cert_manager_available: bool
    services: list[KubeServiceItem]
    http_routes: list[KubeHttpRouteItem]
    certificates: list[KubeCertificateItem]


class KubePvcItem(BaseModel):
    """PVC summary in GET /storage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    name: str
    phase: str
    capacity: str | None
    storage_class: str | None
    capacity_bytes: int | None = None
    used_bytes: int | None = None
    used_percent: float | None = None
    shared_fs: bool = False
    requested_bytes: int | None = None
    fs_capacity_bytes: int | None = None


class KubeStorageResponse(BaseModel):
    """Response envelope for GET /storage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pvcs: list[KubePvcItem]


class KubeEventItem(BaseModel):
    """Event entry in GET /events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    type: str
    reason: str
    involved_object: str
    message: str
    count: int
    last_seen: str


class KubeEventsResponse(BaseModel):
    """Response envelope for GET /events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    events: list[KubeEventItem]


class KubeContainerLastState(BaseModel):
    """Terminated container state details inside GET /pods/{namespace}/{pod}/diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str | None = None
    exit_code: int | None = None
    signal: int | None = None
    finished_at: str | None = None
    message: str | None = None


class KubeContainerDiagnostic(BaseModel):
    """Container crash/state details inside GET /pods/{namespace}/{pod}/diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    ready: bool
    restart_count: int
    state: Literal["running", "waiting", "terminated", "unknown"]
    waiting_reason: str | None = None
    waiting_message: str | None = None
    terminated_state: KubeContainerLastState | None = None
    last_state: KubeContainerLastState | None = None
    has_previous_logs: bool = False


class KubePodDiagnosticsResponse(BaseModel):
    """Response envelope for GET /pods/{namespace}/{pod}/diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    pod: str
    phase: str
    node_name: str | None = None
    restart_count: int
    has_previous_logs: bool
    containers: list[KubeContainerDiagnostic]
    probe_events: list[KubeEventItem]
    recent_events: list[KubeEventItem]


class KubeResourceManifestResponse(BaseModel):
    """Sanitized resource manifest response in GET /resources/{kind}/{namespace}/{name}/manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    namespace: str
    name: str
    redacted_fields: list[str]
    manifest: dict[str, Any]


class KubePodLogsResponse(BaseModel):
    """Response envelope for GET /pods/{namespace}/{pod}/logs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    pod: str
    container: str
    lines: list[str]


class KubeAggregatedLogLine(BaseModel):
    """Single log line tagged with pod and compact source identifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pod: str
    source: str
    container: str
    line: str


class KubeWorkloadLogsResponse(BaseModel):
    """Response envelope for GET /workloads/{kind}/{namespace}/{name}/logs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    namespace: str
    name: str
    pods: list[str]
    lines: list[KubeAggregatedLogLine]


class KubeActionPreviewRequest(BaseModel):
    """Request body for POST /actions/preview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: KubeActionId
    namespace: str = Field(default="", max_length=63)
    kind: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=253)
    replicas: int | None = Field(default=None, ge=0, le=100)


class KubeActionPreviewResponse(BaseModel):
    """Two-step action preview payload matching plugin_api_contracts.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str]
    expires_at: datetime


class KubeActionExecuteRequest(BaseModel):
    """Request body for POST /actions/execute."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=256)


class KubeActionExecuteResponse(BaseModel):
    """Action execution response matching plugin_api_contracts.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
