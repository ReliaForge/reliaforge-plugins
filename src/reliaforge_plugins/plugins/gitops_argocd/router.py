"""HTTP routes for the gitops_argocd plugin."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import (
    enforce_minimum_role,
    require_operator,
    require_running,
)

from .models import (
    ArgoActionExecuteRequest,
    ArgoActionExecuteResponse,
    ArgoActionPreviewRequest,
    ArgoActionPreviewResponse,
    ArgoApplicationDetailResponse,
    ArgoApplicationDiffResponse,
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


async def _resolve_operator_principal(
    request: Request,
    operator_principal: Annotated[ManagementPrincipal, Depends(require_operator)],
) -> ManagementPrincipal:
    """Honor FastAPI current_principal overrides while enforcing operator RBAC."""

    override = request.app.dependency_overrides.get(current_principal)
    if override is None:
        return operator_principal
    params = inspect.signature(override).parameters.values()
    has_required_param = any(param.default is inspect.Parameter.empty for param in params)
    resolved = override(request) if has_required_param else override()
    if inspect.isawaitable(resolved):
        resolved = await resolved
    enforce_minimum_role(resolved, "operator")
    return cast("ManagementPrincipal", resolved)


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

    @router.get("/applications/{name}/diff", response_model=ArgoApplicationDiffResponse)
    async def get_application_diff(name: str) -> ArgoApplicationDiffResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, lambda: service.get_application_diff(name))

    @router.post(
        "/applications/{name}/actions/preview",
        response_model=ArgoActionPreviewResponse,
        dependencies=[Depends(require_operator)],
    )
    async def preview_application_action(
        name: str,
        body: ArgoActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(_resolve_operator_principal)],
    ) -> ArgoActionPreviewResponse:
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.preview_action(
                name=name,
                action=body.action,
                actor=principal.identity,
                plugin=plugin,
                revision_id=body.revision_id,
            ),
        )

    @router.post(
        "/applications/{name}/actions/execute",
        response_model=ArgoActionExecuteResponse,
        dependencies=[Depends(require_operator)],
    )
    async def execute_application_action(
        name: str,
        body: ArgoActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(_resolve_operator_principal)],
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
