"""Strict Pydantic API models for the docker_compose plugin."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel

DockerActionType = Literal[
    "start",
    "stop",
    "restart",
    "restart_stack",
    "pull_stack",
    "recreate_stack",
]
DockerTargetType = Literal["container", "stack"]


class DockerAttentionItem(BaseModel):
    """Attention item surfaced by docker.inventory summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    kind: Literal["container_unhealthy", "container_exited", "stack_degraded"]
    target: str
    severity: Literal["warning", "danger"]
    detail: str


class DockerSummaryResponse(BaseModel):
    """Top-level Docker inventory summary matching docker.inventory capability."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    stacks_total: int = Field(ge=0)
    stacks_healthy: int = Field(ge=0)
    containers_total: int = Field(ge=0)
    containers_running: int = Field(ge=0)
    containers_unhealthy: int = Field(ge=0)
    containers_exited: int = Field(ge=0)
    issues: list[DockerAttentionItem] = Field(default_factory=list)


class DockerStack(BaseModel):
    """Aggregated Docker Compose project status."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    status: Literal["healthy", "degraded", "stopped"]
    containers_total: int = Field(ge=0)
    containers_running: int = Field(ge=0)
    containers_unhealthy: int = Field(ge=0)
    containers_exited: int = Field(ge=0)
    services: list[str] = Field(default_factory=list)
    config_files: list[str] = Field(default_factory=list)
    working_dir: str = ""
    has_compose_file: bool = False
    drift_detected: bool = False
    allowed_actions: list[str] = Field(default_factory=list)


class DockerStacksResponse(BaseModel):
    """Compose stacks inventory payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    stacks: list[DockerStack] = Field(default_factory=list)


class DockerContainer(BaseModel):
    """Normalized summary of one Docker container."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    short_id: str
    name: str
    image: str
    state: str
    health_status: str = "none"
    status_text: str = ""
    project: str = ""
    service: str = ""
    created_at: str = ""
    ports: list[str] = Field(default_factory=list)
    cpu_percent: float | None = None
    mem_usage_bytes: int | None = None
    mem_limit_bytes: int | None = None
    mem_percent: float | None = None
    allowed_actions: list[str] = Field(default_factory=list)
    exec_allowed: bool = False


class DockerContainersResponse(BaseModel):
    """Container inventory payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    containers: list[DockerContainer] = Field(default_factory=list)


class DockerMount(BaseModel):
    """Normalized mount entry for a container."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str
    source: str
    destination: str
    mode: str = ""
    rw: bool = True


class DockerNetworkAttachment(BaseModel):
    """Normalized network attachment for a container."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    ip_address: str = ""
    mac_address: str = ""
    aliases: list[str] = Field(default_factory=list)


class DockerContainerDetailResponse(BaseModel):
    """Detailed container inspect and one-shot resource telemetry (env keys only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    short_id: str
    name: str
    image: str
    state: str
    health_status: str = "none"
    status_text: str = ""
    project: str = ""
    service: str = ""
    created_at: str = ""
    started_at: str = ""
    restart_count: int = Field(default=0, ge=0)
    exit_code: int | None = None
    command: list[str] = Field(default_factory=list)
    ports: list[str] = Field(default_factory=list)
    cpu_percent: float | None = None
    mem_usage_bytes: int | None = None
    mem_limit_bytes: int | None = None
    mem_percent: float | None = None
    net_rx_bytes: int | None = None
    net_tx_bytes: int | None = None
    pids: int | None = None
    mounts: list[DockerMount] = Field(default_factory=list)
    networks: list[DockerNetworkAttachment] = Field(default_factory=list)
    env_keys: list[str] = Field(default_factory=list)
    labels: dict[str, str] = Field(default_factory=dict)
    allowed_actions: list[str] = Field(default_factory=list)
    exec_allowed: bool = False


class DockerStackDiffResponse(BaseModel):
    """Compose configuration drift preview comparing running state vs YAML."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str
    compose_file: str
    has_changes: bool
    unified_diff: str
    summary: str
    services_changed: list[str] = Field(default_factory=list)
    redacted_envs: list[str] = Field(default_factory=list)


class DockerLogLine(BaseModel):
    """One demultiplexed container log line."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: str | None = None
    stream: Literal["stdout", "stderr", "tty"] = "stdout"
    message: str


class DockerLogsResponse(BaseModel):
    """Bounded historical container logs payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    container_id: str
    container_name: str
    lines: list[DockerLogLine] = Field(default_factory=list)


class DockerActionPreviewRequest(BaseModel):
    """Requested guarded action to preview on a container or stack."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_type: DockerTargetType
    target: str = Field(min_length=1, max_length=128)
    action: DockerActionType


class DockerActionPreviewResponse(BaseModel):
    """Two-step preview response with single-use intent token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target_type: DockerTargetType
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str] = Field(default_factory=list)
    expires_at: datetime


class DockerActionExecuteRequest(BaseModel):
    """Single-use confirmation token submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)


class DockerActionExecuteResponse(BaseModel):
    """Executed Docker action outcome with audit reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
