"""Service layer backing storage_backup polling, inspection, and guarded checks."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from fastapi import HTTPException, status
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)

from .checks import (
    DiskUsageFn,
    IsMountFn,
    PoolInspectorFn,
    _default_disk_usage,
    build_summary,
    check_directory_backup,
    check_http_backup,
    check_http_pool,
    check_local_pool,
    check_manifest_backup,
    check_mountpoint,
    map_proxmox_backups,
    map_proxmox_disks,
    map_proxmox_pools,
)
from .models import (
    BackupSlaStatus,
    DiskSmartHealth,
    MountpointHealth,
    StorageActionExecuteResponse,
    StorageActionPreviewResponse,
    StorageBackupSnapshotResponse,
    StorageBackupSummaryResponse,
    StoragePoolHealth,
)
from .settings import BackupTargetConfig, MountpointConfig, StorageBackupSettings, StoragePoolConfig


@runtime_checkable
class ProxmoxStorageInventoryProtocol(Protocol):
    """Caller-owned partial protocol for proxmox.inventory storage listing."""

    async def list_all_storage(self) -> list[Any]: ...


@runtime_checkable
class ProxmoxDisksInventoryProtocol(Protocol):
    """Caller-owned partial protocol for proxmox.inventory disk SMART listing."""

    async def list_all_disks(self) -> list[Any]: ...


@runtime_checkable
class ProxmoxBackupsInventoryProtocol(Protocol):
    """Caller-owned partial protocol for proxmox.inventory vzdump SLA listing."""

    async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]: ...


@runtime_checkable
class ProxmoxInventoryProtocol(Protocol):
    """Caller-owned capability protocol for proxmox.inventory."""

    async def list_all_storage(self) -> list[Any]: ...

    async def list_all_disks(self) -> list[Any]: ...

    async def list_all_backups(self, *, stale_hours: int = 48) -> list[Any]: ...


class StorageBackupServiceError(Exception):
    """Domain error mapped cleanly by the router."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _origin_for_url(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


class StorageBackupService:
    """Service layer managing mountpoint, pool, and backup SLA polling and actions."""

    def __init__(
        self,
        settings: StorageBackupSettings,
        *,
        ismount_fn: IsMountFn = os.path.ismount,
        disk_usage_fn: DiskUsageFn = _default_disk_usage,
        pool_inspector: PoolInspectorFn | None = None,
        proxmox_inventory_getter: Callable[[], object | None] | None = None,
    ) -> None:
        self._settings = settings
        self._mountpoints: tuple[MountpointConfig, ...] = settings.parsed_mountpoints()
        self._pools: tuple[StoragePoolConfig, ...] = settings.parsed_pools()
        self._backups: tuple[BackupTargetConfig, ...] = settings.parsed_backup_targets()
        self._ismount_fn = ismount_fn
        self._disk_usage_fn = disk_usage_fn
        self._pool_inspector = pool_inspector
        self._proxmox_inventory_getter = proxmox_inventory_getter

        self._intents = IntentStore(ttl_seconds=60.0)
        self._clients: dict[str, BoundedClient] = {}
        self._shared_client: BoundedClient | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._check_lock = asyncio.Lock()
        self._snapshot: StorageBackupSnapshotResponse | None = None

    @property
    def is_configured(self) -> bool:
        if self._settings.is_configured:
            return True
        return bool(self._snapshot is not None and self._snapshot.configured)

    def _get_proxmox_inventory(self) -> object | None:
        if self._proxmox_inventory_getter is None:
            return None
        try:
            return self._proxmox_inventory_getter()
        except Exception:
            return None

    def set_client(self, client: BoundedClient) -> None:
        """Set a shared BoundedClient (primarily for deterministic unit tests)."""

        self._shared_client = client

    def _build_client_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._settings.api_token is not None:
            token = self._settings.api_token.get_secret_value().strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _get_or_create_client(self, url: str) -> BoundedClient:
        if self._shared_client is not None:
            return self._shared_client
        origin = _origin_for_url(url)
        existing = self._clients.get(origin)
        if existing is not None:
            return existing
        raw = shared_http.build_async_client(
            origin,
            timeout_seconds=self._settings.query_timeout_seconds,
            verify_tls=self._settings.verify_tls,
            ca_bundle_path=self._settings.ca_bundle_path,
            headers=self._build_client_headers(),
        )
        bounded = BoundedClient(raw, max_concurrency=8)
        self._clients[origin] = bounded
        return bounded

    async def start(self) -> None:
        """Initialize HTTP clients for configured endpoints and start background polling."""

        has_proxmox = self._get_proxmox_inventory() is not None
        if not self._settings.is_configured and not has_proxmox:
            return
        for pool in self._pools:
            if pool.backend == "http" and pool.status_url is not None:
                self._get_or_create_client(pool.status_url)
        for backup in self._backups:
            if backup.kind == "http" and backup.url is not None:
                self._get_or_create_client(backup.url)
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """Stop background polling, clear pending intents, and close HTTP resources."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
        if self._shared_client is not None:
            await self._shared_client.aclose()
            self._shared_client = None

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot with zero paths or URLs."""

        if self._snapshot is not None:
            if not self._snapshot.configured:
                return PluginHealth(
                    status=HealthStatus.DEGRADED,
                    details={"configured": False},
                )
            summary = self._snapshot.summary
            has_danger_disk = any(disk.status == "danger" for disk in self._snapshot.disks)
            degraded = (
                summary.mounts_unhealthy > 0
                or summary.pools_degraded > 0
                or summary.backups_stale > 0
                or summary.backups_failed > 0
                or has_danger_disk
            )
            return PluginHealth(
                status=HealthStatus.DEGRADED if degraded else HealthStatus.HEALTHY,
                details={
                    "configured": True,
                    "mounts_total": summary.mounts_total,
                    "mounts_unhealthy": summary.mounts_unhealthy,
                    "pools_total": summary.pools_total,
                    "pools_degraded": summary.pools_degraded,
                    "disks_total": len(self._snapshot.disks),
                    "backups_total": summary.backups_total,
                    "backups_stale": summary.backups_stale,
                    "backups_failed": summary.backups_failed,
                    "issues": len(summary.issues),
                },
            )
        if not self._settings.is_configured:
            return PluginHealth(
                status=HealthStatus.DEGRADED,
                details={"configured": False},
            )
        return PluginHealth(
            status=HealthStatus.HEALTHY,
            details={
                "configured": True,
                "mounts_total": len(self._mountpoints),
                "pools_total": len(self._pools),
                "backups_total": len(self._backups),
                "issues": 0,
            },
        )

    async def _poll_loop(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.check_all_once()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def _inspect_mount(self, cfg: MountpointConfig, now: datetime) -> MountpointHealth:
        return await asyncio.to_thread(
            check_mountpoint,
            cfg,
            now=now,
            ismount_fn=self._ismount_fn,
            disk_usage_fn=self._disk_usage_fn,
        )

    async def _inspect_pool(self, cfg: StoragePoolConfig, now: datetime) -> StoragePoolHealth:
        if cfg.backend == "http":
            assert cfg.status_url is not None
            return await check_http_pool(
                cfg,
                client=self._get_or_create_client(cfg.status_url),
                now=now,
            )
        return await asyncio.to_thread(
            check_local_pool,
            cfg,
            now=now,
            disk_usage_fn=self._disk_usage_fn,
            pool_inspector=self._pool_inspector,
        )

    async def _inspect_backup(self, cfg: BackupTargetConfig, now: datetime) -> BackupSlaStatus:
        if cfg.kind == "http":
            assert cfg.url is not None
            return await check_http_backup(
                cfg,
                client=self._get_or_create_client(cfg.url),
                now=now,
            )
        if cfg.kind == "manifest":
            return await asyncio.to_thread(check_manifest_backup, cfg, now=now)
        return await asyncio.to_thread(check_directory_backup, cfg, now=now)

    async def _empty_list(self) -> list[Any]:
        return []

    async def _await_proxmox_list(self, call: Callable[[], Awaitable[Any]]) -> list[Any]:
        try:
            async with asyncio.timeout(self._settings.query_timeout_seconds):
                result = await call()
        except Exception:
            return []
        return list(result) if isinstance(result, (list, tuple)) else []

    async def _inspect_proxmox(
        self,
        now: datetime,
    ) -> tuple[list[StoragePoolHealth], list[DiskSmartHealth], list[BackupSlaStatus]]:
        provider = self._get_proxmox_inventory()
        if provider is None:
            return [], [], []
        storage_call = (
            self._await_proxmox_list(provider.list_all_storage)
            if isinstance(provider, ProxmoxStorageInventoryProtocol)
            and callable(provider.list_all_storage)
            else self._empty_list()
        )
        disks_call = (
            self._await_proxmox_list(provider.list_all_disks)
            if isinstance(provider, ProxmoxDisksInventoryProtocol)
            and callable(provider.list_all_disks)
            else self._empty_list()
        )
        backups_call = (
            self._await_proxmox_list(provider.list_all_backups)
            if isinstance(provider, ProxmoxBackupsInventoryProtocol)
            and callable(provider.list_all_backups)
            else self._empty_list()
        )
        raw_storages, raw_disks, raw_backups = await asyncio.gather(
            storage_call,
            disks_call,
            backups_call,
        )
        disks, zfs_by_key = map_proxmox_disks(raw_disks)
        pve_pools = map_proxmox_pools(raw_storages, zfs_by_key, checked_at=now)
        pve_backups = map_proxmox_backups(raw_backups, checked_at=now)
        return pve_pools, disks, pve_backups

    async def check_all_once(self) -> StorageBackupSnapshotResponse:
        """Run all mountpoint, pool, and backup SLA checks and update cached snapshot."""

        async with self._check_lock:
            now = datetime.now(UTC)
            mounts, local_pools, local_backups, proxmox_data = await asyncio.gather(
                asyncio.gather(*(self._inspect_mount(m, now) for m in self._mountpoints)),
                asyncio.gather(*(self._inspect_pool(p, now) for p in self._pools)),
                asyncio.gather(*(self._inspect_backup(b, now) for b in self._backups)),
                self._inspect_proxmox(now),
            )
            pve_pools, pve_disks, pve_backups = proxmox_data
            configured = self._settings.is_configured or bool(pve_pools or pve_disks or pve_backups)
            if not configured:
                empty_summary = build_summary(
                    configured=False,
                    mounts=[],
                    pools=[],
                    backups=[],
                    disks=[],
                )
                snapshot = StorageBackupSnapshotResponse(
                    configured=False,
                    last_checked_at=None,
                    summary=empty_summary,
                    mounts=[],
                    pools=[],
                    backups=[],
                    disks=[],
                )
                self._snapshot = snapshot
                return snapshot

            mount_list = list(mounts)
            pool_list = [*local_pools, *pve_pools]
            backup_list = [*local_backups, *pve_backups]
            summary = build_summary(
                configured=True,
                mounts=mount_list,
                pools=pool_list,
                backups=backup_list,
                disks=pve_disks,
            )
            snapshot = StorageBackupSnapshotResponse(
                configured=True,
                last_checked_at=now,
                summary=summary,
                mounts=mount_list,
                pools=pool_list,
                backups=backup_list,
                disks=pve_disks,
            )
            self._snapshot = snapshot
            return snapshot

    async def get_snapshot(self, *, refresh: bool = False) -> StorageBackupSnapshotResponse:
        """Return latest cached snapshot, running a check when uncached or refresh=True."""

        if (
            refresh
            or self._snapshot is None
            or (not self._snapshot.configured and self._get_proxmox_inventory() is not None)
        ):
            return await self.check_all_once()
        return self._snapshot

    async def get_summary(self) -> StorageBackupSummaryResponse:
        """Capability method matching storage.backup and GET /summary."""

        snapshot = await self.get_snapshot()
        return snapshot.summary

    def _require_audit(self, plugin: object) -> AuditRecorderProtocol:
        recorder = require_audit_recorder(plugin, read_only=False)
        if recorder is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="audit_unavailable",
            )
        return recorder

    async def preview_check_now(
        self,
        *,
        actor: str,
        plugin: object,
    ) -> StorageActionPreviewResponse:
        """Validate audit availability and issue a single-use check_now intent."""

        self._require_audit(plugin)
        intent = self._intents.issue(
            actor=actor,
            plugin_id="storage_backup",
            action_id="check_now",
            target="all",
            risk=RiskLevel.SAFE,
            payload={"action": "check_now"},
        )
        return StorageActionPreviewResponse(
            token=intent.token,
            action_id="check_now",
            target="all",
            risk=RiskLevel.SAFE,
            summary="Run immediate check across all configured mountpoints, pools, and backups",
            warnings=[],
            expires_at=intent.expires_at_utc,
        )

    async def execute_check_now(
        self,
        *,
        token: str,
        actor: str,
        plugin: object,
    ) -> StorageActionExecuteResponse:
        """Consume confirmation intent, run check_all_once(), and record an audit entry."""

        recorder = self._require_audit(plugin)
        try:
            self._intents.consume(
                token,
                actor=actor,
                plugin_id="storage_backup",
                action_id="check_now",
                target="all",
                payload={"action": "check_now"},
            )
        except IntentNotFoundError as exc:
            raise StorageBackupServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise StorageBackupServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise StorageBackupServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        snapshot = await self.check_all_once()
        summary = snapshot.summary
        message = (
            f"Checked {summary.mounts_total} mounts, {summary.pools_total} pools, "
            f"{summary.backups_total} backups ({len(summary.issues)} issues)"
        )
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="storage_backup",
                actor=actor,
                action="storage.check_now",
                target="all",
                risk=RiskLevel.SAFE,
                outcome="succeeded",
                reason=message,
                metadata={
                    "mounts_total": summary.mounts_total,
                    "mounts_unhealthy": summary.mounts_unhealthy,
                    "pools_total": summary.pools_total,
                    "pools_degraded": summary.pools_degraded,
                    "backups_total": summary.backups_total,
                    "backups_stale": summary.backups_stale,
                    "backups_failed": summary.backups_failed,
                    "issues": len(summary.issues),
                },
            )
        )
        return StorageActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id="check_now",
            target="all",
            status="succeeded",
            message=message,
            details={
                "issues": len(summary.issues),
                "mounts_unhealthy": summary.mounts_unhealthy,
                "pools_degraded": summary.pools_degraded,
                "backups_stale": summary.backups_stale,
                "backups_failed": summary.backups_failed,
            },
        )
