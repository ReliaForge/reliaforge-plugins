"""Mountpoint, storage pool, and backup freshness SLA checks."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import httpx

from reliaforge_plugins._shared.http import BoundedClient

from .models import (
    BackupSlaStatus,
    BackupStatus,
    DiskSmartHealth,
    DiskStatus,
    MountpointHealth,
    MountStatus,
    PoolBackend,
    PoolState,
    PoolStatus,
    ScrubStatus,
    StorageAttentionItem,
    StorageBackupSummaryResponse,
    StoragePoolHealth,
)
from .settings import BackupTargetConfig, MountpointConfig, StoragePoolConfig

IsMountFn = Callable[[str], bool]
DiskUsageFn = Callable[[str], tuple[int, int, int]]
PoolInspectorFn = Callable[[StoragePoolConfig], Mapping[str, Any] | None]

_POOL_STATE_MAP: dict[str, PoolState] = {
    "online": "online",
    "degraded": "degraded",
    "faulted": "faulted",
    "offline": "offline",
    "unknown": "unknown",
}
_SCRUB_STATUS_MAP: dict[str, ScrubStatus] = {
    "healthy": "healthy",
    "ok": "healthy",
    "clean": "healthy",
    "completed": "healthy",
    "in_progress": "in_progress",
    "running": "in_progress",
    "scanning": "in_progress",
    "errors": "errors",
    "error": "errors",
    "failed": "errors",
    "unknown": "unknown",
}
_SIDECAR_FILENAMES = (".pool-status.json", "pool-status.json")


def _default_disk_usage(path: str) -> tuple[int, int, int]:
    usage = shutil.disk_usage(path)
    return int(usage.total), int(usage.used), int(usage.free)


def _compute_used_percent(total_bytes: int, used_bytes: int) -> float:
    if total_bytes <= 0:
        return 0.0
    ratio = (used_bytes / total_bytes) * 100.0
    return round(max(0.0, min(100.0, ratio)), 2)


def _parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), tz=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(value.strip()))
        except ValueError:
            return None
    return None


def _resolve_sentinel_path(mount_path: Path, sentinel_file: str) -> Path | None:
    cleaned = sentinel_file.strip()
    if not cleaned:
        return None
    posix_parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    if ".." in posix_parts:
        return None
    mount_root = mount_path.resolve()
    raw_candidate = Path(cleaned)
    candidate = (
        raw_candidate.resolve() if raw_candidate.is_absolute() else (mount_root / cleaned).resolve()
    )
    if candidate == mount_root or not candidate.is_relative_to(mount_root):
        return None
    return candidate


def _check_mount_content(target: Path, cfg: MountpointConfig) -> tuple[bool, bool, str | None]:
    sentinel_ok = True
    sentinel_reason: str | None = None
    if cfg.sentinel_file is not None:
        resolved = _resolve_sentinel_path(target, cfg.sentinel_file)
        if resolved is None:
            sentinel_ok = False
            sentinel_reason = "Sentinel path traverses outside mountpoint"
        else:
            sentinel_ok = resolved.exists()
    with os.scandir(target) as entries:
        non_empty = any(True for _ in entries)
    return sentinel_ok, non_empty, sentinel_reason


def _classify_mount_status(
    cfg: MountpointConfig,
    *,
    sentinel_ok: bool,
    sentinel_reason: str | None,
    non_empty: bool,
    used_percent: float,
) -> tuple[MountStatus, str]:
    if cfg.sentinel_file is not None and not sentinel_ok:
        return "sentinel_missing", sentinel_reason or f"Sentinel file missing: {cfg.sentinel_file}"
    if cfg.require_non_empty and not non_empty:
        return "sentinel_missing", "Mountpoint directory is empty"
    if used_percent >= cfg.critical_percent:
        return "critical", f"Usage {used_percent:.1f}% >= critical {cfg.critical_percent:.1f}%"
    if used_percent >= cfg.warn_percent:
        return "warning", f"Usage {used_percent:.1f}% >= warning {cfg.warn_percent:.1f}%"
    return "healthy", f"Mounted ({used_percent:.1f}% used)"


def check_mountpoint(
    cfg: MountpointConfig,
    *,
    now: datetime | None = None,
    ismount_fn: IsMountFn = os.path.ismount,
    disk_usage_fn: DiskUsageFn = _default_disk_usage,
) -> MountpointHealth:
    """Inspect a mountpoint for silent unmount, sentinel presence, and capacity."""

    checked_at = now or datetime.now(UTC)
    target = Path(cfg.path)
    try:
        if not target.exists() or not target.is_dir():
            return MountpointHealth(
                id=cfg.id,
                name=cfg.name,
                path=cfg.path,
                kind=cfg.kind,
                mounted=False,
                sentinel_ok=False,
                non_empty=False,
                total_bytes=0,
                used_bytes=0,
                free_bytes=0,
                used_percent=0.0,
                status="unmounted",
                detail="Mountpoint directory does not exist",
                checked_at=checked_at,
            )
        mounted = bool(ismount_fn(str(target)))
        if not mounted:
            return MountpointHealth(
                id=cfg.id,
                name=cfg.name,
                path=cfg.path,
                kind=cfg.kind,
                mounted=False,
                sentinel_ok=False,
                non_empty=False,
                total_bytes=0,
                used_bytes=0,
                free_bytes=0,
                used_percent=0.0,
                status="unmounted",
                detail="Directory is not an active mountpoint",
                checked_at=checked_at,
            )
        sentinel_ok, non_empty, sentinel_reason = _check_mount_content(target, cfg)
        total_bytes, used_bytes, free_bytes = disk_usage_fn(str(target))
    except OSError as exc:
        return MountpointHealth(
            id=cfg.id,
            name=cfg.name,
            path=cfg.path,
            kind=cfg.kind,
            mounted=False,
            sentinel_ok=False,
            non_empty=False,
            total_bytes=0,
            used_bytes=0,
            free_bytes=0,
            used_percent=0.0,
            status="error",
            detail=f"Mountpoint check failed ({type(exc).__name__})",
            checked_at=checked_at,
        )

    used_percent = _compute_used_percent(total_bytes, used_bytes)
    status_val, detail = _classify_mount_status(
        cfg,
        sentinel_ok=sentinel_ok,
        sentinel_reason=sentinel_reason,
        non_empty=non_empty,
        used_percent=used_percent,
    )
    return MountpointHealth(
        id=cfg.id,
        name=cfg.name,
        path=cfg.path,
        kind=cfg.kind,
        mounted=True,
        sentinel_ok=sentinel_ok,
        non_empty=non_empty,
        total_bytes=total_bytes,
        used_bytes=used_bytes,
        free_bytes=free_bytes,
        used_percent=used_percent,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def _read_sidecar_json(target: Path) -> dict[str, Any] | None:
    candidates = [target / name for name in _SIDECAR_FILENAMES] if target.is_dir() else []
    candidates.append(Path(f"{target}.status.json"))
    for candidate in candidates:
        if candidate.is_file():
            loaded = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(loaded, Mapping):
                raise ValueError("pool sidecar must decode to a JSON object")
            return dict(loaded)
    return None


def _extract_pool_capacity(
    meta: Mapping[str, Any],
    fallback: tuple[int, int, int],
) -> tuple[int, int, int, float]:
    total = _parse_optional_int(meta.get("total_bytes"))
    used = _parse_optional_int(meta.get("used_bytes"))
    free = _parse_optional_int(meta.get("free_bytes"))
    total_bytes = total if total is not None else fallback[0]
    used_bytes = used if used is not None else fallback[1]
    free_bytes = (
        free
        if free is not None
        else (
            max(total_bytes - used_bytes, 0)
            if total is not None or used is not None
            else fallback[2]
        )
    )
    raw_pct = meta.get("used_percent")
    if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool):
        used_percent = round(max(0.0, min(100.0, float(raw_pct))), 2)
    else:
        used_percent = _compute_used_percent(total_bytes, used_bytes)
    return total_bytes, used_bytes, free_bytes, used_percent


def _classify_pool_status(
    cfg: StoragePoolConfig,
    *,
    state: PoolState,
    scrub_status: ScrubStatus,
    error_count: int,
    used_percent: float,
) -> tuple[PoolStatus, str]:
    reasons: list[str] = []
    if state in {"degraded", "faulted", "offline"}:
        reasons.append(f"state={state}")
    if scrub_status == "errors":
        reasons.append("scrub errors")
    if error_count > 0:
        reasons.append(f"error_count={error_count}")
    if used_percent >= cfg.critical_percent:
        reasons.append(f"usage {used_percent:.1f}% >= {cfg.critical_percent:.1f}%")
    if reasons:
        return "degraded", "; ".join(reasons)
    if used_percent >= cfg.warn_percent:
        return "warning", f"Usage {used_percent:.1f}% >= warning {cfg.warn_percent:.1f}%"
    return "healthy", f"Pool {state} ({used_percent:.1f}% used)"


def _build_pool_from_meta(
    cfg: StoragePoolConfig,
    meta: Mapping[str, Any],
    *,
    fallback_capacity: tuple[int, int, int],
    default_state: PoolState,
    checked_at: datetime,
) -> StoragePoolHealth:
    raw_state = str(meta.get("state") or default_state).strip().lower()
    state: PoolState = _POOL_STATE_MAP.get(raw_state, "unknown")
    raw_scrub = str(meta.get("scrub_status") or "unknown").strip().lower()
    scrub_status: ScrubStatus = _SCRUB_STATUS_MAP.get(raw_scrub, "unknown")
    last_scrub_at = _parse_timestamp(meta.get("last_scrub_at"))
    error_count = _parse_optional_int(meta.get("error_count")) or 0
    total_bytes, used_bytes, free_bytes, used_percent = _extract_pool_capacity(
        meta,
        fallback_capacity,
    )
    status_val, detail = _classify_pool_status(
        cfg,
        state=state,
        scrub_status=scrub_status,
        error_count=error_count,
        used_percent=used_percent,
    )
    return StoragePoolHealth(
        id=cfg.id,
        name=cfg.name,
        backend=cfg.backend,
        state=state,
        scrub_status=scrub_status,
        last_scrub_at=last_scrub_at,
        error_count=error_count,
        total_bytes=total_bytes,
        used_bytes=used_bytes,
        free_bytes=free_bytes,
        used_percent=used_percent,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def _pool_error(
    cfg: StoragePoolConfig,
    *,
    state: PoolState,
    detail: str,
    checked_at: datetime,
) -> StoragePoolHealth:
    return StoragePoolHealth(
        id=cfg.id,
        name=cfg.name,
        backend=cfg.backend,
        state=state,
        scrub_status="unknown",
        last_scrub_at=None,
        error_count=0,
        total_bytes=0,
        used_bytes=0,
        free_bytes=0,
        used_percent=0.0,
        status="error",
        detail=detail,
        checked_at=checked_at,
    )


def check_local_pool(
    cfg: StoragePoolConfig,
    *,
    now: datetime | None = None,
    disk_usage_fn: DiskUsageFn = _default_disk_usage,
    pool_inspector: PoolInspectorFn | None = None,
) -> StoragePoolHealth:
    """Inspect a local or path-backed storage pool."""

    checked_at = now or datetime.now(UTC)
    assert cfg.path is not None
    target = Path(cfg.path)
    if not target.exists():
        return _pool_error(
            cfg,
            state="offline",
            detail="Pool path does not exist",
            checked_at=checked_at,
        )
    try:
        capacity = disk_usage_fn(str(target))
        inspected = pool_inspector(cfg) if pool_inspector is not None else None
        meta = dict(inspected) if inspected is not None else (_read_sidecar_json(target) or {})
    except (OSError, ValueError) as exc:
        return _pool_error(
            cfg,
            state="unknown",
            detail=f"Pool inspection failed ({type(exc).__name__})",
            checked_at=checked_at,
        )
    return _build_pool_from_meta(
        cfg,
        meta,
        fallback_capacity=capacity,
        default_state="online",
        checked_at=checked_at,
    )


def _request_target_for_url(url: str) -> str:
    parsed = urlsplit(url)
    path = parsed.path or "/"
    return f"{path}?{parsed.query}" if parsed.query else path


async def _fetch_json_object(client: BoundedClient, url: str) -> dict[str, Any]:
    response = await client.get(_request_target_for_url(url))
    if not (200 <= response.status_code < 300):
        raise ValueError(f"HTTP {response.status_code}")
    payload = response.json()
    if not isinstance(payload, Mapping):
        raise ValueError("JSON object expected")
    return dict(payload)


async def check_http_pool(
    cfg: StoragePoolConfig,
    *,
    client: BoundedClient,
    now: datetime | None = None,
) -> StoragePoolHealth:
    """Inspect an HTTP-backed storage pool status endpoint."""

    checked_at = now or datetime.now(UTC)
    assert cfg.status_url is not None
    try:
        meta = await _fetch_json_object(client, cfg.status_url)
    except (httpx.HTTPError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        return _pool_error(
            cfg,
            state="unknown",
            detail=f"Pool HTTP check failed ({reason})",
            checked_at=checked_at,
        )
    return _build_pool_from_meta(
        cfg,
        meta,
        fallback_capacity=(0, 0, 0),
        default_state="unknown",
        checked_at=checked_at,
    )


def _backup_failure(
    cfg: BackupTargetConfig,
    *,
    status_val: BackupStatus,
    detail: str,
    checked_at: datetime,
    snapshot_id: str = "",
    last_success_at: datetime | None = None,
    age_hours: float | None = None,
    size_bytes: int | None = None,
) -> BackupSlaStatus:
    return BackupSlaStatus(
        id=cfg.id,
        name=cfg.name,
        kind=cfg.kind,
        last_snapshot_id=snapshot_id,
        last_success_at=last_success_at,
        age_hours=age_hours,
        max_age_hours=cfg.max_age_hours,
        size_bytes=size_bytes,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def _evaluate_backup_metrics(
    cfg: BackupTargetConfig,
    *,
    snapshot_id: str,
    last_success_at: datetime | None,
    size_bytes: int | None,
    raw_status: str,
    checked_at: datetime,
) -> BackupSlaStatus:
    age_hours = (
        round(max(0.0, (checked_at - last_success_at).total_seconds() / 3600.0), 2)
        if last_success_at is not None
        else None
    )
    if raw_status in {"failed", "error", "errored"}:
        return _backup_failure(
            cfg,
            status_val="failed",
            detail="Backup reported failed status",
            checked_at=checked_at,
            snapshot_id=snapshot_id,
            last_success_at=last_success_at,
            age_hours=age_hours,
            size_bytes=size_bytes,
        )
    if raw_status in {"missing", "none"} or last_success_at is None or age_hours is None:
        return _backup_failure(
            cfg,
            status_val="missing",
            detail="No successful backup snapshot recorded",
            checked_at=checked_at,
            snapshot_id=snapshot_id,
            last_success_at=last_success_at,
            age_hours=age_hours,
            size_bytes=size_bytes,
        )
    if (size_bytes is None and cfg.min_size_bytes > 0) or (
        size_bytes is not None and size_bytes < cfg.min_size_bytes
    ):
        return _backup_failure(
            cfg,
            status_val="failed",
            detail=f"Backup size {size_bytes or 0} < minimum {cfg.min_size_bytes} bytes",
            checked_at=checked_at,
            snapshot_id=snapshot_id,
            last_success_at=last_success_at,
            age_hours=age_hours,
            size_bytes=size_bytes,
        )
    if age_hours > cfg.max_age_hours:
        return _backup_failure(
            cfg,
            status_val="stale",
            detail=f"Backup age {age_hours:.1f}h exceeds SLA {cfg.max_age_hours:.1f}h",
            checked_at=checked_at,
            snapshot_id=snapshot_id,
            last_success_at=last_success_at,
            age_hours=age_hours,
            size_bytes=size_bytes,
        )
    return BackupSlaStatus(
        id=cfg.id,
        name=cfg.name,
        kind=cfg.kind,
        last_snapshot_id=snapshot_id,
        last_success_at=last_success_at,
        age_hours=age_hours,
        max_age_hours=cfg.max_age_hours,
        size_bytes=size_bytes,
        status="fresh",
        detail=f"Latest backup within SLA ({age_hours:.1f}h <= {cfg.max_age_hours:.1f}h)",
        checked_at=checked_at,
    )


def check_directory_backup(
    cfg: BackupTargetConfig,
    *,
    now: datetime | None = None,
) -> BackupSlaStatus:
    """Scan a backup directory for the newest matching artifact and verify SLA."""

    checked_at = now or datetime.now(UTC)
    assert cfg.path is not None
    base = Path(cfg.path)
    if not base.exists() or not base.is_dir():
        return _backup_failure(
            cfg,
            status_val="missing",
            detail="Backup directory does not exist",
            checked_at=checked_at,
        )
    try:
        matches = [item for item in base.glob(cfg.pattern) if item.is_file()]
        if not matches:
            return _backup_failure(
                cfg,
                status_val="missing",
                detail=f"No backup artifacts matching '{cfg.pattern}'",
                checked_at=checked_at,
            )
        newest_stat = max(
            ((item, item.stat()) for item in matches),
            key=lambda pair: (pair[1].st_mtime_ns, pair[0].name),
        )
    except OSError as exc:
        return _backup_failure(
            cfg,
            status_val="failed",
            detail=f"Backup directory scan failed ({type(exc).__name__})",
            checked_at=checked_at,
        )
    newest_path, stat_result = newest_stat
    return _evaluate_backup_metrics(
        cfg,
        snapshot_id=newest_path.name,
        last_success_at=datetime.fromtimestamp(stat_result.st_mtime, tz=UTC),
        size_bytes=stat_result.st_size,
        raw_status="fresh",
        checked_at=checked_at,
    )


def _evaluate_backup_payload(
    cfg: BackupTargetConfig,
    payload: Mapping[str, Any],
    checked_at: datetime,
) -> BackupSlaStatus:
    snapshot_id = str(payload.get("snapshot_id") or payload.get("last_snapshot_id") or "")
    last_success_at = _parse_timestamp(payload.get("last_success_at"))
    size_bytes = _parse_optional_int(payload.get("size_bytes"))
    raw_status = str(payload.get("status") or "").strip().lower()
    return _evaluate_backup_metrics(
        cfg,
        snapshot_id=snapshot_id,
        last_success_at=last_success_at,
        size_bytes=size_bytes,
        raw_status=raw_status,
        checked_at=checked_at,
    )


def check_manifest_backup(
    cfg: BackupTargetConfig,
    *,
    now: datetime | None = None,
) -> BackupSlaStatus:
    """Read a JSON backup manifest file and verify SLA."""

    checked_at = now or datetime.now(UTC)
    assert cfg.path is not None
    manifest_path = Path(cfg.path)
    if not manifest_path.exists() or not manifest_path.is_file():
        return _backup_failure(
            cfg,
            status_val="missing",
            detail="Backup manifest file not found",
            checked_at=checked_at,
        )
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, Mapping):
            raise ValueError("manifest must decode to a JSON object")
    except (OSError, ValueError) as exc:
        return _backup_failure(
            cfg,
            status_val="failed",
            detail=f"Invalid backup manifest ({type(exc).__name__})",
            checked_at=checked_at,
        )
    return _evaluate_backup_payload(cfg, loaded, checked_at)


async def check_http_backup(
    cfg: BackupTargetConfig,
    *,
    client: BoundedClient,
    now: datetime | None = None,
) -> BackupSlaStatus:
    """Fetch a backup status JSON endpoint via BoundedClient and verify SLA."""

    checked_at = now or datetime.now(UTC)
    assert cfg.url is not None
    try:
        payload = await _fetch_json_object(client, cfg.url)
    except (httpx.HTTPError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        return _backup_failure(
            cfg,
            status_val="failed",
            detail=f"Backup HTTP check failed ({reason})",
            checked_at=checked_at,
        )
    return _evaluate_backup_payload(cfg, payload, checked_at)


def _attr_or_key(entry: Any, key: str, default: Any = None) -> Any:
    if isinstance(entry, Mapping):
        return entry.get(key, default)
    return getattr(entry, key, default)


def _as_non_neg_int(value: object, default: int = 0) -> int:
    parsed = _parse_optional_int(value)
    return parsed if parsed is not None else default


def _classify_proxmox_disk(
    health_raw: str,
    wearout: int | None,
    temperature_c: int | None,
) -> tuple[DiskStatus, str]:
    if health_raw not in {"PASSED", "OK", "HEALTHY", "UNKNOWN"}:
        return "danger", f"SMART {health_raw}"
    if wearout is not None and wearout <= 15:
        return "danger", f"Wearout critical: {wearout}% remaining"
    if temperature_c is not None and temperature_c >= 75:
        return "danger", f"Temperature critical: {temperature_c}°C"
    if wearout is not None and wearout <= 35:
        return "warning", f"Wearout warning: {wearout}% remaining"
    if temperature_c is not None and temperature_c >= 65:
        return "warning", f"Temperature warning: {temperature_c}°C"
    return "healthy", f"SMART {health_raw}"


def _build_pve_disk(node: str, disk: Any) -> DiskSmartHealth | None:
    devpath = str(_attr_or_key(disk, "devpath", "") or "").strip()
    if not devpath:
        return None
    health_raw = str(_attr_or_key(disk, "health", "UNKNOWN") or "UNKNOWN").strip().upper()
    health_norm = health_raw or "UNKNOWN"
    wearout = _parse_optional_int(_attr_or_key(disk, "wearout"))
    temperature_c = _parse_optional_int(_attr_or_key(disk, "temperature_c"))
    status_val, detail = _classify_proxmox_disk(health_norm, wearout, temperature_c)
    return DiskSmartHealth(
        id=f"pve-disk:{node}:{devpath}",
        node=node,
        devpath=devpath,
        model=str(_attr_or_key(disk, "model", "") or "").strip(),
        disk_type=str(_attr_or_key(disk, "disk_type", "unknown") or "unknown").strip(),
        size_bytes=_as_non_neg_int(_attr_or_key(disk, "size_bytes")),
        health=health_norm,
        wearout=wearout,
        temperature_c=temperature_c,
        used=str(_attr_or_key(disk, "used", "") or "").strip(),
        status=status_val,
        detail=detail,
    )


def map_proxmox_disks(
    node_entries: Sequence[Any],
) -> tuple[list[DiskSmartHealth], dict[tuple[str, str], Any]]:
    """Map Proxmox list_all_disks() entries into DiskSmartHealth and ZFS pool lookup."""

    disks: list[DiskSmartHealth] = []
    zfs_by_key: dict[tuple[str, str], Any] = {}
    for entry in node_entries:
        node = str(_attr_or_key(entry, "node", "") or "").strip()
        if not node:
            continue
        for raw_disk in _attr_or_key(entry, "disks", ()) or ():
            mapped = _build_pve_disk(node, raw_disk)
            if mapped is not None:
                disks.append(mapped)
        for zpool in _attr_or_key(entry, "zfs_pools", ()) or ():
            zname = str(_attr_or_key(zpool, "name", "") or "").strip()
            if zname:
                zfs_by_key[(node, zname)] = zpool
    disks.sort(key=lambda item: (item.node, item.devpath))
    return disks, zfs_by_key


def _classify_pve_pool(
    *,
    ptype: str,
    active: bool,
    used_percent: float,
    zfs_health: str | None = None,
    zfs_degraded: bool = False,
) -> tuple[PoolState, PoolStatus, str]:
    if not active:
        return "offline", "degraded", f"PVE {ptype} inactive"
    if zfs_degraded:
        health_label = zfs_health or "DEGRADED"
        state = _POOL_STATE_MAP.get(health_label.lower(), "degraded")
        return state, "degraded", f"PVE {ptype} ({health_label}, {used_percent:.1f}% used)"
    if used_percent >= 92.0:
        return "online", "degraded", f"PVE {ptype} usage {used_percent:.1f}% >= 92.0%"
    if used_percent >= 80.0:
        return "online", "warning", f"PVE {ptype} usage {used_percent:.1f}% >= 80.0%"
    return "online", "healthy", f"PVE {ptype} active ({used_percent:.1f}% used)"


def _build_pve_storage_pool(
    node: str,
    st: Any,
    matched_zfs: Any,
    *,
    checked_at: datetime,
) -> StoragePoolHealth | None:
    storage_name = str(_attr_or_key(st, "storage", "") or "").strip()
    if not storage_name:
        return None
    ptype = str(_attr_or_key(st, "type", "unknown") or "unknown").strip().lower() or "storage"
    backend: PoolBackend = "zfs" if (ptype == "zfspool" or matched_zfs is not None) else "proxmox"
    active = bool(_attr_or_key(st, "active", True))
    total_bytes = _as_non_neg_int(_attr_or_key(st, "total_bytes"))
    used_bytes = _as_non_neg_int(_attr_or_key(st, "used_bytes"))
    avail_bytes = _as_non_neg_int(_attr_or_key(st, "avail_bytes"))
    used_fraction = _attr_or_key(st, "used_fraction")
    if total_bytes > 0:
        used_percent = _compute_used_percent(total_bytes, used_bytes)
    elif isinstance(used_fraction, (int, float)) and not isinstance(used_fraction, bool):
        used_percent = round(max(0.0, min(100.0, float(used_fraction) * 100.0)), 2)
    else:
        used_percent = 0.0
    zfs_health = (
        str(_attr_or_key(matched_zfs, "health", "") or "").strip().upper()
        if matched_zfs is not None
        else None
    )
    zfs_degraded = bool(_attr_or_key(matched_zfs, "degraded", False)) or (
        bool(zfs_health) and zfs_health not in {"ONLINE", "HEALTHY", "OK"}
    )
    state, status_val, detail = _classify_pve_pool(
        ptype=ptype,
        active=active,
        used_percent=used_percent,
        zfs_health=zfs_health,
        zfs_degraded=zfs_degraded,
    )
    return StoragePoolHealth(
        id=f"pve:{node}:{storage_name}",
        name=f"{node} / {storage_name}",
        backend=backend,
        source="proxmox",
        node=node,
        state=state,
        scrub_status="healthy" if backend == "zfs" and not zfs_degraded else "unknown",
        last_scrub_at=None,
        error_count=0,
        total_bytes=total_bytes,
        used_bytes=used_bytes,
        free_bytes=avail_bytes if avail_bytes > 0 else max(total_bytes - used_bytes, 0),
        used_percent=used_percent,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def _build_pve_zfs_pool(
    node: str,
    zpool: Any,
    *,
    checked_at: datetime,
) -> StoragePoolHealth | None:
    zname = str(_attr_or_key(zpool, "name", "") or "").strip()
    if not zname:
        return None
    health_raw = str(_attr_or_key(zpool, "health", "UNKNOWN") or "UNKNOWN").strip().upper()
    total_bytes = _as_non_neg_int(_attr_or_key(zpool, "size_bytes"))
    alloc_bytes = _as_non_neg_int(_attr_or_key(zpool, "alloc_bytes"))
    free_bytes = _as_non_neg_int(_attr_or_key(zpool, "free_bytes"))
    used_percent = _compute_used_percent(total_bytes, alloc_bytes)
    degraded = bool(_attr_or_key(zpool, "degraded", False)) or health_raw not in {
        "ONLINE",
        "HEALTHY",
        "OK",
    }
    state = _POOL_STATE_MAP.get(health_raw.lower(), "unknown")
    if degraded:
        status_val: PoolStatus = "degraded"
        detail = f"ZFS {health_raw} ({used_percent:.1f}% used)"
    elif used_percent >= 92.0:
        status_val = "degraded"
        detail = f"PVE zfspool usage {used_percent:.1f}% >= 92.0%"
    elif used_percent >= 80.0:
        status_val = "warning"
        detail = f"PVE zfspool usage {used_percent:.1f}% >= 80.0%"
    else:
        status_val = "healthy"
        detail = f"ZFS {state} ({used_percent:.1f}% used)"
    return StoragePoolHealth(
        id=f"pve:{node}:{zname}",
        name=f"{node} / {zname}",
        backend="zfs",
        source="proxmox",
        node=node,
        state=state,
        scrub_status="errors" if degraded else "healthy",
        last_scrub_at=None,
        error_count=0,
        total_bytes=total_bytes,
        used_bytes=alloc_bytes,
        free_bytes=free_bytes,
        used_percent=used_percent,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def map_proxmox_pools(
    node_entries: Sequence[Any],
    zfs_by_key: Mapping[tuple[str, str], Any],
    *,
    checked_at: datetime,
) -> list[StoragePoolHealth]:
    """Map Proxmox storage pools and standalone ZFS pools into StoragePoolHealth."""

    remaining_zfs = dict(zfs_by_key)
    pools: list[StoragePoolHealth] = []
    for entry in node_entries:
        node = str(_attr_or_key(entry, "node", "") or "").strip()
        if not node:
            continue
        for st in _attr_or_key(entry, "storages", ()) or ():
            sname = str(_attr_or_key(st, "storage", "") or "").strip()
            matched_zfs = remaining_zfs.pop((node, sname), None)
            mapped = _build_pve_storage_pool(node, st, matched_zfs, checked_at=checked_at)
            if mapped is not None:
                pools.append(mapped)
    for (node, _), zpool in remaining_zfs.items():
        mapped_zfs = _build_pve_zfs_pool(node, zpool, checked_at=checked_at)
        if mapped_zfs is not None:
            pools.append(mapped_zfs)
    pools.sort(key=lambda item: (item.node or "", item.name))
    return pools


def _format_pve_snapshot_id(latest_ok: Any) -> str:
    if latest_ok is None:
        return ""
    vmid = str(_attr_or_key(latest_ok, "vmid", "") or "").strip()
    guest_name = str(_attr_or_key(latest_ok, "guest_name", "") or "").strip()
    storage = str(_attr_or_key(latest_ok, "storage", "") or "").strip()
    upid = str(_attr_or_key(latest_ok, "upid", "") or "").strip()
    if guest_name and vmid:
        return f"{guest_name} (#{vmid})"
    if vmid:
        return f"VM {vmid}"
    if storage:
        return f"vzdump ({storage})"
    return upid[:24] if upid else "vzdump"


def _format_pve_latest_guest(latest_ok: Any) -> str | None:
    if latest_ok is None:
        return None
    vmid = str(_attr_or_key(latest_ok, "vmid", "") or "").strip()
    guest_name = str(_attr_or_key(latest_ok, "guest_name", "") or "").strip()
    if guest_name and vmid:
        return f"{guest_name} ({vmid})"
    if guest_name:
        return guest_name
    if vmid:
        return f"VM {vmid}"
    return None


def _build_pve_backup_sla(entry: Any, *, checked_at: datetime) -> BackupSlaStatus | None:
    node = str(_attr_or_key(entry, "node", "") or "").strip()
    if not node:
        return None
    raw_threshold = _attr_or_key(entry, "stale_threshold_hours", 48)
    max_age_hours = (
        float(raw_threshold)
        if isinstance(raw_threshold, (int, float))
        and not isinstance(raw_threshold, bool)
        and raw_threshold > 0
        else 48.0
    )
    last_ts = _parse_optional_int(_attr_or_key(entry, "last_success_timestamp"))
    last_success_at = (
        datetime.fromtimestamp(float(last_ts), tz=UTC)
        if last_ts is not None and last_ts > 0
        else None
    )
    raw_age = _attr_or_key(entry, "age_hours")
    if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool):
        age_hours: float | None = round(max(0.0, float(raw_age)), 2)
    elif last_success_at is not None:
        age_hours = round(max(0.0, (checked_at - last_success_at).total_seconds() / 3600.0), 2)
    else:
        age_hours = None

    stale = bool(_attr_or_key(entry, "stale", True))
    total_recent = _as_non_neg_int(_attr_or_key(entry, "total_recent"))
    failed_recent = _as_non_neg_int(_attr_or_key(entry, "failed_recent"))
    jobs = list(_attr_or_key(entry, "jobs", ()) or ())
    ok_jobs = [job for job in jobs if bool(_attr_or_key(job, "ok", False))]
    latest_ok = max(
        ok_jobs,
        key=lambda j: (
            _as_non_neg_int(_attr_or_key(j, "endtime"))
            or _as_non_neg_int(_attr_or_key(j, "starttime"))
        ),
        default=None,
    )
    size_bytes = (
        _parse_optional_int(_attr_or_key(latest_ok, "size_bytes"))
        if latest_ok is not None
        else None
    )
    if failed_recent > 0 and last_ts is None:
        status_val: BackupStatus = "failed"
    elif stale:
        status_val = "stale"
    else:
        status_val = "fresh"

    if total_recent == 0:
        detail = "No recent vzdump jobs recorded"
    else:
        detail = f"{total_recent} recent jobs, {failed_recent} failed"
        latest_guest = _format_pve_latest_guest(latest_ok)
        if latest_guest is not None:
            detail = f"{detail} · latest: {latest_guest}"

    return BackupSlaStatus(
        id=f"pve-backup:{node}",
        name=f"Proxmox {node} (vzdump)",
        kind="proxmox_vzdump",
        source="proxmox",
        node=node,
        last_snapshot_id=_format_pve_snapshot_id(latest_ok),
        last_success_at=last_success_at,
        age_hours=age_hours,
        max_age_hours=max_age_hours,
        size_bytes=size_bytes,
        status=status_val,
        detail=detail,
        checked_at=checked_at,
    )


def map_proxmox_backups(
    node_entries: Sequence[Any],
    *,
    checked_at: datetime,
) -> list[BackupSlaStatus]:
    """Map Proxmox list_all_backups() entries into BackupSlaStatus items."""

    backups = [
        mapped
        for entry in node_entries
        if (mapped := _build_pve_backup_sla(entry, checked_at=checked_at)) is not None
    ]
    backups.sort(key=lambda item: item.node or item.name)
    return backups


def _mount_issue(mount: MountpointHealth) -> StorageAttentionItem | None:
    if mount.status == "healthy":
        return None
    return StorageAttentionItem(
        id=f"mount:{mount.id}",
        kind="mount",
        target=mount.name,
        severity="warning" if mount.status == "warning" else "danger",
        detail=mount.detail,
    )


def _pool_issue(pool: StoragePoolHealth) -> StorageAttentionItem | None:
    if pool.status == "healthy":
        return None
    return StorageAttentionItem(
        id=f"pool:{pool.id}",
        kind="pool",
        target=pool.name,
        severity="warning" if pool.status == "warning" else "danger",
        detail=pool.detail,
    )


def _disk_issue(disk: DiskSmartHealth) -> StorageAttentionItem | None:
    if disk.status == "healthy":
        return None
    target_name = disk.model.strip() or disk.devpath
    return StorageAttentionItem(
        id=f"disk:{disk.id}",
        kind="pool",
        target=f"{disk.node} / {target_name}",
        severity="danger" if disk.status == "danger" else "warning",
        detail=f"{disk.devpath}: {disk.detail}",
    )


def _backup_issue(backup: BackupSlaStatus) -> StorageAttentionItem | None:
    if backup.status == "fresh":
        return None
    is_mild_stale = (
        backup.status == "stale"
        and backup.age_hours is not None
        and backup.age_hours <= 2.0 * backup.max_age_hours
    )
    return StorageAttentionItem(
        id=f"backup:{backup.id}",
        kind="backup",
        target=backup.name,
        severity="warning" if is_mild_stale else "danger",
        detail=backup.detail,
    )


def build_summary(
    *,
    configured: bool,
    mounts: list[MountpointHealth],
    pools: list[StoragePoolHealth],
    backups: list[BackupSlaStatus],
    disks: Sequence[DiskSmartHealth] = (),
) -> StorageBackupSummaryResponse:
    """Aggregate mountpoint, pool, disk SMART, and backup checks into summary + issues."""

    issues = [
        item
        for item in (
            *(_mount_issue(m) for m in mounts),
            *(_pool_issue(p) for p in pools),
            *(_disk_issue(d) for d in disks),
            *(_backup_issue(b) for b in backups),
        )
        if item is not None
    ]
    issues.sort(key=lambda item: 0 if item.severity == "danger" else 1)
    mounts_healthy = sum(1 for m in mounts if m.status == "healthy")
    return StorageBackupSummaryResponse(
        configured=configured,
        mounts_total=len(mounts),
        mounts_healthy=mounts_healthy,
        mounts_unhealthy=len(mounts) - mounts_healthy,
        pools_total=len(pools),
        pools_degraded=sum(1 for p in pools if p.status in {"degraded", "error"}),
        backups_total=len(backups),
        backups_fresh=sum(1 for b in backups if b.status == "fresh"),
        backups_stale=sum(1 for b in backups if b.status == "stale"),
        backups_failed=sum(1 for b in backups if b.status in {"failed", "missing"}),
        issues=issues,
    )
