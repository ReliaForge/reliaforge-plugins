"""Zero-side-effect lifecycle entrypoint for homoshell_theme."""

from __future__ import annotations

from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from .router import create_router


class Plugin(BasePlugin):
    """No-op backend plugin hosting the homoshell-pc98 ESM appearance bundle."""

    settings_class = None

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self.router = create_router(self)

    async def _on_initialize(self) -> None:
        return None

    async def _on_start(self) -> None:
        return None

    async def _on_stop(self) -> None:
        return None

    def _on_health_check(self) -> PluginHealth:
        return PluginHealth(
            status=HealthStatus.HEALTHY,
            details={"theme": "homoshell-pc98"},
        )
