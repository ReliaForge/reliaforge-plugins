"""HTTP endpoints for the homoshell_theme plugin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends

from reliaforge_plugins._shared.guards import require_running

from .models import ThemeInfoResponse

if TYPE_CHECKING:
    from .plugin import Plugin

THEME_INFO = ThemeInfoResponse(
    plugin_id="homoshell_theme",
    theme_id="homoshell-pc98",
    label="HomoShell PC-98",
    label_zh="HomoShell 复古终端",
    css_class="theme-homoshell-pc98",
)


def create_router(plugin: Plugin) -> APIRouter:
    """Create the lifecycle-gated router for homoshell_theme."""

    router = APIRouter(
        tags=["homoshell_theme"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/info", response_model=ThemeInfoResponse)
    async def get_theme_info() -> ThemeInfoResponse:
        """Return static theme metadata when the plugin is running."""

        return THEME_INFO

    return router
