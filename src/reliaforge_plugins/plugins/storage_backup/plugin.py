"""Lifecycle orchestration for the storage_backup plugin."""

from __future__ import annotations

from reliaforge.plugins.context import ServiceInterfaceError, UndeclaredDependencyError
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router
from .service import (
    ProxmoxBackupsInventoryProtocol,
    ProxmoxDisksInventoryProtocol,
    ProxmoxInventoryProtocol,
    ProxmoxStorageInventoryProtocol,
    StorageBackupService,
)
from .settings import StorageBackupSettings


class Plugin(BasePlugin):
    """Storage & Backup plugin entrypoint."""

    settings_class = StorageBackupSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: StorageBackupService | None = None
        self.router = create_router(self)

    def _resolve_proxmox_inventory(self) -> object | None:
        if self.context is None:
            return None
        for proto in (
            ProxmoxInventoryProtocol,
            ProxmoxStorageInventoryProtocol,
            ProxmoxDisksInventoryProtocol,
            ProxmoxBackupsInventoryProtocol,
        ):
            try:
                provider = self.context.try_get_service("proxmox.inventory", proto)
            except ServiceInterfaceError:
                continue
            except (UndeclaredDependencyError, LookupError, TypeError):
                return None
            if provider is not None:
                return provider
        return None

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(StorageBackupSettings)
        service = StorageBackupService(
            settings,
            proxmox_inventory_getter=self._resolve_proxmox_inventory,
        )
        self.service = service
        self.context.register_service("storage.backup", service)

    async def _on_start(self) -> None:
        if self.service is None:
            raise RuntimeError("plugin service is unavailable")
        await self.service.start()

    async def _on_stop(self) -> None:
        if self.service is not None:
            await self.service.stop()
        self.service = None

    def _on_health_check(self) -> PluginHealth:
        if self.service is None:
            return PluginHealth(status=HealthStatus.DEGRADED, details={"configured": False})
        return self.service.health_snapshot()
