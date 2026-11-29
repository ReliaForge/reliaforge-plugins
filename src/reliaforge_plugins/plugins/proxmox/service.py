"""Proxmox VE inventory, telemetry, task log, syslog, and guarded action service."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import math
import re
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

import httpx

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import (
    RoleName,
    enforce_minimum_role,
    require_audit_recorder,
)
from reliaforge_plugins._shared.intents import IntentStore, RiskLevel

from .client import (
    ProxmoxClient,
    ProxmoxError,
    ProxmoxNotConfiguredError,
    ProxmoxUpstreamError,
    ProxmoxValidationError,
)
from .models import (
    GuestKind,
    ProxmoxActionExecuteResponse,
    ProxmoxActionId,
    ProxmoxActionPreviewResponse,
    ProxmoxAgentFilesystem,
    ProxmoxAgentInterface,
    ProxmoxBackupJobItem,
    ProxmoxBackupsResponse,
    ProxmoxClusterGuest,
    ProxmoxDiskItem,
    ProxmoxDisksResponse,
    ProxmoxGuestAgentResponse,
    ProxmoxGuestItem,
    ProxmoxGuestsResponse,
    ProxmoxHealthSnapshot,
    ProxmoxLogLine,
    ProxmoxNodeItem,
    ProxmoxOverviewCounts,
    ProxmoxOverviewResponse,
    ProxmoxRrdPoint,
    ProxmoxRrdResponse,
    ProxmoxSnapshotItem,
    ProxmoxSnapshotsResponse,
    ProxmoxStorageItem,
    ProxmoxStorageResponse,
    ProxmoxSyslogResponse,
    ProxmoxTaskItem,
    ProxmoxTaskLogResponse,
    ProxmoxTasksResponse,
    ProxmoxZfsPoolItem,
    RrdTimeframe,
)
from .settings import ProxmoxSettings

_NODE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_UPID_PATTERN = re.compile(r"^[A-Za-z0-9:._@!-]{1,256}$")
_SNAPNAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
_ADMIN_ACTIONS = frozenset({"stop", "rollback_snapshot", "delete_snapshot"})
_SNAPSHOT_ACTIONS = frozenset({"create_snapshot", "rollback_snapshot", "delete_snapshot"})
_IGNORED_IFACE_EXACT = frozenset({"lo"})
_IGNORED_IFACE_PREFIXES = ("veth", "docker", "br-", "cni", "flannel", "cilium")
_BACKUP_VOLID_VMID_RE = re.compile(r"(?:vzdump-(?:qemu|lxc)-(\d+)-|/(?:vm|ct)/(\d+)/)")
_TEMP_INT_RE = re.compile(r"(-?\d+)")
_SMART_NVME_TEMP_RE = re.compile(
    r"(?im)^(?:Composite\s+)?Temperature(?:\s+Sensor\s+\d+)?:\s*(-?\d+)\s*(?:°?\s*C(?:elsius)?)\b"
)
_SMART_SCSI_TEMP_RE = re.compile(
    r"(?im)^Current\s+Drive\s+Temperature:\s*(-?\d+)\s*(?:°?\s*C(?:elsius)?)\b"
)
_SMART_ATA_TEMP_RE = re.compile(r"(?im)^\s*(?:194|190)\s+\S*Temperature\S*\s+.*?\s-\s+(-?\d+)\b")
_T = TypeVar("_T")


class ProxmoxPolicyError(PermissionError):
    """Raised when read_only or VMID allowlists reject an operation."""


class ProxmoxAuditUnavailableError(RuntimeError):
    """Raised when fail-closed audit persistence fails before upstream mutation."""


@dataclass(frozen=True)
class _PendingProxmoxAction:
    action_id: ProxmoxActionId
    payload: dict[str, Any]
    expires_at: float


def validate_node_name(node: str) -> str:
    """Validate a Proxmox node identifier against path traversal."""

    cleaned = node.strip()
    if _NODE_PATTERN.fullmatch(cleaned) is None or ".." in cleaned:
        raise ProxmoxValidationError("invalid proxmox node name")
    return cleaned


def validate_upid(upid: str) -> str:
    """Validate a Proxmox UPID task identifier."""

    cleaned = upid.strip()
    if _UPID_PATTERN.fullmatch(cleaned) is None or ".." in cleaned:
        raise ProxmoxValidationError("invalid proxmox task UPID")
    return cleaned


def validate_snapname(snapname: str | None) -> str:
    """Validate a Proxmox snapshot name against strict naming and path safety."""

    if snapname is None:
        raise ProxmoxValidationError("snapname is required for snapshot actions")
    cleaned = snapname.strip()
    if _SNAPNAME_PATTERN.fullmatch(cleaned) is None or cleaned.lower() == "current":
        raise ProxmoxValidationError("invalid proxmox snapshot name")
    return cleaned


def _as_optional_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        cleaned = value.strip().rstrip("%")
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
            return int(parsed) if math.isfinite(parsed) else None
        except ValueError:
            return None
    return None


def _as_optional_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return round(parsed, 2) if math.isfinite(parsed) else None
    if isinstance(value, str):
        cleaned = value.strip().rstrip("%")
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
            return round(parsed, 2) if math.isfinite(parsed) else None
        except ValueError:
            return None
    return None


def _is_ignored_interface(name: str) -> bool:
    cleaned = name.strip().lower()
    return cleaned in _IGNORED_IFACE_EXACT or cleaned.startswith(_IGNORED_IFACE_PREFIXES)


def _normalize_ip_token(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().split("/", 1)[0].strip()
    if not cleaned:
        return None
    candidate = cleaned.split("%", 1)[0].strip()
    if not candidate:
        return None
    try:
        ip_obj = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
        return None
    return candidate


def _pick_primary_ip(ips: list[str]) -> str | None:
    for addr in ips:
        try:
            if isinstance(ipaddress.ip_address(addr), ipaddress.IPv4Address):
                return addr
        except ValueError:
            continue
    return ips[0] if ips else None


def _parse_storage_content(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [token.strip() for token in raw.split(",") if token.strip()]
    if isinstance(raw, list):
        return [str(token).strip() for token in raw if str(token).strip()]
    return []


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    if isinstance(value, str):
        try:
            parsed = float(value)
            return parsed if math.isfinite(parsed) else default
        except ValueError:
            return default
    return default


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return default
    return default


def _parse_tags(raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    tokens = re.split(r"[;,]", raw)
    return [token.strip() for token in tokens if token.strip()]


def _guest_allowed_actions(
    settings: ProxmoxSettings,
    vmid: int,
    status_text: str,
) -> list[str]:
    if settings.read_only or vmid not in settings.allowed_action_vmids:
        return []
    normalized = status_text.lower()
    if normalized == "running":
        return ["shutdown", "reboot", "stop"]
    if normalized == "stopped":
        return ["start"]
    return ["start", "shutdown", "reboot", "stop"]


def _guest_console_url(settings: ProxmoxSettings, kind: GuestKind, vmid: int) -> str | None:
    base = settings.effective_console_web_url()
    if not base:
        return None
    return f"{base}/#v1:0:={kind}/{vmid}"


def _build_guest_item(
    raw: Mapping[str, Any],
    *,
    kind: GuestKind,
    settings: ProxmoxSettings,
) -> ProxmoxGuestItem:
    vmid = _as_int(raw.get("vmid"))
    status_text = str(raw.get("status") or "unknown")
    return ProxmoxGuestItem(
        vmid=vmid,
        kind=kind,
        name=str(raw.get("name") or f"{kind}-{vmid}"),
        status=status_text,
        cpu_ratio=round(_as_float(raw.get("cpu")), 6),
        cpus=_as_int(raw.get("cpus") or raw.get("maxcpu")),
        mem_used_bytes=_as_int(raw.get("mem")),
        mem_total_bytes=_as_int(raw.get("maxmem")),
        disk_used_bytes=_as_int(raw.get("disk")),
        disk_total_bytes=_as_int(raw.get("maxdisk")),
        uptime_seconds=_as_int(raw.get("uptime")),
        tags=_parse_tags(raw.get("tags")),
        allowed_actions=_guest_allowed_actions(settings, vmid, status_text),
        terminal_available=(
            kind == "lxc" and settings.enable_terminal and vmid in settings.allowed_terminal_vmids
        ),
        console_url=_guest_console_url(settings, kind, vmid),
    )


def _map_rrd_points(raw_points: object) -> list[ProxmoxRrdPoint]:
    if not isinstance(raw_points, list):
        return []
    points: list[ProxmoxRrdPoint] = []
    for item in raw_points:
        if not isinstance(item, Mapping):
            continue
        ts = _as_int(item.get("time"))
        if ts <= 0:
            continue
        points.append(
            ProxmoxRrdPoint(
                time=ts,
                cpu_ratio=round(_as_float(item.get("cpu")), 6),
                mem_used_bytes=_as_int(item.get("memused") or item.get("mem")),
                mem_total_bytes=_as_int(item.get("memtotal") or item.get("maxmem")),
                netin_bps=round(_as_float(item.get("netin")), 2),
                netout_bps=round(_as_float(item.get("netout")), 2),
            )
        )
    return points


def _map_log_lines(raw_lines: object) -> list[ProxmoxLogLine]:
    if not isinstance(raw_lines, list):
        return []
    lines: list[ProxmoxLogLine] = []
    for index, item in enumerate(raw_lines, start=1):
        if isinstance(item, Mapping):
            lines.append(
                ProxmoxLogLine(
                    n=_as_int(item.get("n"), index),
                    t=str(item.get("t") or ""),
                )
            )
    return lines


def _map_snapshots(raw_snapshots: object) -> list[ProxmoxSnapshotItem]:
    if not isinstance(raw_snapshots, list):
        return []
    items: list[ProxmoxSnapshotItem] = []
    for item in raw_snapshots:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name.lower() == "current":
            continue
        parent_raw = item.get("parent")
        parent = str(parent_raw).strip() if isinstance(parent_raw, str) else ""
        items.append(
            ProxmoxSnapshotItem(
                name=name,
                description=str(item.get("description") or ""),
                snaptime=_as_optional_int(item.get("snaptime")),
                vmstate=bool(_as_int(item.get("vmstate"))),
                parent=parent or None,
                is_current=False,
            )
        )
    items.sort(key=lambda entry: (-(entry.snaptime or 0), entry.name))
    return items


@dataclass(frozen=True)
class _BackupVolume:
    storage: str
    volid: str
    vmid: str | None
    ctime: int
    size_bytes: int | None


def _parse_volid_vmid(volid: str) -> str | None:
    match = _BACKUP_VOLID_VMID_RE.search(volid)
    if not match:
        return None
    return match.group(1) or match.group(2)


def _map_backup_volume(storage: str, item: Mapping[str, Any]) -> _BackupVolume:
    volid = str(item.get("volid") or "").strip()
    raw_vmid = item.get("vmid")
    vmid_str = str(raw_vmid).strip() if raw_vmid not in (None, "") else _parse_volid_vmid(volid)
    raw_size = item.get("size") if item.get("size") is not None else item.get("size_bytes")
    return _BackupVolume(
        storage=storage,
        volid=volid,
        vmid=vmid_str or None,
        ctime=_as_int(item.get("ctime")),
        size_bytes=_as_optional_int(raw_size),
    )


def _volume_window_distance(ctime: int, starttime: int, endtime: int | None) -> int | None:
    if ctime <= 0 or starttime <= 0:
        return None
    end = endtime if endtime is not None and endtime >= starttime else starttime
    if ctime < starttime - 60 or ctime > end + 60:
        return None
    if starttime <= ctime <= end:
        return 0
    return starttime - ctime if ctime < starttime else ctime - end


def _resolve_guest_name(vmid: str | None, guest_names: Mapping[str, str]) -> str | None:
    if not vmid or "," in vmid:
        return None
    return guest_names.get(vmid)


def _enrich_single_vm_job(
    job: ProxmoxBackupJobItem,
    volumes: list[_BackupVolume],
    used_indices: set[int],
    guest_names: Mapping[str, str],
) -> ProxmoxBackupJobItem:
    assert job.vmid is not None
    guest_name = job.guest_name or _resolve_guest_name(job.vmid, guest_names)
    if not job.ok:
        return job.model_copy(update={"guest_name": guest_name})
    best_idx: int | None = None
    best_dist: int | None = None
    for idx, vol in enumerate(volumes):
        if idx in used_indices or vol.vmid != job.vmid:
            continue
        if job.storage and vol.storage != job.storage:
            continue
        dist = _volume_window_distance(vol.ctime, job.starttime, job.endtime)
        if dist is not None and (best_dist is None or dist < best_dist):
            best_idx = idx
            best_dist = dist
    if best_idx is None:
        return job.model_copy(update={"guest_name": guest_name})
    used_indices.add(best_idx)
    matched = volumes[best_idx]
    return job.model_copy(
        update={
            "guest_name": guest_name,
            "storage": job.storage or matched.storage,
            "size_bytes": job.size_bytes if job.size_bytes is not None else matched.size_bytes,
            "volid": job.volid or (matched.volid or None),
        }
    )


def _enrich_multi_vm_job(
    job: ProxmoxBackupJobItem,
    volumes: list[_BackupVolume],
    used_indices: set[int],
    guest_names: Mapping[str, str],
) -> ProxmoxBackupJobItem:
    if not job.ok:
        return job
    target_vmids = (
        {part.strip() for part in job.vmid.split(",") if part.strip()}
        if job.vmid is not None
        else None
    )
    matched_indices = [
        idx
        for idx, vol in enumerate(volumes)
        if idx not in used_indices
        and (target_vmids is None or vol.vmid in target_vmids)
        and (not job.storage or vol.storage == job.storage)
        and _volume_window_distance(vol.ctime, job.starttime, job.endtime) is not None
    ]
    if not matched_indices:
        return job
    used_indices.update(matched_indices)
    matched = [volumes[idx] for idx in matched_indices]
    sizes = [vol.size_bytes for vol in matched if vol.size_bytes is not None]
    storages = sorted({vol.storage for vol in matched if vol.storage})
    resolved_vmid = (
        matched[0].vmid if job.vmid is None and len(matched) == 1 and matched[0].vmid else job.vmid
    )
    resolved_size = (
        job.size_bytes if job.size_bytes is not None else (sum(sizes) if sizes else None)
    )
    resolved_volid = job.volid or (
        matched[0].volid if len(matched) == 1 and matched[0].volid else None
    )
    return job.model_copy(
        update={
            "vmid": resolved_vmid,
            "guest_name": _resolve_guest_name(resolved_vmid, guest_names),
            "storage": job.storage or (", ".join(storages) if storages else None),
            "size_bytes": resolved_size,
            "volid": resolved_volid,
        }
    )


def _enrich_backup_jobs(
    jobs: list[ProxmoxBackupJobItem],
    volumes: list[_BackupVolume],
    guest_names: Mapping[str, str],
) -> list[ProxmoxBackupJobItem]:
    used_indices: set[int] = set()
    enriched: list[ProxmoxBackupJobItem] = []
    for job in jobs:
        if job.vmid is not None and "," not in job.vmid:
            enriched.append(_enrich_single_vm_job(job, volumes, used_indices, guest_names))
        else:
            enriched.append(_enrich_multi_vm_job(job, volumes, used_indices, guest_names))
    return enriched


def _map_backup_job(item: Mapping[str, Any]) -> ProxmoxBackupJobItem:
    endtime = _as_optional_int(item.get("endtime"))
    starttime = _as_int(item.get("starttime"))
    status_str = str(item.get("status") or "")
    is_running = endtime is None and status_str in {"", "running"}
    state: str = "running" if is_running else "stopped"
    normalized_status = status_str or ("running" if state == "running" else "OK")
    raw_vmid = item.get("id") if item.get("id") is not None else item.get("vmid")
    vmid_str = str(raw_vmid).strip() if raw_vmid not in (None, "") else None
    duration = max(0, endtime - starttime) if endtime is not None and starttime > 0 else None
    raw_size = item.get("size_bytes") if item.get("size_bytes") is not None else item.get("size")
    raw_storage = item.get("storage")
    storage = (
        str(raw_storage).strip() if isinstance(raw_storage, str) and raw_storage.strip() else None
    )
    ok = state == "stopped" and normalized_status.upper() == "OK"
    return ProxmoxBackupJobItem(
        upid=str(item.get("upid") or ""),
        vmid=vmid_str or None,
        status=normalized_status,
        state="running" if state == "running" else "stopped",
        starttime=starttime,
        endtime=endtime,
        duration_seconds=duration,
        size_bytes=_as_optional_int(raw_size),
        storage=storage,
        ok=ok,
    )


def _map_backup_jobs(raw_tasks: list[Mapping[str, Any]]) -> list[ProxmoxBackupJobItem]:
    jobs = [_map_backup_job(item) for item in raw_tasks]
    jobs.sort(key=lambda job: job.starttime, reverse=True)
    return jobs


def _find_last_backup_success(jobs: list[ProxmoxBackupJobItem]) -> int | None:
    timestamps = [
        job.endtime if job.endtime is not None and job.endtime > 0 else job.starttime
        for job in jobs
        if job.ok
    ]
    positive = [ts for ts in timestamps if ts > 0]
    return max(positive) if positive else None


async def _fetch_vzdump_tasks(client: ProxmoxClient, node: str) -> list[Mapping[str, Any]]:
    try:
        raw = await client.get_data(
            f"/nodes/{node}/tasks",
            params={"typefilter": "vzdump", "limit": 100},
        )
    except ProxmoxUpstreamError as exc:
        if exc.upstream_status not in {400, 501}:
            raise
        raw = await client.get_data(f"/nodes/{node}/tasks", params={"limit": 100})
    if not isinstance(raw, list):
        return []
    return [
        item
        for item in raw
        if isinstance(item, Mapping) and str(item.get("type") or "") == "vzdump"
    ]


async def _fetch_pool_backup_volumes(
    client: ProxmoxClient,
    node: str,
    storage: str,
) -> list[_BackupVolume]:
    try:
        raw_content = await client.get_data(
            f"/nodes/{node}/storage/{storage}/content",
            params={"content": "backup"},
        )
    except ProxmoxUpstreamError:
        return []
    if not isinstance(raw_content, list):
        return []
    return [_map_backup_volume(storage, item) for item in raw_content if isinstance(item, Mapping)]


async def _fetch_guest_name_map(client: ProxmoxClient, node: str) -> dict[str, str]:
    async def _safe_list(path: str) -> list[Mapping[str, Any]]:
        try:
            raw = await client.get_data(path)
        except ProxmoxUpstreamError:
            return []
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, Mapping)]

    qemu_items, lxc_items = await asyncio.gather(
        _safe_list(f"/nodes/{node}/qemu"),
        _safe_list(f"/nodes/{node}/lxc"),
    )
    names: dict[str, str] = {}
    for item in (*qemu_items, *lxc_items):
        raw_vmid = item.get("vmid")
        raw_name = item.get("name")
        if raw_vmid not in (None, "") and isinstance(raw_name, str) and raw_name.strip():
            names[str(raw_vmid)] = raw_name.strip()
    return names


def _map_disk_item(item: Mapping[str, Any]) -> ProxmoxDiskItem:
    raw_size = item.get("size") if item.get("size") is not None else item.get("size_bytes")
    raw_temp = (
        item.get("temperature")
        if item.get("temperature") is not None
        else item.get("temperature_c")
    )
    raw_type = item.get("type") if item.get("type") is not None else item.get("disk_type")
    health = str(item.get("health") or "UNKNOWN").strip().upper() or "UNKNOWN"
    return ProxmoxDiskItem(
        devpath=str(item.get("devpath") or ""),
        model=str(item.get("model") or ""),
        serial=str(item.get("serial") or ""),
        size_bytes=_as_int(raw_size),
        disk_type=str(raw_type or "unknown"),
        health=health,
        wearout=_as_optional_int(item.get("wearout")),
        temperature_c=_as_optional_int(raw_temp),
        used=str(item.get("used") or ""),
    )


def _map_disks(raw_disks: object) -> list[ProxmoxDiskItem]:
    if not isinstance(raw_disks, list):
        return []
    disks = [_map_disk_item(item) for item in raw_disks if isinstance(item, Mapping)]
    disks.sort(key=lambda disk: disk.devpath)
    return disks


def _valid_temp_c(value: int | None) -> int | None:
    if value is None or value < -20 or value > 150:
        return None
    return value


def _extract_attr_raw_temp(raw_val: object) -> int | None:
    if isinstance(raw_val, int) and not isinstance(raw_val, bool):
        return _valid_temp_c(raw_val)
    if isinstance(raw_val, str):
        match = _TEMP_INT_RE.search(raw_val)
        if match:
            return _valid_temp_c(int(match.group(1)))
    return None


def _extract_temp_from_attributes(attrs: object) -> int | None:
    if not isinstance(attrs, list):
        return None
    for attr in attrs:
        if not isinstance(attr, Mapping):
            continue
        attr_id = _as_optional_int(attr.get("id"))
        attr_name = str(attr.get("name") or "").lower()
        if attr_id not in {194, 190} and "temperature" not in attr_name:
            continue
        temp = _extract_attr_raw_temp(
            attr.get("raw") if attr.get("raw") is not None else attr.get("temperature")
        )
        if temp is not None:
            return temp
    return None


def _extract_smart_temperature(raw: object) -> int | None:
    if not isinstance(raw, Mapping):
        return None
    direct = _valid_temp_c(_as_optional_int(raw.get("temperature")))
    if direct is not None:
        return direct
    from_attrs = _extract_temp_from_attributes(raw.get("attributes"))
    if from_attrs is not None:
        return from_attrs
    text = raw.get("text")
    if not isinstance(text, str) or not text:
        return None
    for pattern in (_SMART_NVME_TEMP_RE, _SMART_SCSI_TEMP_RE, _SMART_ATA_TEMP_RE):
        match = pattern.search(text)
        if match:
            temp = _valid_temp_c(int(match.group(1)))
            if temp is not None:
                return temp
    return None


def _map_zfs_pool(item: Mapping[str, Any]) -> ProxmoxZfsPoolItem:
    health = str(item.get("health") or "UNKNOWN").strip().upper() or "UNKNOWN"
    raw_size = item.get("size") if item.get("size") is not None else item.get("size_bytes")
    raw_alloc = item.get("alloc") if item.get("alloc") is not None else item.get("alloc_bytes")
    raw_free = item.get("free") if item.get("free") is not None else item.get("free_bytes")
    raw_frag = item.get("frag") if item.get("frag") is not None else item.get("frag_percent")
    return ProxmoxZfsPoolItem(
        name=str(item.get("name") or ""),
        health=health,
        size_bytes=_as_int(raw_size),
        alloc_bytes=_as_int(raw_alloc),
        free_bytes=_as_int(raw_free),
        frag_percent=_as_optional_float(raw_frag),
        degraded=health not in {"ONLINE", "HEALTHY", "OK"},
    )


def _map_zfs_pools(raw_pools: object) -> list[ProxmoxZfsPoolItem]:
    if not isinstance(raw_pools, list):
        return []
    pools = [_map_zfs_pool(item) for item in raw_pools if isinstance(item, Mapping)]
    pools.sort(key=lambda pool: pool.name)
    return pools


def _disk_has_warning(disk: ProxmoxDiskItem) -> bool:
    if disk.health not in {"PASSED", "OK", "UNKNOWN"}:
        return True
    if disk.wearout is not None and disk.wearout <= 35:
        return True
    return disk.temperature_c is not None and disk.temperature_c >= 65


async def _fetch_zfs_pools(client: ProxmoxClient, node: str) -> list[ProxmoxZfsPoolItem]:
    try:
        raw_pools = await client.get_data(f"/nodes/{node}/disks/zfs")
    except ProxmoxUpstreamError as exc:
        if exc.upstream_status in {403, 404, 501}:
            return []
        raise
    return _map_zfs_pools(raw_pools)


async def _enrich_disk_smart_temps(
    client: ProxmoxClient,
    node: str,
    disks: list[ProxmoxDiskItem],
) -> list[ProxmoxDiskItem]:
    semaphore = asyncio.Semaphore(4)

    async def _enrich_one(disk: ProxmoxDiskItem) -> ProxmoxDiskItem:
        if disk.temperature_c is not None or not disk.devpath:
            return disk
        async with semaphore:
            try:
                raw_smart = await client.get_data(
                    f"/nodes/{node}/disks/smart",
                    params={"disk": disk.devpath},
                )
            except ProxmoxUpstreamError as exc:
                if exc.upstream_status in {400, 403, 404, 500, 501}:
                    return disk
                raise
        temp_c = _extract_smart_temperature(raw_smart)
        if temp_c is None:
            return disk
        return disk.model_copy(update={"temperature_c": temp_c})

    return list(await asyncio.gather(*(_enrich_one(disk) for disk in disks)))


def _extract_qga_result(raw: object) -> list[Mapping[str, Any]]:
    entries: object = raw.get("result") if isinstance(raw, Mapping) else raw
    if not isinstance(entries, list):
        return []
    return [item for item in entries if isinstance(item, Mapping)]


async def _fetch_qga_part(
    client: ProxmoxClient,
    path: str,
) -> tuple[bool, str | None, list[Mapping[str, Any]]]:
    try:
        raw = await client.get_data(path)
    except ProxmoxUpstreamError as exc:
        if exc.upstream_status == 403:
            return False, "permission_denied", []
        if exc.upstream_status in {400, 500, 501}:
            return False, "agent_unavailable", []
        raise
    return True, None, _extract_qga_result(raw)


def _append_normalized_ip(ips: list[str], raw_addr: object) -> None:
    normalized = _normalize_ip_token(raw_addr)
    if normalized and normalized not in ips:
        ips.append(normalized)


def _extract_iface_ips(item: Mapping[str, Any]) -> list[str]:
    ips: list[str] = []
    raw_ips = (
        item.get("ip-addresses")
        if item.get("ip-addresses") is not None
        else item.get("ip_addresses")
    )
    if isinstance(raw_ips, list):
        for entry in raw_ips:
            if isinstance(entry, Mapping):
                _append_normalized_ip(ips, entry.get("ip-address") or entry.get("ip_address"))
            else:
                _append_normalized_ip(ips, entry)
    _append_normalized_ip(ips, item.get("inet"))
    _append_normalized_ip(ips, item.get("inet6"))
    return ips


def _map_agent_interfaces(
    raw_ifaces: list[Mapping[str, Any]],
) -> tuple[list[ProxmoxAgentInterface], list[str]]:
    interfaces: list[ProxmoxAgentInterface] = []
    all_ips: list[str] = []
    for item in raw_ifaces:
        iface_name = str(item.get("name") or "").strip()
        if _is_ignored_interface(iface_name):
            continue
        iface_ips = _extract_iface_ips(item)
        mac = str(
            item.get("hardware-address")
            or item.get("hardware_address")
            or item.get("mac_address")
            or item.get("hwaddr")
            or ""
        )
        interfaces.append(
            ProxmoxAgentInterface(
                name=iface_name,
                mac_address=mac,
                ip_addresses=iface_ips,
            )
        )
        for addr in iface_ips:
            if addr not in all_ips:
                all_ips.append(addr)
    return interfaces, all_ips


def _extract_guest_ips(raw_ifaces: list[Mapping[str, Any]]) -> tuple[list[str], str | None]:
    _, ips = _map_agent_interfaces(raw_ifaces)
    return ips, _pick_primary_ip(ips)


def _map_agent_filesystems(raw_fs: list[Mapping[str, Any]]) -> list[ProxmoxAgentFilesystem]:
    filesystems: list[ProxmoxAgentFilesystem] = []
    for item in raw_fs:
        used = _as_int(
            item.get("used-bytes") if item.get("used-bytes") is not None else item.get("used_bytes")
        )
        total = _as_int(
            item.get("total-bytes")
            if item.get("total-bytes") is not None
            else item.get("total_bytes")
        )
        used_fraction = round(used / total, 4) if total > 0 else 0.0
        filesystems.append(
            ProxmoxAgentFilesystem(
                name=str(item.get("name") or ""),
                mountpoint=str(item.get("mountpoint") or ""),
                fs_type=str(item.get("type") or item.get("fs_type") or ""),
                used_bytes=used,
                total_bytes=total,
                used_fraction=used_fraction,
            )
        )
    return filesystems


def _required_role_for_action(action: ProxmoxActionId) -> RoleName:
    return "admin" if action in _ADMIN_ACTIONS else "operator"


def _validate_action_params(
    *,
    action: ProxmoxActionId,
    kind: GuestKind,
    snapname: str | None,
    description: str | None,
    include_ram: bool,
) -> tuple[str | None, str | None, bool]:
    if action not in _SNAPSHOT_ACTIONS:
        return None, None, False
    safe_snapname = validate_snapname(snapname)
    cleaned_desc = description.strip() if description is not None else ""
    if len(cleaned_desc) > 500:
        raise ProxmoxValidationError("snapshot description exceeds maximum length")
    effective_vmstate = bool(include_ram and kind == "qemu" and action == "create_snapshot")
    return safe_snapname, cleaned_desc or None, effective_vmstate


def _build_action_preview_spec(
    *,
    action: ProxmoxActionId,
    kind: GuestKind,
    vmid: int,
    node: str,
    snapname: str | None,
) -> tuple[RiskLevel, str, list[str]]:
    if action == "stop":
        return (
            RiskLevel.SENSITIVE,
            f"stop {kind} {vmid} on {node}",
            ["Hard power-off (stop) may cause data loss if guest OS has unsaved buffers."],
        )
    if action == "create_snapshot":
        return (
            RiskLevel.REVERSIBLE,
            f"create snapshot '{snapname}' for {kind} {vmid} on {node}",
            [],
        )
    if action == "rollback_snapshot":
        return (
            RiskLevel.SENSITIVE,
            f"rollback {kind} {vmid} on {node} to snapshot '{snapname}'",
            [
                f"Rolling back {kind} {vmid} to snapshot '{snapname}' reverts guest state "
                "and discards changes since that snapshot."
            ],
        )
    if action == "delete_snapshot":
        return (
            RiskLevel.SENSITIVE,
            f"delete snapshot '{snapname}' from {kind} {vmid} on {node}",
            [f"Deleting snapshot '{snapname}' on {kind} {vmid} permanently removes it."],
        )
    return RiskLevel.REVERSIBLE, f"{action} {kind} {vmid} on {node}", []


async def _dispatch_action_upstream(
    client: ProxmoxClient,
    *,
    node: str,
    kind: GuestKind,
    vmid: int,
    action: str,
    payload: Mapping[str, Any] | None,
) -> Any:
    if action == "create_snapshot":
        assert payload is not None
        form_data: dict[str, Any] = {"snapname": str(payload["snapname"])}
        if payload.get("description"):
            form_data["description"] = str(payload["description"])
        if payload.get("include_ram") and kind == "qemu":
            form_data["vmstate"] = 1
        return await client.post_data(f"/nodes/{node}/{kind}/{vmid}/snapshot", data=form_data)
    if action == "rollback_snapshot":
        assert payload is not None
        snap = str(payload["snapname"])
        return await client.post_data(f"/nodes/{node}/{kind}/{vmid}/snapshot/{snap}/rollback")
    if action == "delete_snapshot":
        assert payload is not None
        snap = str(payload["snapname"])
        return await client.delete_data(f"/nodes/{node}/{kind}/{vmid}/snapshot/{snap}")
    return await client.post_data(f"/nodes/{node}/{kind}/{vmid}/status/{action}")


class ProxmoxService:
    """Core Proxmox VE service owning the HTTP client, health snapshot, and IntentStore."""

    def __init__(
        self,
        plugin: object,
        settings: ProxmoxSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        wall_clock: Callable[[], float] | None = None,
    ) -> None:
        self._plugin = plugin
        self._settings = settings
        self._client: ProxmoxClient | None = (
            ProxmoxClient(settings, transport=transport) if settings.is_configured else None
        )
        self._wall_clock = wall_clock or time.time
        self._intent_store = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, _PendingProxmoxAction] = {}
        self._snapshot = ProxmoxHealthSnapshot(configured=settings.is_configured)
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def settings(self) -> ProxmoxSettings:
        return self._settings

    @property
    def is_configured(self) -> bool:
        return self._client is not None

    @property
    def health_snapshot(self) -> ProxmoxHealthSnapshot:
        return self._snapshot

    @property
    def client(self) -> ProxmoxClient:
        if self._client is None:
            raise ProxmoxNotConfiguredError("Proxmox plugin is not configured")
        return self._client

    def start_polling(self) -> None:
        """Start the background health poller when Proxmox credentials are configured."""

        if not self.is_configured or self._poll_task is not None:
            return
        self._poll_task = asyncio.create_task(self._poll_loop(), name="proxmox-health-poller")

    async def stop(self) -> None:
        """Cancel polling, discard pending intents, and close the HTTP client."""

        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._intent_store.clear()
        self._pending_actions.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def refresh_health(self) -> ProxmoxHealthSnapshot:
        """Poll Proxmox nodes once and update the side-effect-free health snapshot."""

        if self._client is None:
            self._snapshot = ProxmoxHealthSnapshot(configured=False)
            return self._snapshot
        try:
            raw_nodes = await self._client.get_data("/nodes")
            nodes_online = (
                sum(
                    1
                    for item in raw_nodes
                    if isinstance(item, Mapping) and str(item.get("status") or "") == "online"
                )
                if isinstance(raw_nodes, list)
                else 0
            )
            self._snapshot = ProxmoxHealthSnapshot(
                configured=True,
                nodes_online=nodes_online,
                last_poll_ok=True,
            )
        except ProxmoxUpstreamError:
            self._snapshot = ProxmoxHealthSnapshot(
                configured=True,
                nodes_online=self._snapshot.nodes_online,
                last_poll_ok=False,
            )
        return self._snapshot

    async def _poll_loop(self) -> None:
        while True:
            await self.refresh_health()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def get_overview(self) -> ProxmoxOverviewResponse:
        """Return cluster nodes and QEMU/LXC counts."""

        if self._client is None:
            return ProxmoxOverviewResponse(
                configured=False,
                read_only=self._settings.read_only,
                console_web_url=self._settings.effective_console_web_url(),
                nodes=[],
                counts=ProxmoxOverviewCounts(
                    vms_running=0,
                    vms_total=0,
                    lxcs_running=0,
                    lxcs_total=0,
                ),
            )

        raw_nodes, raw_resources = await asyncio.gather(
            self._client.get_data("/nodes"),
            self._client.get_data("/cluster/resources", params={"type": "vm"}),
        )
        nodes = await self._build_node_items(raw_nodes)
        counts = self._count_cluster_guests(raw_resources)
        return ProxmoxOverviewResponse(
            configured=True,
            read_only=self._settings.read_only,
            console_web_url=self._settings.effective_console_web_url(),
            nodes=nodes,
            counts=counts,
        )

    async def _build_node_items(self, raw_nodes: object) -> list[ProxmoxNodeItem]:
        if not isinstance(raw_nodes, list):
            return []
        node_dicts = [dict(item) for item in raw_nodes if isinstance(item, Mapping)]
        versions = await asyncio.gather(
            *(self._resolve_node_version(item) for item in node_dicts),
        )
        items: list[ProxmoxNodeItem] = []
        for item, version in zip(node_dicts, versions, strict=True):
            items.append(
                ProxmoxNodeItem(
                    node=str(item.get("node") or ""),
                    status=str(item.get("status") or "unknown"),
                    cpu_ratio=round(_as_float(item.get("cpu")), 6),
                    max_cpu=_as_int(item.get("maxcpu")),
                    mem_used_bytes=_as_int(item.get("mem")),
                    mem_total_bytes=_as_int(item.get("maxmem")),
                    uptime_seconds=_as_int(item.get("uptime")),
                    pve_version=version,
                )
            )
        return sorted(items, key=lambda entry: entry.node)

    async def _resolve_node_version(self, item: Mapping[str, Any]) -> str:
        inline_version = item.get("pveversion")
        if isinstance(inline_version, str) and inline_version.strip():
            return inline_version.strip()
        node_name = str(item.get("node") or "").strip()
        if not node_name or str(item.get("status") or "") != "online" or self._client is None:
            return ""
        try:
            validated = validate_node_name(node_name)
            data = await self._client.get_data(f"/nodes/{validated}/version")
        except (ProxmoxUpstreamError, ProxmoxValidationError):
            return ""
        if isinstance(data, Mapping):
            return str(data.get("version") or "")
        return ""

    @staticmethod
    def _count_cluster_guests(raw_resources: object) -> ProxmoxOverviewCounts:
        if not isinstance(raw_resources, list):
            return ProxmoxOverviewCounts(vms_running=0, vms_total=0, lxcs_running=0, lxcs_total=0)
        vms_running = vms_total = lxcs_running = lxcs_total = 0
        for item in raw_resources:
            if not isinstance(item, Mapping):
                continue
            kind = str(item.get("type") or "")
            running = str(item.get("status") or "").lower() == "running"
            if kind == "qemu":
                vms_total += 1
                vms_running += int(running)
            elif kind == "lxc":
                lxcs_total += 1
                lxcs_running += int(running)
        return ProxmoxOverviewCounts(
            vms_running=vms_running,
            vms_total=vms_total,
            lxcs_running=lxcs_running,
            lxcs_total=lxcs_total,
        )

    async def list_all_guests(self) -> list[ProxmoxClusterGuest]:
        """Return all cluster QEMU and LXC guests with node association."""

        if self._client is None:
            return []
        raw_resources = await self._client.get_data("/cluster/resources", params={"type": "vm"})
        if not isinstance(raw_resources, list):
            return []
        guests: list[ProxmoxClusterGuest] = []
        for item in raw_resources:
            if not isinstance(item, Mapping):
                continue
            raw_kind = str(item.get("type") or "")
            if raw_kind not in {"qemu", "lxc"}:
                continue
            kind: GuestKind = "qemu" if raw_kind == "qemu" else "lxc"
            base = _build_guest_item(item, kind=kind, settings=self._settings)
            guests.append(
                ProxmoxClusterGuest(
                    **base.model_dump(),
                    node=str(item.get("node") or ""),
                )
            )
        return sorted(guests, key=lambda guest: guest.vmid)

    async def _gather_online_node_data(
        self,
        fetcher: Callable[[str], Coroutine[Any, Any, _T]],
    ) -> list[_T]:
        if self._client is None:
            return []
        overview = await self.get_overview()
        online_nodes = [
            item.node for item in overview.nodes if item.node and item.status.lower() == "online"
        ]
        if not online_nodes:
            return []
        results = await asyncio.gather(
            *(fetcher(node) for node in online_nodes),
            return_exceptions=True,
        )
        collected: list[_T] = []
        for item in results:
            if isinstance(item, Exception):
                continue
            if isinstance(item, BaseException):
                raise item
            collected.append(item)
        return collected

    async def list_all_storage(self) -> list[ProxmoxStorageResponse]:
        """Return storage capacity summaries across all online cluster nodes."""

        return await self._gather_online_node_data(self.get_node_storage)

    async def list_all_disks(self) -> list[ProxmoxDisksResponse]:
        """Return disk SMART and ZFS pool health across all online cluster nodes."""

        return await self._gather_online_node_data(self.get_node_disks)

    async def list_all_backups(self, *, stale_hours: int = 48) -> list[ProxmoxBackupsResponse]:
        """Return recent backup summaries across all online cluster nodes."""

        return await self._gather_online_node_data(
            lambda node: self.get_node_backups(node, stale_hours=stale_hours)
        )

    async def _fetch_guest_ips(
        self,
        client: ProxmoxClient,
        node: str,
        guest: ProxmoxGuestItem,
        semaphore: asyncio.Semaphore,
    ) -> ProxmoxGuestItem:
        if guest.status.lower() != "running":
            return guest
        path = (
            f"/nodes/{node}/qemu/{guest.vmid}/agent/network-get-interfaces"
            if guest.kind == "qemu"
            else f"/nodes/{node}/lxc/{guest.vmid}/interfaces"
        )
        async with semaphore:
            try:
                raw = await client.get_data(path)
            except ProxmoxUpstreamError:
                return guest
        raw_ifaces: list[Mapping[str, Any]]
        if guest.kind == "qemu":
            raw_ifaces = _extract_qga_result(raw)
        elif isinstance(raw, list):
            raw_ifaces = [item for item in raw if isinstance(item, Mapping)]
        else:
            raw_ifaces = []
        if not raw_ifaces:
            return guest
        ip_addresses, primary_ip = _extract_guest_ips(raw_ifaces)
        if not ip_addresses:
            return guest
        return guest.model_copy(update={"ip_addresses": ip_addresses, "primary_ip": primary_ip})

    async def get_node_guests(self, node: str) -> ProxmoxGuestsResponse:
        """List QEMU VMs and LXC containers hosted on one node."""

        safe_node = validate_node_name(node)
        client = self.client
        raw_qemu, raw_lxc = await asyncio.gather(
            client.get_data(f"/nodes/{safe_node}/qemu"),
            client.get_data(f"/nodes/{safe_node}/lxc"),
        )
        guests: list[ProxmoxGuestItem] = []
        if isinstance(raw_qemu, list):
            guests.extend(
                _build_guest_item(item, kind="qemu", settings=self._settings)
                for item in raw_qemu
                if isinstance(item, Mapping)
            )
        if isinstance(raw_lxc, list):
            guests.extend(
                _build_guest_item(item, kind="lxc", settings=self._settings)
                for item in raw_lxc
                if isinstance(item, Mapping)
            )
        semaphore = asyncio.Semaphore(4)
        enriched = list(
            await asyncio.gather(
                *(self._fetch_guest_ips(client, safe_node, guest, semaphore) for guest in guests)
            )
        )
        enriched.sort(key=lambda guest: guest.vmid)
        return ProxmoxGuestsResponse(node=safe_node, guests=enriched)

    async def get_node_storage(self, node: str) -> ProxmoxStorageResponse:
        """List storage pools and capacity usage for one node."""

        safe_node = validate_node_name(node)
        raw_storages = await self.client.get_data(f"/nodes/{safe_node}/storage")
        storages: list[ProxmoxStorageItem] = []
        if isinstance(raw_storages, list):
            for item in raw_storages:
                if not isinstance(item, Mapping):
                    continue
                used = _as_int(item.get("used"))
                total = _as_int(item.get("total"))
                avail = _as_int(item.get("avail"))
                used_fraction = round(used / total, 4) if total > 0 else 0.0
                storages.append(
                    ProxmoxStorageItem(
                        storage=str(item.get("storage") or ""),
                        type=str(item.get("type") or "unknown"),
                        active=bool(item.get("active", item.get("enabled", 1))),
                        used_bytes=used,
                        total_bytes=total,
                        avail_bytes=avail,
                        used_fraction=used_fraction,
                        content=_parse_storage_content(item.get("content")),
                    )
                )
        storages.sort(key=lambda item: item.storage)
        return ProxmoxStorageResponse(node=safe_node, storages=storages)

    async def get_node_rrd(self, node: str, timeframe: RrdTimeframe) -> ProxmoxRrdResponse:
        """Fetch node-level RRD telemetry points."""

        safe_node = validate_node_name(node)
        raw_points = await self.client.get_data(
            f"/nodes/{safe_node}/rrddata",
            params={"timeframe": timeframe},
        )
        return ProxmoxRrdResponse(timeframe=timeframe, points=_map_rrd_points(raw_points))

    async def get_guest_rrd(
        self,
        node: str,
        kind: GuestKind,
        vmid: int,
        timeframe: RrdTimeframe,
    ) -> ProxmoxRrdResponse:
        """Fetch guest-level RRD telemetry points."""

        safe_node = validate_node_name(node)
        raw_points = await self.client.get_data(
            f"/nodes/{safe_node}/{kind}/{vmid}/rrddata",
            params={"timeframe": timeframe},
        )
        return ProxmoxRrdResponse(timeframe=timeframe, points=_map_rrd_points(raw_points))

    async def get_guest_snapshots(
        self,
        node: str,
        kind: GuestKind,
        vmid: int,
    ) -> ProxmoxSnapshotsResponse:
        """List snapshots for one QEMU VM or LXC container."""

        safe_node = validate_node_name(node)
        raw_snapshots = await self.client.get_data(f"/nodes/{safe_node}/{kind}/{vmid}/snapshot")
        return ProxmoxSnapshotsResponse(
            node=safe_node,
            kind=kind,
            vmid=vmid,
            snapshots=_map_snapshots(raw_snapshots),
        )

    async def _fetch_node_backup_volumes(self, node: str) -> list[_BackupVolume]:
        try:
            storage_resp = await self.get_node_storage(node)
        except ProxmoxUpstreamError:
            return []
        backup_pools = [
            pool.storage
            for pool in storage_resp.storages
            if pool.active and pool.storage and "backup" in pool.content
        ]
        if not backup_pools:
            return []
        per_pool = await asyncio.gather(
            *(_fetch_pool_backup_volumes(self.client, node, pool) for pool in backup_pools)
        )
        return [vol for pool_vols in per_pool for vol in pool_vols]

    async def get_node_backups(
        self,
        node: str,
        *,
        stale_hours: int = 48,
    ) -> ProxmoxBackupsResponse:
        """Summarize recent vzdump/PBS backup tasks and freshness on one node."""

        safe_node = validate_node_name(node)
        client = self.client
        raw_tasks, volumes, guest_names = await asyncio.gather(
            _fetch_vzdump_tasks(client, safe_node),
            self._fetch_node_backup_volumes(safe_node),
            _fetch_guest_name_map(client, safe_node),
        )
        jobs = _enrich_backup_jobs(_map_backup_jobs(raw_tasks), volumes, guest_names)
        last_success = _find_last_backup_success(jobs)
        age_hours: float | None = None
        if last_success is not None:
            computed_age = round(
                max(0.0, self._wall_clock() - float(last_success)) / 3600.0,
                2,
            )
            age_hours = computed_age
            stale = computed_age > float(stale_hours)
        else:
            stale = True
        failed_recent = sum(1 for job in jobs if job.state == "stopped" and not job.ok)
        return ProxmoxBackupsResponse(
            node=safe_node,
            stale_threshold_hours=stale_hours,
            last_success_timestamp=last_success,
            age_hours=age_hours,
            stale=stale,
            total_recent=len(jobs),
            failed_recent=failed_recent,
            jobs=jobs,
        )

    async def get_node_disks(self, node: str) -> ProxmoxDisksResponse:
        """Fetch physical disk SMART status and ZFS pool health for one node."""

        safe_node = validate_node_name(node)
        client = self.client
        raw_disks, zfs_pools = await asyncio.gather(
            client.get_data(f"/nodes/{safe_node}/disks/list"),
            _fetch_zfs_pools(client, safe_node),
        )
        disks = await _enrich_disk_smart_temps(client, safe_node, _map_disks(raw_disks))
        has_warnings = any(_disk_has_warning(disk) for disk in disks) or any(
            pool.degraded for pool in zfs_pools
        )
        return ProxmoxDisksResponse(
            node=safe_node,
            disks=disks,
            zfs_pools=zfs_pools,
            has_warnings=has_warnings,
        )

    async def get_guest_agent_info(
        self,
        node: str,
        vmid: int,
    ) -> ProxmoxGuestAgentResponse:
        """Fetch QEMU Guest Agent network interfaces and filesystem info gracefully."""

        safe_node = validate_node_name(node)
        client = self.client
        (net_ok, net_reason, raw_ifaces), (fs_ok, fs_reason, raw_fs) = await asyncio.gather(
            _fetch_qga_part(client, f"/nodes/{safe_node}/qemu/{vmid}/agent/network-get-interfaces"),
            _fetch_qga_part(client, f"/nodes/{safe_node}/qemu/{vmid}/agent/get-fsinfo"),
        )
        if not net_ok and not fs_ok:
            reason = (
                "permission_denied"
                if "permission_denied" in (net_reason, fs_reason)
                else "agent_unavailable"
            )
            return ProxmoxGuestAgentResponse(
                node=safe_node,
                vmid=vmid,
                agent_running=False,
                available=False,
                reason=reason,
                ip_addresses=[],
                interfaces=[],
                filesystems=[],
            )
        interfaces, ip_addresses = _map_agent_interfaces(raw_ifaces)
        filesystems = _map_agent_filesystems(raw_fs)
        return ProxmoxGuestAgentResponse(
            node=safe_node,
            vmid=vmid,
            agent_running=True,
            available=True,
            reason=None,
            ip_addresses=ip_addresses,
            interfaces=interfaces,
            filesystems=filesystems,
        )

    async def get_node_tasks(self, node: str, limit: int = 50) -> ProxmoxTasksResponse:
        """Fetch recent Proxmox tasks on one node."""

        safe_node = validate_node_name(node)
        raw_tasks = await self.client.get_data(
            f"/nodes/{safe_node}/tasks",
            params={"limit": limit},
        )
        tasks: list[ProxmoxTaskItem] = []
        if isinstance(raw_tasks, list):
            for item in raw_tasks:
                if not isinstance(item, Mapping):
                    continue
                endtime_raw = item.get("endtime")
                endtime = _as_int(endtime_raw) if endtime_raw is not None else None
                status_str = str(item.get("status") or "")
                is_running = endtime is None and status_str in {"", "running"}
                state: str = "running" if is_running else "stopped"
                raw_vmid = item.get("id") if item.get("id") is not None else item.get("vmid")
                vmid_str = str(raw_vmid) if raw_vmid not in (None, "") else None
                tasks.append(
                    ProxmoxTaskItem(
                        upid=str(item.get("upid") or ""),
                        type=str(item.get("type") or ""),
                        status=status_str or ("running" if state == "running" else "OK"),
                        state="running" if state == "running" else "stopped",
                        user=str(item.get("user") or ""),
                        starttime=_as_int(item.get("starttime")),
                        endtime=endtime,
                        vmid=vmid_str,
                    )
                )
        return ProxmoxTasksResponse(node=safe_node, tasks=tasks)

    async def get_task_log(self, node: str, upid: str) -> ProxmoxTaskLogResponse:
        """Fetch status and log lines for a single Proxmox UPID task."""

        safe_node = validate_node_name(node)
        safe_upid = validate_upid(upid)
        raw_status, raw_lines = await asyncio.gather(
            self.client.get_data(f"/nodes/{safe_node}/tasks/{safe_upid}/status"),
            self.client.get_data(
                f"/nodes/{safe_node}/tasks/{safe_upid}/log",
                params={"limit": 500},
            ),
        )
        status_map = raw_status if isinstance(raw_status, Mapping) else {}
        raw_state = str(status_map.get("status") or "stopped").lower()
        state = "running" if raw_state == "running" else "stopped"
        exitstatus = (
            str(status_map["exitstatus"]) if status_map.get("exitstatus") is not None else None
        )
        return ProxmoxTaskLogResponse(
            upid=safe_upid,
            state=state,
            exitstatus=exitstatus,
            lines=_map_log_lines(raw_lines),
        )

    async def _fetch_syslog_window(
        self,
        node: str,
        *,
        limit: int,
        since: str | None,
    ) -> list[Mapping[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if since is not None:
            params["since"] = since
        envelope = await self.client.get_envelope(f"/nodes/{node}/syslog", params=params)
        raw = envelope.get("data")
        if not isinstance(raw, list) or not raw:
            return []
        total = _as_optional_int(envelope.get("total"))
        if total is not None and total > limit:
            start = max(0, total - limit)
            tail_env = await self.client.get_envelope(
                f"/nodes/{node}/syslog",
                params={**params, "start": start},
            )
            tail_raw = tail_env.get("data")
            if isinstance(tail_raw, list) and tail_raw:
                raw = tail_raw
        return [item for item in raw if isinstance(item, Mapping)]

    async def get_node_syslog(self, node: str, limit: int = 200) -> ProxmoxSyslogResponse:
        """Fetch recent node syslog entries ordered newest-first."""

        safe_node = validate_node_name(node)
        safe_limit = max(1, limit)
        now = self._wall_clock()
        raw_lines: list[Mapping[str, Any]] = []
        for lookback_seconds in (86400, 7 * 86400):
            since_str = datetime.fromtimestamp(
                max(0.0, now - lookback_seconds),
                tz=UTC,
            ).strftime("%Y-%m-%d %H:%M:%S")
            try:
                rows = await self._fetch_syslog_window(
                    safe_node,
                    limit=safe_limit,
                    since=since_str,
                )
            except ProxmoxUpstreamError as exc:
                if exc.upstream_status in {400, 501}:
                    break
                raise
            if rows:
                raw_lines = rows
                break
        if not raw_lines:
            raw_lines = await self._fetch_syslog_window(
                safe_node,
                limit=safe_limit,
                since=None,
            )
        lines = _map_log_lines(raw_lines)
        lines.reverse()
        return ProxmoxSyslogResponse(node=safe_node, lines=lines)

    async def create_lxc_termproxy(self, node: str, vmid: int) -> dict[str, Any]:
        """Request an upstream Proxmox termproxy ticket for an LXC container."""

        safe_node = validate_node_name(node)
        data = await self.client.post_data(f"/nodes/{safe_node}/lxc/{vmid}/termproxy")
        if not isinstance(data, Mapping):
            raise ProxmoxUpstreamError(
                "Proxmox termproxy returned invalid payload",
                status_code=502,
            )
        return dict(data)

    async def preview_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        action: ProxmoxActionId,
        snapname: str | None = None,
        description: str | None = None,
        include_ram: bool = False,
        principal: object | None = None,
    ) -> ProxmoxActionPreviewResponse:
        """Validate RBAC, policy, and fail-closed audit, then issue a single-use intent."""

        if principal is not None:
            enforce_minimum_role(principal, _required_role_for_action(action))
        safe_node = validate_node_name(node)
        safe_snapname, clean_description, effective_vmstate = _validate_action_params(
            action=action,
            kind=kind,
            snapname=snapname,
            description=description,
            include_ram=include_ram,
        )
        target = f"{safe_node}/{kind}/{vmid}"
        if len(target) > 256:
            raise ProxmoxValidationError("audit target exceeds maximum length")
        self._ensure_configured_and_writable()
        recorder = self._require_recorder()
        await self._enforce_vmid_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=action,
            target=target,
            vmid=vmid,
        )

        risk, summary, warnings = _build_action_preview_spec(
            action=action,
            kind=kind,
            vmid=vmid,
            node=safe_node,
            snapname=safe_snapname,
        )
        payload: dict[str, Any] = {
            "node": safe_node,
            "kind": kind,
            "vmid": vmid,
            "action": action,
        }
        if safe_snapname is not None:
            payload["snapname"] = safe_snapname
        if clean_description is not None:
            payload["description"] = clean_description
        if action == "create_snapshot":
            payload["include_ram"] = effective_vmstate
        self._prune_pending_actions()
        intent = self._intent_store.issue(
            actor=actor,
            plugin_id="proxmox",
            action_id=action,
            target=target,
            risk=risk,
            payload=payload,
        )
        self._pending_actions[intent.token] = _PendingProxmoxAction(
            action_id=action,
            payload=payload,
            expires_at=intent.expires_at,
        )
        return ProxmoxActionPreviewResponse(
            token=intent.token,
            action_id=action,
            target=target,
            risk=risk,
            summary=summary,
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        token: str,
        principal: object | None = None,
    ) -> ProxmoxActionExecuteResponse:
        """Consume a single-use intent, re-verify RBAC/allowlist, execute upstream, and audit."""

        pending_peek = self._pending_actions.get(token)
        if principal is not None and pending_peek is not None:
            enforce_minimum_role(principal, _required_role_for_action(pending_peek.action_id))
        safe_node = validate_node_name(node)
        target = f"{safe_node}/{kind}/{vmid}"
        if len(target) > 256:
            raise ProxmoxValidationError("audit target exceeds maximum length")
        self._ensure_configured_and_writable()
        recorder = self._require_recorder()

        pending = self._pending_actions.pop(token, None)
        action_id = pending.action_id if pending is not None else "unknown"
        payload = pending.payload if pending is not None else None
        intent = self._intent_store.consume(
            token,
            actor=actor,
            plugin_id="proxmox",
            action_id=action_id,
            target=target,
            payload=payload,
        )
        await self._enforce_vmid_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=intent.action_id,
            target=target,
            vmid=vmid,
        )

        audit_meta: dict[str, Any] = {"node": safe_node, "kind": kind, "vmid": vmid}
        if payload and "snapname" in payload:
            audit_meta["snapname"] = str(payload["snapname"])

        try:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="proxmox",
                    actor=actor,
                    action=intent.action_id,
                    target=target,
                    risk=intent.risk,
                    outcome="started",
                    reason=f"Starting {intent.action_id} on {target}",
                    metadata=audit_meta,
                )
            )
        except Exception as exc:
            raise ProxmoxAuditUnavailableError("audit_unavailable") from exc

        try:
            raw_upid = await _dispatch_action_upstream(
                self.client,
                node=safe_node,
                kind=kind,
                vmid=vmid,
                action=intent.action_id,
                payload=payload,
            )
        except ProxmoxError as exc:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="proxmox",
                    actor=actor,
                    action=intent.action_id,
                    target=target,
                    risk=intent.risk,
                    outcome="failed",
                    reason=str(exc),
                    metadata=audit_meta,
                )
            )
            raise

        upid = str(raw_upid or "")
        succeeded_meta = {**audit_meta, "upid": upid}
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action=intent.action_id,
                target=target,
                risk=intent.risk,
                outcome="succeeded",
                reason=f"Executed {intent.action_id} on {target}",
                metadata=succeeded_meta,
            )
        )
        details: dict[str, Any] = {"upid": upid}
        if "snapname" in audit_meta:
            details["snapname"] = str(audit_meta["snapname"])
        return ProxmoxActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=intent.action_id,
            target=target,
            status="succeeded",
            message=f"{intent.action_id} initiated on {target}",
            details=details,
        )

    def _ensure_configured_and_writable(self) -> None:
        if not self.is_configured:
            raise ProxmoxNotConfiguredError("Proxmox plugin is not configured")
        if self._settings.read_only:
            raise ProxmoxPolicyError("Proxmox plugin is in read-only mode")

    def _require_recorder(self) -> AuditRecorderProtocol:
        recorder = require_audit_recorder(self._plugin, self._settings.read_only)
        assert recorder is not None
        return recorder

    async def _enforce_vmid_allowlist(
        self,
        *,
        recorder: AuditRecorderProtocol,
        actor: str,
        action_id: str,
        target: str,
        vmid: int,
    ) -> None:
        if vmid in self._settings.allowed_action_vmids:
            return
        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action=action_id,
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=f"VMID {vmid} is not in allowed_action_vmids",
                metadata={"vmid": vmid},
            )
        )
        raise ProxmoxPolicyError(f"VMID {vmid} is not in allowed_action_vmids")

    def _prune_pending_actions(self) -> None:
        expired_tokens = [
            key
            for key, item in self._pending_actions.items()
            if item.expires_at <= self._intent_store._clock()
        ]
        for key in expired_tokens:
            del self._pending_actions[key]


class ProxmoxInventoryCapability:
    """Read-only capability facade exposed as proxmox.inventory."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def get_overview(self) -> ProxmoxOverviewResponse:
        return await self._service.get_overview()

    async def list_all_guests(self) -> list[ProxmoxClusterGuest]:
        return await self._service.list_all_guests()

    async def get_node_guests(self, node: str) -> ProxmoxGuestsResponse:
        return await self._service.get_node_guests(node)

    async def get_node_storage(self, node: str) -> ProxmoxStorageResponse:
        return await self._service.get_node_storage(node)

    async def get_node_disks(self, node: str) -> ProxmoxDisksResponse:
        return await self._service.get_node_disks(node)

    async def get_node_backups(
        self,
        node: str,
        *,
        stale_hours: int = 48,
    ) -> ProxmoxBackupsResponse:
        return await self._service.get_node_backups(node, stale_hours=stale_hours)

    async def list_all_storage(self) -> list[ProxmoxStorageResponse]:
        return await self._service.list_all_storage()

    async def list_all_disks(self) -> list[ProxmoxDisksResponse]:
        return await self._service.list_all_disks()

    async def list_all_backups(self, *, stale_hours: int = 48) -> list[ProxmoxBackupsResponse]:
        return await self._service.list_all_backups(stale_hours=stale_hours)


class ProxmoxTasksCapability:
    """Read-only capability facade exposed as proxmox.tasks."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def get_node_tasks(self, node: str, limit: int = 50) -> ProxmoxTasksResponse:
        return await self._service.get_node_tasks(node, limit=limit)

    async def get_task_log(self, node: str, upid: str) -> ProxmoxTaskLogResponse:
        return await self._service.get_task_log(node, upid)

    async def get_node_syslog(self, node: str, limit: int = 200) -> ProxmoxSyslogResponse:
        return await self._service.get_node_syslog(node, limit=limit)


class ProxmoxActionsCapability:
    """Guarded lifecycle actions capability facade exposed as proxmox.actions."""

    def __init__(self, service: ProxmoxService) -> None:
        self._service = service

    async def preview_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        action: ProxmoxActionId,
        snapname: str | None = None,
        description: str | None = None,
        include_ram: bool = False,
        principal: object | None = None,
    ) -> ProxmoxActionPreviewResponse:
        return await self._service.preview_action(
            actor=actor,
            node=node,
            kind=kind,
            vmid=vmid,
            action=action,
            snapname=snapname,
            description=description,
            include_ram=include_ram,
            principal=principal,
        )

    async def execute_action(
        self,
        *,
        actor: str,
        node: str,
        kind: GuestKind,
        vmid: int,
        token: str,
        principal: object | None = None,
    ) -> ProxmoxActionExecuteResponse:
        return await self._service.execute_action(
            actor=actor,
            node=node,
            kind=kind,
            vmid=vmid,
            token=token,
            principal=principal,
        )
