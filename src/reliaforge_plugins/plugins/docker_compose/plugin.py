"""Lifecycle orchestration for the docker_compose plugin."""

from __future__ import annotations

import httpx
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from reliaforge_plugins._shared.sessions import SessionRegistry

from .exec_ws import ExecConnector
from .router import create_router
from .service import (
    DockerActionsCapability,
    DockerComposeService,
    DockerInventoryCapability,
    DockerLogsCapability,
)
from .settings import DockerComposeSettings


class Plugin(BasePlugin):
    """Official Docker Compose plugin entrypoint."""

    settings_class = DockerComposeSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: DockerComposeService | None = None
        self._sessions: SessionRegistry | None = None
        self.http_transport: httpx.AsyncBaseTransport | None = None
        self.exec_connector: ExecConnector | None = None
        self.sse_ping_interval: float = 15.0
        self.sse_disconnect_poll_interval: float = 0.25
        self.exec_idle_check_interval: float = 1.0
        self.router = create_router(self)

    def require_service(self) -> DockerComposeService:
        """Return the initialized Docker Compose service or raise when unavailable."""

        if self.service is None:
            raise RuntimeError("docker_compose service is unavailable")
        return self.service

    def require_sessions(self) -> SessionRegistry:
        """Return the instance-owned WebSocket SessionRegistry."""

        if self._sessions is None:
            raise RuntimeError("docker_compose session registry is unavailable")
        return self._sessions

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(DockerComposeSettings)
        service = DockerComposeService(settings, transport=self.http_transport)
        self.service = service
        self._sessions = SessionRegistry(
            max_sessions=settings.max_exec_sessions,
            idle_timeout_seconds=settings.exec_idle_timeout_seconds,
        )
        self.context.register_service("docker.inventory", DockerInventoryCapability(service))
        self.context.register_service("docker.logs", DockerLogsCapability(service))
        self.context.register_service("docker.actions", DockerActionsCapability(service))

    async def _on_start(self) -> None:
        if self.service is None:
            raise RuntimeError("docker_compose service is unavailable")
        await self.service.start()

    async def _on_stop(self) -> None:
        sessions = self._sessions
        service = self.service
        self._sessions = None
        self.service = None
        if sessions is not None:
            await sessions.close_all(code=1001, reason="Plugin stopping")
        if service is not None:
            await service.stop()

    def _on_health_check(self) -> PluginHealth:
        if self.service is None or not self.service.is_configured:
            return PluginHealth(status=HealthStatus.HEALTHY, details={"configured": False})
        return self.service.health_snapshot()
