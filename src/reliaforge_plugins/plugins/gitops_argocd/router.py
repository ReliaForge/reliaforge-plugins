"""HTTP routes for the gitops_argocd plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running

from .models import (
    ArgoActionExecuteRequest,
    ArgoActionExecuteResponse,
    ArgoActionPreviewRequest,
    ArgoActionPreviewResponse,
    ArgoApplicationDetailResponse,
    ArgoApplicationsResponse,
)
from .service import ArgoCdService, ArgoCdServiceError

if TYPE_CHECKING:
    from .plugin import Plugin

_T = TypeVar("_T")


def _get_service(plugin: Plugin) -> ArgoCdService:
    if plugin.service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin service is unavailable",
        )
    return plugin.service


def _handle_sync(plugin: Plugin, fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except ArgoCdServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("argocd request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


async def _handle_async(plugin: Plugin, fn: Callable[[], Awaitable[_T]]) -> _T:
    try:
        return await fn()
    except ArgoCdServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("argocd request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def create_router(plugin: Plugin) -> APIRouter:
    """Create the FastAPI router gated by require_running(plugin)."""

    router = APIRouter(
        tags=["gitops_argocd"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/applications", response_model=ArgoApplicationsResponse)
    async def list_applications() -> ArgoApplicationsResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, service.list_applications)

    @router.get("/applications/{name}", response_model=ArgoApplicationDetailResponse)
    async def get_application(name: str) -> ArgoApplicationDetailResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, lambda: service.get_application(name))

    @router.post(
        "/applications/{name}/actions/preview",
        response_model=ArgoActionPreviewResponse,
    )
    async def preview_application_action(
        name: str,
        body: ArgoActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ArgoActionPreviewResponse:
        service = _get_service(plugin)
        return _handle_sync(
            plugin,
            lambda: service.preview_action(
                name=name,
                action=body.action,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post(
        "/applications/{name}/actions/execute",
        response_model=ArgoActionExecuteResponse,
    )
    async def execute_application_action(
        name: str,
        body: ArgoActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ArgoActionExecuteResponse:
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.execute_action(
                name=name,
                token=body.token,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    return router
