"""Lifecycle entrypoint for the kubernetes plugin."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import websockets.asyncio.client
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from reliaforge_plugins._shared.sessions import SessionRegistry

from .router import create_router
from .service import (
    KubernetesActionsCapability,
    KubernetesInventoryCapability,
    KubernetesLogsCapability,
    KubernetesService,
)
from .settings import KubernetesSettings


class Plugin(BasePlugin):
    """Kubernetes cluster plugin using pure async httpx and narrow Pydantic models."""

    settings_class = KubernetesSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._service: KubernetesService | None = None
        self._sessions: SessionRegistry | None = None
        self.http_transport: httpx.AsyncBaseTransport | None = None
        self.ws_connect: Callable[..., Any] = websockets.asyncio.client.connect
        self.sse_ping_interval: float = 15.0
        self.sse_disconnect_poll_interval: float = 0.25
        self.exec_idle_check_interval: float = 1.0
        self.router = create_router(self)

    def require_service(self) -> KubernetesService:
        """Return the initialized Kubernetes service or raise when stopped."""

        if self._service is None:
            raise RuntimeError("kubernetes service is unavailable")
        return self._service

    def require_sessions(self) -> SessionRegistry:
        """Return the instance-owned WebSocket SessionRegistry."""

        if self._sessions is None:
            raise RuntimeError("kubernetes session registry is unavailable")
        return self._sessions

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(KubernetesSettings)
        service = KubernetesService(self, settings, transport=self.http_transport)
        self._service = service
        self._sessions = SessionRegistry(
            max_sessions=settings.max_exec_sessions,
            idle_timeout_seconds=settings.exec_idle_timeout_seconds,
        )
        self.context.register_service(
            "kubernetes.inventory",
            KubernetesInventoryCapability(service),
        )
        self.context.register_service("kubernetes.logs", KubernetesLogsCapability(service))
        self.context.register_service("kubernetes.actions", KubernetesActionsCapability(service))

    async def _on_start(self) -> None:
        if self._service is None:
            raise RuntimeError("kubernetes service is unavailable")
        self._service.start_polling()

    async def _on_stop(self) -> None:
        sessions = self._sessions
        service = self._service
        self._sessions = None
        self._service = None
        if sessions is not None:
            await sessions.close_all(code=1001, reason="Plugin stopping")
        if service is not None:
            await service.stop()

    def _on_health_check(self) -> PluginHealth:
        if self._service is None:
            return PluginHealth(status=HealthStatus.STOPPED)
        snap = self._service.health_snapshot
        if not snap.configured:
            return PluginHealth(
                status=HealthStatus.DEGRADED,
                details={"configured": False},
            )
        status_value = HealthStatus.DEGRADED if snap.last_poll_ok is False else HealthStatus.HEALTHY
        return PluginHealth(
            status=status_value,
            details={
                "configured": True,
                "nodes_ready": snap.nodes_ready,
                "nodes_total": snap.nodes_total,
                "last_poll_ok": snap.last_poll_ok,
            },
        )
