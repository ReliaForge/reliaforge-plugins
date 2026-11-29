"""Pydantic models for Proxmox VE API contracts and internal snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from reliaforge_plugins._shared.intents import RiskLevel

GuestKind = Literal["qemu", "lxc"]
RrdTimeframe = Literal["hour", "day", "week"]
ProxmoxActionId = Literal[
    "start",
    "shutdown",
    "reboot",
    "stop",
    "create_snapshot",
    "rollback_snapshot",
    "delete_snapshot",
]


@dataclass(frozen=True)
class ProxmoxHealthSnapshot:
    """In-memory health snapshot updated by the background poller."""

    configured: bool
    nodes_online: int = 0
    last_poll_ok: bool | None = None


class ProxmoxNodeItem(BaseModel):
    """Node status summary in GET /overview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    status: str
    cpu_ratio: float
    max_cpu: int
    mem_used_bytes: int
    mem_total_bytes: int
    uptime_seconds: int
    pve_version: str


class ProxmoxOverviewCounts(BaseModel):
    """Running and total VM/LXC counts across the cluster."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    vms_running: int
    vms_total: int
    lxcs_running: int
    lxcs_total: int


class ProxmoxOverviewResponse(BaseModel):
    """Response envelope for GET /overview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    read_only: bool
    console_web_url: str | None
    nodes: list[ProxmoxNodeItem]
    counts: ProxmoxOverviewCounts


class ProxmoxGuestItem(BaseModel):
    """QEMU VM or LXC container entry in GET /nodes/{node}/guests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    vmid: int
    kind: GuestKind
    name: str
    status: str
    cpu_ratio: float
    cpus: int
    mem_used_bytes: int
    mem_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    uptime_seconds: int
    tags: list[str]
    allowed_actions: list[str]
    terminal_available: bool
    console_url: str | None
    ip_addresses: list[str] = Field(default_factory=list)
    primary_ip: str | None = None


class ProxmoxClusterGuest(ProxmoxGuestItem):
    """Cluster-wide guest entry with host node for proxmox.inventory.list_all_guests()."""

    node: str


class ProxmoxGuestsResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/guests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    guests: list[ProxmoxGuestItem]


class ProxmoxStorageItem(BaseModel):
    """Storage pool capacity summary in GET /nodes/{node}/storage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    storage: str
    type: str
    active: bool
    used_bytes: int
    total_bytes: int
    avail_bytes: int
    used_fraction: float
    content: list[str] = Field(default_factory=list)


class ProxmoxStorageResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/storage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    storages: list[ProxmoxStorageItem]


class ProxmoxRrdPoint(BaseModel):
    """Single telemetry point returned by RRD endpoints."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int
    cpu_ratio: float
    mem_used_bytes: int
    mem_total_bytes: int
    netin_bps: float
    netout_bps: float


class ProxmoxRrdResponse(BaseModel):
    """Response envelope for node and guest RRD series."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timeframe: RrdTimeframe
    points: list[ProxmoxRrdPoint]


class ProxmoxTaskItem(BaseModel):
    """Node task entry in GET /nodes/{node}/tasks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    upid: str
    type: str
    status: str
    state: Literal["running", "stopped"]
    user: str
    starttime: int
    endtime: int | None
    vmid: str | None


class ProxmoxTasksResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/tasks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    tasks: list[ProxmoxTaskItem]


class ProxmoxLogLine(BaseModel):
    """Numbered log line in task logs and syslog."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    n: int
    t: str


class ProxmoxTaskLogResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/tasks/{upid}/log."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    upid: str
    state: Literal["running", "stopped"]
    exitstatus: str | None
    lines: list[ProxmoxLogLine]


class ProxmoxSyslogResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/syslog."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    lines: list[ProxmoxLogLine]


class ProxmoxActionPreviewRequest(BaseModel):
    """Request body for POST /nodes/{node}/{kind}/{vmid}/actions/preview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: ProxmoxActionId
    snapname: str | None = None
    description: str | None = None
    include_ram: bool = False


class ProxmoxSnapshotItem(BaseModel):
    """Single VM or LXC snapshot entry in GET /nodes/{node}/{kind}/{vmid}/snapshots."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str = ""
    snaptime: int | None = None
    vmstate: bool = False
    parent: str | None = None
    is_current: bool = False


class ProxmoxSnapshotsResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/{kind}/{vmid}/snapshots."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    kind: GuestKind
    vmid: int
    snapshots: list[ProxmoxSnapshotItem]


class ProxmoxBackupJobItem(BaseModel):
    """Recent vzdump/PBS backup job entry in GET /nodes/{node}/backups."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    upid: str
    vmid: str | None = None
    guest_name: str | None = None
    status: str
    state: Literal["running", "stopped"]
    starttime: int
    endtime: int | None = None
    duration_seconds: int | None = None
    size_bytes: int | None = None
    storage: str | None = None
    volid: str | None = None
    ok: bool


class ProxmoxBackupsResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/backups."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    stale_threshold_hours: int
    last_success_timestamp: int | None = None
    age_hours: float | None = None
    stale: bool
    total_recent: int
    failed_recent: int
    jobs: list[ProxmoxBackupJobItem]


class ProxmoxDiskItem(BaseModel):
    """Physical disk SMART and hardware health entry in GET /nodes/{node}/disks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    devpath: str
    model: str = ""
    serial: str = ""
    size_bytes: int
    disk_type: str
    health: str
    wearout: int | None = None
    temperature_c: int | None = None
    used: str = ""


class ProxmoxZfsPoolItem(BaseModel):
    """ZFS pool health summary in GET /nodes/{node}/disks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    health: str
    size_bytes: int
    alloc_bytes: int
    free_bytes: int
    frag_percent: float | None = None
    degraded: bool


class ProxmoxDisksResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/disks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    disks: list[ProxmoxDiskItem]
    zfs_pools: list[ProxmoxZfsPoolItem]
    has_warnings: bool


class ProxmoxAgentInterface(BaseModel):
    """Network interface entry reported by QEMU Guest Agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    mac_address: str = ""
    ip_addresses: list[str] = Field(default_factory=list)


class ProxmoxAgentFilesystem(BaseModel):
    """Filesystem usage entry reported by QEMU Guest Agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    mountpoint: str
    fs_type: str
    used_bytes: int
    total_bytes: int
    used_fraction: float


class ProxmoxGuestAgentResponse(BaseModel):
    """Response envelope for GET /nodes/{node}/qemu/{vmid}/agent-info."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: str
    vmid: int
    agent_running: bool
    available: bool = True
    reason: str | None = None
    ip_addresses: list[str]
    interfaces: list[ProxmoxAgentInterface]
    filesystems: list[ProxmoxAgentFilesystem]


class ProxmoxActionPreviewResponse(BaseModel):
    """Two-step action preview payload matching plugin_api_contracts.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    action_id: str
    target: str
    risk: RiskLevel
    summary: str
    warnings: list[str]
    expires_at: datetime


class ProxmoxActionExecuteRequest(BaseModel):
    """Request body for POST /nodes/{node}/{kind}/{vmid}/actions/execute."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=256)


class ProxmoxActionExecuteResponse(BaseModel):
    """Action execution response matching plugin_api_contracts.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    action_id: str
    target: str
    status: Literal["succeeded", "failed", "blocked"]
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)
