"""HTTP routes for the infra_overview plugin."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, status

from reliaforge_plugins._shared.guards import require_running

from .models import InfraSnapshotResponse
from .service import InfraOverviewService

if TYPE_CHECKING:
    from .plugin import Plugin


def _get_service(plugin: Plugin) -> InfraOverviewService:
    if plugin.service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin service is unavailable",
        )
    return plugin.service


def create_router(plugin: Plugin) -> APIRouter:
    """Create the FastAPI router gated by require_running(plugin)."""

    router = APIRouter(
        tags=["infra_overview"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/snapshot", response_model=InfraSnapshotResponse)
    async def get_snapshot() -> InfraSnapshotResponse:
        service = _get_service(plugin)
        try:
            return await service.get_snapshot()
        except HTTPException:
            raise
        except Exception as exc:
            plugin.logger.error("infra_overview snapshot failed (%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Internal server error",
            ) from exc

    return router
