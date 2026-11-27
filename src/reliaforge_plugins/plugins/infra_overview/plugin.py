"""Lifecycle orchestration for the infra_overview plugin."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router
from .service import InfraOverviewService
from .settings import InfraOverviewSettings


class Plugin(BasePlugin):
    """Infrastructure overview aggregator plugin entrypoint."""

    settings_class = InfraOverviewSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: InfraOverviewService | None = None
        self.router = create_router(self)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(InfraOverviewSettings)
        service = InfraOverviewService(settings, self.context)
        self.service = service
        self.context.register_service("infra_overview.topology", service)

    async def _on_start(self) -> None:
        if self.service is None:
            raise RuntimeError("plugin service is unavailable")

    async def _on_stop(self) -> None:
        self.service = None

    def _on_health_check(self) -> PluginHealth:
        if self.service is None:
            return PluginHealth(status=HealthStatus.DEGRADED, details={"initialized": False})
        return self.service.health_snapshot()
