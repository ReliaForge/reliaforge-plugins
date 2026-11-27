"""Pydantic API and configuration models for infra_overview."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from reliaforge_plugins._shared.intents import RiskLevel


class DeepLink(BaseModel):
    """External UI deep link matching frozen plugin API contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=80)
    href: str = Field(min_length=1, max_length=2048)

    @field_validator("href")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("href must be an http or https URL")
        return cleaned


class CatalogItemConfig(BaseModel):
    """Static service catalog item configured in RELIAFORGE_INFRA_OVERVIEW_CATALOG_JSON."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(default="Apps", min_length=1, max_length=64)
    workload_ref: str | None = Field(default=None, max_length=200)
    proxmox_vmid: int | None = Field(default=None, ge=1)
    summary: str | None = Field(default=None, max_length=200)
    links: list[DeepLink] = Field(default_factory=list)


CatalogEntryConfig = CatalogItemConfig


class ProviderHealthSummary(BaseModel):
    """Aggregated availability and status summary for one optional provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    status: Literal["healthy", "degraded", "unavailable"]
    summary: str
    metrics: dict[str, int] = Field(default_factory=dict)


class TopologyK8sNodeDetail(BaseModel):
    """Kubernetes node metrics attached to a mapped Proxmox guest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    ready: bool = True
    pods_running: int = 0
    pods_total: int = 0
    cpu_ratio: float | None = None
    mem_ratio: float | None = None


class TopologyGuest(BaseModel):
    """Proxmox VM or LXC guest optionally mapped to a Kubernetes node."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    vmid: int
    kind: str
    name: str
    status: str
    cpu_ratio: float | None = None
    mem_ratio: float | None = None
    k8s_node: str | None = None
    k8s_node_detail: TopologyK8sNodeDetail | None = None


class TopologyHost(BaseModel):
    """Proxmox host and its hosted guests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    status: str
    cpu_ratio: float
    mem_ratio: float
    guests: list[TopologyGuest]


class KubernetesOverviewSummary(BaseModel):
    """Compact Kubernetes cluster status summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    nodes_ready: int = 0
    nodes_total: int = 0
    pods_running: int = 0
    pods_total: int = 0
    pods_succeeded: int = 0
    pods_failed: int = 0
    pods_pending: int = 0
    pods_unhealthy: int = 0
    warning_events: int = 0
    restarting_pods: int = 0


class AlertsOverviewSummary(BaseModel):
    """Compact Alertmanager firing, silenced, and meta alert counts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    firing: int = 0
    silenced: int = 0
    meta: int = 0


class ArgoCdOverviewSummary(BaseModel):
    """Compact Argo CD application sync and health summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int = 0
    synced: int = 0
    healthy: int = 0
    out_of_sync: int = 0
    degraded: int = 0


class RecentAuditItem(BaseModel):
    """Normalized recent audit entry matching ops_audit public JSON shape."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    occurred_at: datetime
    actor: str
    plugin_id: str
    action_id: str
    target: str
    risk: RiskLevel
    status: Literal["succeeded", "failed", "blocked"]
    summary: str
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class CatalogEntryView(BaseModel):
    """Resolved service catalog entry enriched with workload or guest readiness."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    category: str
    status: Literal["healthy", "degraded", "stopped", "unknown"]
    summary: str
    workload_ref: str | None = None
    proxmox_vmid: int | None = None
    links: list[DeepLink] = Field(default_factory=list)


class AttentionItem(BaseModel):
    """Actionable anomaly surfaced in the overview attention strip."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    source: Literal["observability", "kubernetes", "gitops_argocd", "proxmox"]
    severity: Literal["warning", "danger"]
    kind: str
    target: str
    count: int | None = None
    detail: str
    route: str


class InfraSnapshotResponse(BaseModel):
    """Cross-layer infrastructure snapshot returned by GET /snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    generated_at: datetime
    providers: list[ProviderHealthSummary]
    attention_items: list[AttentionItem] = Field(default_factory=list)
    topology: list[TopologyHost]
    kubernetes: KubernetesOverviewSummary
    alerts: AlertsOverviewSummary
    argocd: ArgoCdOverviewSummary
    recent_audit: list[RecentAuditItem]
    catalog: list[CatalogEntryView]
    platform_links: list[DeepLink]
