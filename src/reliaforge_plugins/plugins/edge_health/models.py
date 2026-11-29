"""Pydantic API models for the edge_health plugin."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel


class EdgeAttentionItem(BaseModel):
    """Single actionable edge health issue surfaced in summary responses."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    kind: Literal["http", "tcp", "tls", "dns"]
    target: str
    severity: Literal["warning", "danger"]
    detail: str


class EdgeHealthSummaryResponse(BaseModel):
    """Aggregated edge health counts matching the edge.health capability contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    targets_total: int = Field(ge=0)
    targets_healthy: int = Field(ge=0)
    targets_degraded: int = Field(ge=0)
    targets_down: int = Field(ge=0)
    certs_total: int = Field(ge=0)
    certs_expiring_soon: int = Field(ge=0)
    certs_expired: int = Field(ge=0)
    dns_total: int = Field(ge=0)
    dns_failing: int = Field(ge=0)
    min_cert_days_remaining: int | None = None
    issues: list[EdgeAttentionItem] = Field(default_factory=list)


class EndpointProbeResult(BaseModel):
    """Latest probe outcome and ring-buffered latency history for an endpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    kind: Literal["http", "tcp"]
    target: str
    status: Literal["healthy", "degraded", "down", "unknown"]
    status_code: int | None = None
    latency_ms: float | None = None
    latency_history_ms: list[float] = Field(default_factory=list)
    detail: str
    checked_at: datetime | None = None


class TlsCertResult(BaseModel):
    """Latest TLS handshake inspection result for one domain endpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    host: str
    port: int
    status: Literal["healthy", "expiring_soon", "expired", "error"]
    days_remaining: int | None = None
    not_after: datetime | None = None
    issuer: str
    subject: str
    sans: list[str] = Field(default_factory=list)
    detail: str
    checked_at: datetime | None = None


class DnsCheckResult(BaseModel):
    """Latest DNS record verification outcome."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    hostname: str
    record_type: Literal["A", "AAAA", "CNAME"]
    resolver: str
    status: Literal["healthy", "mismatch", "error"]
    expected_values: list[str] = Field(default_factory=list)
    resolved_values: list[str] = Field(default_factory=list)
    latency_ms: float | None = None
    detail: str
    checked_at: datetime | None = None


class EdgeHealthSnapshotResponse(BaseModel):
    """Full edge health snapshot returned to the operator console."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    last_probed_at: datetime | None = None
    summary: EdgeHealthSummaryResponse
    targets: list[EndpointProbeResult] = Field(default_factory=list)
    tls_certs: list[TlsCertResult] = Field(default_factory=list)
    dns_checks: list[DnsCheckResult] = Field(default_factory=list)


class EdgeActionPreviewRequest(BaseModel):
    """Preview request for edge_health manual actions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["probe_now"]


class EdgeActionPreviewResponse(BaseModel):
    """Two-step preview response issuing a single-use confirmation token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: Literal["probe_now"]
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str] = Field(default_factory=list)
    expires_at: datetime


class EdgeActionExecuteRequest(BaseModel):
    """Single-use confirmation token submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)


class EdgeActionExecuteResponse(BaseModel):
    """Executed edge_health action outcome with audit trail reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
