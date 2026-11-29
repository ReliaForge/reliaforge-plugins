"""Lifecycle orchestration for the edge_health plugin."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router
from .service import EdgeHealthService
from .settings import EdgeHealthSettings


class Plugin(BasePlugin):
    """Edge Health plugin entrypoint."""

    settings_class = EdgeHealthSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: EdgeHealthService | None = None
        self.router = create_router(self)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(EdgeHealthSettings)
        service = EdgeHealthService(settings)
        self.service = service
        self.context.register_service("edge.health", service)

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
