"""Lifecycle orchestration for the observability plugin."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .hubble import HubbleClientProtocol
from .router import create_router
from .service import ObservabilityService
from .settings import ObservabilitySettings


class Plugin(BasePlugin):
    """Observability plugin entrypoint."""

    settings_class = ObservabilitySettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: ObservabilityService | None = None
        self._custom_hubble_client: HubbleClientProtocol | None = None
        self.router = create_router(self)

    def set_hubble_client(self, client: HubbleClientProtocol | None) -> None:
        """Inject a custom Hubble Relay client (primarily for isolated tests)."""

        self._custom_hubble_client = client
        if self.service is not None:
            self.service.set_clients(hubble_client=client)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(ObservabilitySettings)
        service = ObservabilityService(
            settings,
            context=self.context,
            hubble_client=self._custom_hubble_client,
        )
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
