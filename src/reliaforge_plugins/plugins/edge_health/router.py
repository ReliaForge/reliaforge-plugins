"""HTTP routes for the edge_health plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running

from .models import (
    EdgeActionExecuteRequest,
    EdgeActionExecuteResponse,
    EdgeActionPreviewRequest,
    EdgeActionPreviewResponse,
    EdgeHealthSnapshotResponse,
    EdgeHealthSummaryResponse,
)
from .service import EdgeHealthService, EdgeHealthServiceError

if TYPE_CHECKING:
    from .plugin import Plugin

_T = TypeVar("_T")


def _get_service(plugin: Plugin) -> EdgeHealthService:
    if plugin.service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin service is unavailable",
        )
    return plugin.service


async def _handle_async(plugin: Plugin, fn: Callable[[], Awaitable[_T]]) -> _T:
    try:
        return await fn()
    except EdgeHealthServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("edge_health request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def _handle_sync(plugin: Plugin, fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except EdgeHealthServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("edge_health request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def create_router(plugin: Plugin) -> APIRouter:
    """Create the FastAPI router gated by require_running(plugin)."""

    router = APIRouter(
        tags=["edge_health"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/summary", response_model=EdgeHealthSummaryResponse)
    async def get_summary() -> EdgeHealthSummaryResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, service.get_summary)

    @router.get("/snapshot", response_model=EdgeHealthSnapshotResponse)
    async def get_snapshot(
        refresh: Annotated[bool, Query()] = False,
    ) -> EdgeHealthSnapshotResponse:
        service = _get_service(plugin)
        if refresh:
            return await _handle_async(plugin, service.probe_now)
        return await _handle_async(plugin, service.get_snapshot)

    @router.post("/actions/preview", response_model=EdgeActionPreviewResponse)
    async def preview_action(
        body: EdgeActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> EdgeActionPreviewResponse:
        _ = body
        service = _get_service(plugin)
        role = str(getattr(principal, "role", "admin"))
        return _handle_sync(
            plugin,
            lambda: service.preview_probe_now(
                actor=principal.identity,
                role=role,
                plugin=plugin,
            ),
        )

    @router.post("/actions/execute", response_model=EdgeActionExecuteResponse)
    async def execute_action(
        body: EdgeActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> EdgeActionExecuteResponse:
        service = _get_service(plugin)
        role = str(getattr(principal, "role", "admin"))
        return await _handle_async(
            plugin,
            lambda: service.execute_probe_now(
                token=body.token,
                actor=principal.identity,
                role=role,
                plugin=plugin,
            ),
        )

    return router
