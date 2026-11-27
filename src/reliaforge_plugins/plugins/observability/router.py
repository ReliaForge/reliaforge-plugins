"""HTTP routes for the observability plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running

from .models import (
    AlertsResponse,
    CreateSilencePreviewRequest,
    LogLabelsResponse,
    LogLabelValuesResponse,
    LogQueryResponse,
    MetricsSummaryResponse,
    ObsActionExecuteRequest,
    ObsActionExecuteResponse,
    ObsActionPreviewResponse,
    ObservabilityStatusResponse,
)
from .service import ObservabilityService, ObservabilityServiceError

if TYPE_CHECKING:
    from .plugin import Plugin

_T = TypeVar("_T")


def _get_service(plugin: Plugin) -> ObservabilityService:
    if plugin.service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin service is unavailable",
        )
    return plugin.service


async def _run_service_call(plugin: Plugin, fn: Callable[[], Awaitable[_T]]) -> _T:
    try:
        return await fn()
    except ObservabilityServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("observability request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def _run_sync_service_call(plugin: Plugin, fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except ObservabilityServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("observability request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def _register_log_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/logs/labels", response_model=LogLabelsResponse)
    async def get_log_labels() -> LogLabelsResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_log_labels)

    @router.get("/logs/label/{name}/values", response_model=LogLabelValuesResponse)
    async def get_log_label_values(name: str) -> LogLabelValuesResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, lambda: service.get_log_label_values(name))

    @router.get("/logs/query", response_model=LogQueryResponse)
    async def query_logs(
        namespace: str | None = None,
        app: str | None = None,
        pod: str | None = None,
        search: str | None = None,
        level: str | None = None,
        time_range: str = Query(default="1h", alias="range"),
        limit: int | None = None,
        direction: Literal["backward", "forward"] = "backward",
    ) -> LogQueryResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.query_logs(
                namespace=namespace,
                app=app,
                pod=pod,
                search=search,
                level=level,
                time_range=time_range,
                limit=limit,
                direction=direction,
            ),
        )


def _register_alert_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/alerts", response_model=AlertsResponse)
    async def get_alerts() -> AlertsResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_alerts)

    @router.post("/silences/preview", response_model=ObsActionPreviewResponse)
    async def preview_create_silence(
        body: CreateSilencePreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionPreviewResponse:
        service = _get_service(plugin)
        return _run_sync_service_call(
            plugin,
            lambda: service.preview_create_silence(
                req=body,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post("/silences/execute", response_model=ObsActionExecuteResponse)
    async def execute_create_silence(
        body: ObsActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionExecuteResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.execute_create_silence(
                token=body.token,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post("/silences/{silence_id}/expire/preview", response_model=ObsActionPreviewResponse)
    async def preview_expire_silence(
        silence_id: str,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionPreviewResponse:
        service = _get_service(plugin)
        return _run_sync_service_call(
            plugin,
            lambda: service.preview_expire_silence(
                silence_id=silence_id,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post("/silences/{silence_id}/expire/execute", response_model=ObsActionExecuteResponse)
    async def execute_expire_silence(
        silence_id: str,
        body: ObsActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionExecuteResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.execute_expire_silence(
                silence_id=silence_id,
                token=body.token,
                actor=principal.identity,
                plugin=plugin,
            ),
        )


def create_router(plugin: Plugin) -> APIRouter:
    """Create the FastAPI router gated by require_running(plugin)."""

    router = APIRouter(
        tags=["observability"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/status", response_model=ObservabilityStatusResponse)
    async def get_status() -> ObservabilityStatusResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_status)

    @router.get("/metrics/summary", response_model=MetricsSummaryResponse)
    async def get_metrics_summary() -> MetricsSummaryResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_metrics_summary)

    _register_log_routes(router, plugin)
    _register_alert_routes(router, plugin)
    return router
