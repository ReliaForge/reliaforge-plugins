"""Pydantic API models for the storage_backup plugin."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel

MountKind = Literal["nfs", "smb", "zfs", "local"]
MountStatus = Literal["healthy", "warning", "unmounted", "sentinel_missing", "critical", "error"]
SourceKind = Literal["local", "proxmox"]
PoolBackend = Literal["zfs", "btrfs", "mdadm", "local", "http", "proxmox"]
PoolState = Literal["online", "degraded", "faulted", "offline", "unknown"]
ScrubStatus = Literal["healthy", "in_progress", "errors", "unknown"]
PoolStatus = Literal["healthy", "warning", "degraded", "error"]
DiskStatus = Literal["healthy", "warning", "danger"]
BackupKind = Literal["directory", "manifest", "http", "proxmox_vzdump"]
BackupStatus = Literal["fresh", "stale", "failed", "missing"]


class StorageAttentionItem(BaseModel):
    """Attention item surfaced in summary and overview aggregations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    kind: Literal["mount", "pool", "backup"]
    target: str
    severity: Literal["warning", "danger"]
    detail: str


class StorageBackupSummaryResponse(BaseModel):
    """Summary payload matching the storage.backup capability contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    mounts_total: int
    mounts_healthy: int
    mounts_unhealthy: int
    pools_total: int
    pools_degraded: int
    backups_total: int
    backups_fresh: int
    backups_stale: int
    backups_failed: int
    issues: list[StorageAttentionItem]


class MountpointHealth(BaseModel):
    """Health snapshot of one configured mountpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    path: str
    kind: MountKind
    mounted: bool
    sentinel_ok: bool
    non_empty: bool
    total_bytes: int
    used_bytes: int
    free_bytes: int
    used_percent: float
    status: MountStatus
    detail: str
    checked_at: datetime | None


class StoragePoolHealth(BaseModel):
    """Health snapshot of one configured or federated storage pool."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    backend: PoolBackend
    source: SourceKind = "local"
    node: str | None = None
    state: PoolState
    scrub_status: ScrubStatus
    last_scrub_at: datetime | None
    error_count: int
    total_bytes: int
    used_bytes: int
    free_bytes: int
    used_percent: float
    status: PoolStatus
    detail: str
    checked_at: datetime | None


class DiskSmartHealth(BaseModel):
    """Physical disk SMART and wearout telemetry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    node: str
    devpath: str
    model: str = ""
    disk_type: str = "unknown"
    size_bytes: int = 0
    health: str = "UNKNOWN"
    wearout: int | None = None
    temperature_c: int | None = None
    used: str = ""
    status: DiskStatus
    detail: str


class BackupSlaStatus(BaseModel):
    """Freshness SLA evaluation for one backup target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    kind: BackupKind
    source: SourceKind = "local"
    node: str | None = None
    last_snapshot_id: str
    last_success_at: datetime | None
    age_hours: float | None
    max_age_hours: float
    size_bytes: int | None
    status: BackupStatus
    detail: str
    checked_at: datetime | None


class StorageBackupSnapshotResponse(BaseModel):
    """Full storage_backup snapshot returned by GET /snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    last_checked_at: datetime | None
    summary: StorageBackupSummaryResponse
    mounts: list[MountpointHealth]
    pools: list[StoragePoolHealth]
    backups: list[BackupSlaStatus]
    disks: list[DiskSmartHealth] = Field(default_factory=list)


class StorageActionPreviewRequest(BaseModel):
    """Requested guarded action to preview on storage_backup."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["check_now"]


class StorageActionPreviewResponse(BaseModel):
    """Two-step preview response matching the frozen plugin HTTP contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str]
    expires_at: datetime


class StorageActionExecuteRequest(BaseModel):
    """Single-use confirmation token submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)


class StorageActionExecuteResponse(BaseModel):
    """Executed storage_backup action outcome with audit reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
