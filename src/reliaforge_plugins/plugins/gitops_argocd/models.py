"""Pydantic API models for the gitops_argocd plugin."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel

ArgoAction = Literal["refresh", "hard_refresh", "sync", "rollback"]


class ArgoApplication(BaseModel):
    """Normalized summary view of one Argo CD application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    project: str
    namespace: str
    sync_status: str
    health_status: str
    revision: str
    repo_url: str = ""
    self_heal: bool
    prune: bool
    out_of_sync_count: int = Field(ge=0)
    web_url: str
    allowed_actions: list[str]


class ArgoResource(BaseModel):
    """Normalized resource node inside an Argo CD application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    namespace: str
    name: str
    status: str
    health: str
    health_message: str = ""
    uid: str = ""
    parent_refs: list[str] = Field(default_factory=list)
    depth: int = 0


class ArgoApplicationsResponse(BaseModel):
    """Top-level application inventory payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    argocd_web_url: str
    applications: list[ArgoApplication]


class ArgoResourceDiff(BaseModel):
    """Normalized unified diff for one managed Argo CD resource."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    group: str = ""
    namespace: str = ""
    name: str
    status: str = "OutOfSync"
    unified_diff: str
    redacted: bool = False


class ArgoApplicationDiffResponse(BaseModel):
    """Live vs desired manifest diff payload for an Argo CD application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    has_diff: bool
    total_resources: int = Field(ge=0)
    changed_resources: int = Field(ge=0)
    diffs: list[ArgoResourceDiff]


class ArgoRevisionHistoryItem(BaseModel):
    """Normalized deployment history record from Argo CD."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: int = Field(ge=0)
    revision: str
    deployed_at: str = ""
    deploy_started_at: str | None = None
    source_repo: str = ""
    initiated_by: str = ""


class ArgoApplicationDetailResponse(ArgoApplication):
    """Application detail payload including managed resources, history, and rollback policy."""

    resources: list[ArgoResource]
    auto_sync: bool = False
    rollback_blocked_reason: str | None = None
    history: list[ArgoRevisionHistoryItem] = Field(default_factory=list)


class ArgoActionPreviewRequest(BaseModel):
    """Requested guarded action to preview on an Argo CD application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: ArgoAction
    revision_id: int | None = Field(default=None, ge=0)


class ArgoActionPreviewResponse(BaseModel):
    """Two-step preview response matching the frozen plugin HTTP contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str]
    expires_at: datetime


class ArgoActionExecuteRequest(BaseModel):
    """Single-use confirmation token submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)


class ArgoActionExecuteResponse(BaseModel):
    """Executed Argo CD action outcome with audit reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
