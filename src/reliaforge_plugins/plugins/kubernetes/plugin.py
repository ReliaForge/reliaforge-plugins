"""Lifecycle entrypoint for the kubernetes plugin."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import websockets.asyncio.client
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from reliaforge_plugins._shared.sessions import SessionRegistry
from reliaforge_plugins._shared.targets import TargetRegistry, TargetStatus

from .models import KubeTargetsResponse
from .router import create_router
from .service import (
    KubernetesActionsCapability,
    KubernetesInventoryCapability,
    KubernetesLogsCapability,
    KubernetesService,
)
from .settings import KubernetesSettings


def _service_target_status(service: KubernetesService) -> TargetStatus:
    snap = service.health_snapshot
    if not snap.configured:
        return "offline"
    if snap.last_poll_ok is False:
        return "degraded"
    return "healthy"


class Plugin(BasePlugin):
    """Kubernetes cluster plugin using pure async httpx and narrow Pydantic models."""

    settings_class = KubernetesSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._targets: TargetRegistry[KubernetesService] | None = None
        self._service: KubernetesService | None = None
        self._sessions: SessionRegistry | None = None
        self.http_transport: httpx.AsyncBaseTransport | None = None
        self.ws_connect: Callable[..., Any] = websockets.asyncio.client.connect
        self.sse_ping_interval: float = 15.0
        self.sse_disconnect_poll_interval: float = 0.25
        self.exec_idle_check_interval: float = 1.0
        self.router = create_router(self)

    def resolve_service(self, target: str | None = None) -> KubernetesService:
        """Resolve a target cluster service or default service; raises TargetNotFoundError."""

        if self._targets is None:
            raise RuntimeError("kubernetes service is unavailable")
        return self._targets.get(target)

    def require_service(self) -> KubernetesService:
        """Return the default Kubernetes service or raise when stopped."""

        if self._service is None:
            raise RuntimeError("kubernetes service is unavailable")
        return self._service

    def require_sessions(self) -> SessionRegistry:
        """Return the instance-owned WebSocket SessionRegistry."""

        if self._sessions is None:
            raise RuntimeError("kubernetes session registry is unavailable")
        return self._sessions

    def list_targets(self) -> KubeTargetsResponse:
        """Return all configured Kubernetes targets with live health status."""

        if self._targets is None:
            return KubeTargetsResponse(default_target=None, targets=[])
        for target_id, svc in self._targets.items():
            self._targets.set_status(target_id, _service_target_status(svc))
        return KubeTargetsResponse(
            default_target=self._targets.default_id,
            targets=self._targets.list_targets(),
        )

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(KubernetesSettings)
        registry: TargetRegistry[KubernetesService] = TargetRegistry()
        configured_targets = settings.parsed_targets()

        if configured_targets:
            for target_cfg in configured_targets:
                target_settings = settings.for_target(target_cfg)
                svc = KubernetesService(
                    self,
                    target_settings,
                    transport=self.http_transport,
                    target_id=target_cfg.id,
                )
                label = target_cfg.label.strip() or target_cfg.cluster_name.strip() or target_cfg.id
                meta = target_cfg.cluster_name.strip() or target_cfg.context.strip() or None
                registry.register(
                    target_cfg.id,
                    svc,
                    label=label,
                    is_default=target_cfg.is_default,
                    status=_service_target_status(svc),
                    meta=meta,
                )
        else:
            default_svc = KubernetesService(
                self,
                settings,
                transport=self.http_transport,
                target_id="default",
            )
            registry.register(
                "default",
                default_svc,
                label=settings.cluster_name,
                is_default=True,
                status=_service_target_status(default_svc),
            )

        default_service = registry.get()
        self._targets = registry
        self._service = default_service
        self._sessions = SessionRegistry(
            max_sessions=settings.max_exec_sessions,
            idle_timeout_seconds=settings.exec_idle_timeout_seconds,
        )
        self.context.register_service(
            "kubernetes.inventory",
            KubernetesInventoryCapability(default_service),
        )
        self.context.register_service(
            "kubernetes.logs",
            KubernetesLogsCapability(default_service),
        )
        self.context.register_service(
            "kubernetes.actions",
            KubernetesActionsCapability(default_service),
        )

    async def _on_start(self) -> None:
        if self._targets is None:
            raise RuntimeError("kubernetes service is unavailable")
        for _, svc in self._targets.items():
            svc.start_polling()

    async def _on_stop(self) -> None:
        sessions = self._sessions
        targets = self._targets
        self._sessions = None
        self._targets = None
        self._service = None
        if sessions is not None:
            await sessions.close_all(code=1001, reason="Plugin stopping")
        if targets is not None:
            for _, svc in targets.items():
                await svc.stop()

    def _on_health_check(self) -> PluginHealth:
        if self._targets is None or self._service is None:
            return PluginHealth(status=HealthStatus.STOPPED)
        items = self._targets.items()
        if len(items) == 1:
            snap = items[0][1].health_snapshot
            if not snap.configured:
                return PluginHealth(
                    status=HealthStatus.DEGRADED,
                    details={"configured": False},
                )
            status_value = (
                HealthStatus.DEGRADED if snap.last_poll_ok is False else HealthStatus.HEALTHY
            )
            return PluginHealth(
                status=status_value,
                details={
                    "configured": True,
                    "nodes_ready": snap.nodes_ready,
                    "nodes_total": snap.nodes_total,
                    "last_poll_ok": snap.last_poll_ok,
                },
            )

        configured_count = sum(1 for _, svc in items if svc.health_snapshot.configured)
        failing_count = sum(1 for _, svc in items if svc.health_snapshot.last_poll_ok is False)
        nodes_ready = sum(svc.health_snapshot.nodes_ready for _, svc in items)
        nodes_total = sum(svc.health_snapshot.nodes_total for _, svc in items)
        is_degraded = configured_count < len(items) or failing_count > 0
        return PluginHealth(
            status=HealthStatus.DEGRADED if is_degraded else HealthStatus.HEALTHY,
            details={
                "configured": configured_count > 0,
                "targets_total": len(items),
                "targets_configured": configured_count,
                "targets_failing": failing_count,
                "nodes_ready": nodes_ready,
                "nodes_total": nodes_total,
            },
        )
