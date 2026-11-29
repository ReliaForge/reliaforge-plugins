"""HTTP routes for the storage_backup plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running

from .models import (
    StorageActionExecuteRequest,
    StorageActionExecuteResponse,
    StorageActionPreviewRequest,
    StorageActionPreviewResponse,
    StorageBackupSnapshotResponse,
    StorageBackupSummaryResponse,
)
from .service import StorageBackupService, StorageBackupServiceError

if TYPE_CHECKING:
    from .plugin import Plugin

_T = TypeVar("_T")
_ALLOWED_ACTION_ROLES = frozenset({"operator", "admin"})


def _get_service(plugin: Plugin) -> StorageBackupService:
    if plugin.service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin service is unavailable",
        )
    return plugin.service


def _require_operator_role(principal: ManagementPrincipal) -> None:
    role = getattr(principal, "role", "admin")
    if role not in _ALLOWED_ACTION_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operator or admin role is required",
        )


async def _handle_async(plugin: Plugin, fn: Callable[[], Awaitable[_T]]) -> _T:
    try:
        return await fn()
    except StorageBackupServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("storage_backup request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def create_router(plugin: Plugin) -> APIRouter:
    """Create the FastAPI router gated by require_running(plugin)."""

    router = APIRouter(
        tags=["storage_backup"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/summary", response_model=StorageBackupSummaryResponse)
    async def get_summary() -> StorageBackupSummaryResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, service.get_summary)

    @router.get("/snapshot", response_model=StorageBackupSnapshotResponse)
    async def get_snapshot(refresh: bool = False) -> StorageBackupSnapshotResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, lambda: service.get_snapshot(refresh=refresh))

    @router.post("/actions/preview", response_model=StorageActionPreviewResponse)
    async def preview_action(
        body: StorageActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> StorageActionPreviewResponse:
        _ = body.action
        _require_operator_role(principal)
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.preview_check_now(actor=principal.identity, plugin=plugin),
        )

    @router.post("/actions/execute", response_model=StorageActionExecuteResponse)
    async def execute_action(
        body: StorageActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> StorageActionExecuteResponse:
        _require_operator_role(principal)
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.execute_check_now(
                token=body.token,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    return router
