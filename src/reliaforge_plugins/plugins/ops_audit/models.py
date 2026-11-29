"""HTTP response models for the ops_audit plugin API contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel

AuditHttpStatus = Literal["succeeded", "failed", "blocked"]
AuditExportFormat = Literal["jsonl", "csv"]


class AuditHttpEntry(BaseModel):
    """Single audit log entry matching plugin_api_contracts.md Section 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    occurred_at: str
    actor: str
    plugin_id: str
    action_id: str
    target: str
    risk: RiskLevel
    status: AuditHttpStatus
    summary: str
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class AuditEntriesResponse(BaseModel):
    """Paginated audit entry list response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int
    entries: list[AuditHttpEntry]


class AuditSummary24h(BaseModel):
    """Rolling 24-hour audit outcome counters."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int
    succeeded: int
    failed: int
    blocked: int


class AuditSummaryResponse(BaseModel):
    """Persistence status and aggregate entry counts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    persistent: bool
    total_entries: int
    last_24h: AuditSummary24h
    webhook_enabled: bool = False
