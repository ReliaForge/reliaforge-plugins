"""Lifecycle orchestration for the observability plugin."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router
from .service import ObservabilityService
from .settings import ObservabilitySettings


class Plugin(BasePlugin):
    """Observability plugin entrypoint."""

    settings_class = ObservabilitySettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: ObservabilityService | None = None
        self.router = create_router(self)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(ObservabilitySettings)
        service = ObservabilityService(settings)
        self.service = service
        self.context.register_service("observability.logs", service)
        self.context.register_service("observability.metrics", service)
        self.context.register_service("observability.alerts", service)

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
