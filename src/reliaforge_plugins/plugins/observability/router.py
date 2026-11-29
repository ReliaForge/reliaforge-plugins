"""HTTP routes for the observability plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import (
    enforce_minimum_role,
    require_operator,
    require_running,
)

from .hubble import ServiceFlowMapResponse
from .models import (
    AlertCorrelationResponse,
    AlertsResponse,
    CreateSilencePreviewRequest,
    DiagnosticMetricsResponse,
    DiagnosticQueryId,
    DiagnosticTimeRange,
    LogLabelsResponse,
    LogLabelValuesResponse,
    LogQueryResponse,
    MetricsSummaryResponse,
    ObsActionExecuteRequest,
    ObsActionExecuteResponse,
    ObsActionPreviewResponse,
    ObservabilityStatusResponse,
)
from .prom_explore import (
    PrometheusRulesResponse,
    PromqlExploreMode,
    PromqlExploreRange,
    PromqlExploreResponse,
    ScrapeTargetsResponse,
    TopConsumersResponse,
)
from .service import ObservabilityService, ObservabilityServiceError
from .tempo import (
    TraceDetailResponse,
    TraceSearchResponse,
    TraceServicesResponse,
    TraceStatusFilter,
    TraceTimeRange,
)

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


def _register_metrics_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/metrics/summary", response_model=MetricsSummaryResponse)
    async def get_metrics_summary() -> MetricsSummaryResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_metrics_summary)

    @router.get("/metrics/diagnostics", response_model=DiagnosticMetricsResponse)
    async def get_metrics_diagnostics(
        query: DiagnosticQueryId | None = None,
        time_range: Annotated[DiagnosticTimeRange, Query(alias="range")] = "1h",
    ) -> DiagnosticMetricsResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.get_diagnostic_metrics(query=query, time_range=time_range),
        )

    @router.get("/metrics/top", response_model=TopConsumersResponse)
    async def get_top_consumers(
        limit: int = Query(default=8, ge=1, le=25),
    ) -> TopConsumersResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, lambda: service.get_top_consumers(limit=limit))

    @router.get("/metrics/explore", response_model=PromqlExploreResponse)
    async def explore_promql(
        query: str = "",
        mode: PromqlExploreMode = "range",
        time_range: Annotated[PromqlExploreRange, Query(alias="range")] = "1h",
    ) -> PromqlExploreResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.explore_promql(query=query, mode=mode, time_range=time_range),
        )

    @router.get("/metrics/targets", response_model=ScrapeTargetsResponse)
    async def get_scrape_targets() -> ScrapeTargetsResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_scrape_targets)


def _register_trace_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/traces/services", response_model=TraceServicesResponse)
    async def get_trace_services() -> TraceServicesResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_trace_services)

    @router.get("/traces/search", response_model=TraceSearchResponse)
    async def search_traces(
        service: str | None = None,
        status_filter: Annotated[TraceStatusFilter, Query(alias="status")] = "all",
        min_duration_ms: int | None = Query(default=None, ge=0),
        max_duration_ms: int | None = Query(default=None, ge=0),
        time_range: Annotated[TraceTimeRange, Query(alias="range")] = "1h",
        limit: int = Query(default=20, ge=1, le=100),
    ) -> TraceSearchResponse:
        obs_service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: obs_service.search_traces(
                service=service,
                status_filter=status_filter,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
                time_range=time_range,
                limit=limit,
            ),
        )

    @router.get("/traces/{trace_id}", response_model=TraceDetailResponse)
    async def get_trace_detail(trace_id: str) -> TraceDetailResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, lambda: service.get_trace_detail(trace_id))


def _register_flow_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/flows/map", response_model=ServiceFlowMapResponse)
    async def get_flows_map(
        namespace: str | None = None,
        verdict: Literal["all", "dropped", "anomaly"] = "all",
        limit: int = Query(default=1500, ge=10, le=5000),
        hide_system_noise: bool = True,
    ) -> ServiceFlowMapResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.get_flows_map(
                namespace=namespace,
                verdict=verdict,
                limit=limit,
                hide_system_noise=hide_system_noise,
            ),
        )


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
        start: str | None = None,
        end: str | None = None,
        exclude_noise: bool = False,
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
                start=start,
                end=end,
                exclude_noise=exclude_noise,
                limit=limit,
                direction=direction,
            ),
        )


def _register_alert_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/alerts", response_model=AlertsResponse)
    async def get_alerts() -> AlertsResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_alerts)

    @router.get("/alerts/rules", response_model=PrometheusRulesResponse)
    async def get_prometheus_rules() -> PrometheusRulesResponse:
        service = _get_service(plugin)
        return await _run_service_call(plugin, service.get_prometheus_rules)

    @router.get("/alerts/correlate", response_model=AlertCorrelationResponse)
    async def correlate_alert(
        alertname: str | None = None,
        fingerprint: str | None = None,
        namespace: str | None = None,
        pod: str | None = None,
        node: str | None = None,
        vmid: int | None = None,
        app: str | None = None,
        job_name: str | None = None,
    ) -> AlertCorrelationResponse:
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.correlate_alert(
                alertname=alertname,
                fingerprint=fingerprint,
                namespace=namespace,
                pod=pod,
                node=node,
                vmid=vmid,
                app=app,
                job_name=job_name,
            ),
        )

    @router.post(
        "/silences/preview",
        response_model=ObsActionPreviewResponse,
        dependencies=[Depends(require_operator)],
    )
    async def preview_create_silence(
        body: CreateSilencePreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionPreviewResponse:
        enforce_minimum_role(principal, "operator")
        service = _get_service(plugin)
        return _run_sync_service_call(
            plugin,
            lambda: service.preview_create_silence(
                req=body,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post(
        "/silences/execute",
        response_model=ObsActionExecuteResponse,
        dependencies=[Depends(require_operator)],
    )
    async def execute_create_silence(
        body: ObsActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionExecuteResponse:
        enforce_minimum_role(principal, "operator")
        service = _get_service(plugin)
        return await _run_service_call(
            plugin,
            lambda: service.execute_create_silence(
                token=body.token,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post(
        "/silences/{silence_id}/expire/preview",
        response_model=ObsActionPreviewResponse,
        dependencies=[Depends(require_operator)],
    )
    async def preview_expire_silence(
        silence_id: str,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionPreviewResponse:
        enforce_minimum_role(principal, "operator")
        service = _get_service(plugin)
        return _run_sync_service_call(
            plugin,
            lambda: service.preview_expire_silence(
                silence_id=silence_id,
                actor=principal.identity,
                plugin=plugin,
            ),
        )

    @router.post(
        "/silences/{silence_id}/expire/execute",
        response_model=ObsActionExecuteResponse,
        dependencies=[Depends(require_operator)],
    )
    async def execute_expire_silence(
        silence_id: str,
        body: ObsActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> ObsActionExecuteResponse:
        enforce_minimum_role(principal, "operator")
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

    _register_metrics_routes(router, plugin)
    _register_trace_routes(router, plugin)
    _register_flow_routes(router, plugin)
    _register_log_routes(router, plugin)
    _register_alert_routes(router, plugin)
    return router
