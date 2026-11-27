"""Lifecycle orchestration for the gitops_argocd plugin."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router
from .service import ArgoCdService
from .settings import GitOpsArgoCdSettings


class Plugin(BasePlugin):
    """GitOps Argo CD plugin entrypoint."""

    settings_class = GitOpsArgoCdSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.service: ArgoCdService | None = None
        self.router = create_router(self)

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(GitOpsArgoCdSettings)
        service = ArgoCdService(settings)
        self.service = service
        self.context.register_service("argocd.applications", service)
        self.context.register_service("argocd.actions", service)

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
