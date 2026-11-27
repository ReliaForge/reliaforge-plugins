"""FastAPI router for Kubernetes inventory, logs SSE, actions, and Pod Exec WS."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import StreamingResponse
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
)
from reliaforge_plugins._shared.sse import sse_response

from .client import (
    KubeAuditUnavailableError,
    KubeNotConfiguredError,
    KubePolicyError,
    KubeUpstreamError,
    KubeValidationError,
)
from .exec_ws import handle_pod_exec
from .models import (
    KubeActionExecuteRequest,
    KubeActionExecuteResponse,
    KubeActionPreviewRequest,
    KubeActionPreviewResponse,
    KubeEventsResponse,
    KubeNamespacesResponse,
    KubeNetworkResponse,
    KubePodLogsResponse,
    KubePodsResponse,
    KubeResourceManifestResponse,
    KubeStorageResponse,
    KubeSummaryResponse,
    KubeWorkloadsResponse,
)
from .service import validate_k8s_segment

if TYPE_CHECKING:
    from .plugin import Plugin

T = TypeVar("T")


def _clean_opt(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


async def _run_service_call(call: Callable[[], Awaitable[T]]) -> T:
    try:
        return await call()
    except KubeNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except KubeAuditUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="audit_unavailable",
        ) from exc
    except KubeValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (KubePolicyError, IntentRejectedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except IntentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (IntentExpiredError, IntentMismatchError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except KubeUpstreamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _register_inventory_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/summary", response_model=KubeSummaryResponse)
    async def get_summary() -> KubeSummaryResponse:
        return await _run_service_call(plugin.require_service().get_summary)

    @router.get("/namespaces", response_model=KubeNamespacesResponse)
    async def list_namespaces() -> KubeNamespacesResponse:
        return await _run_service_call(plugin.require_service().list_namespaces)

    @router.get("/workloads", response_model=KubeWorkloadsResponse)
    async def list_workloads(
        namespace: str | None = None,
        kind: str | None = None,
    ) -> KubeWorkloadsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().list_workloads(
                namespace=_clean_opt(namespace),
                kind=_clean_opt(kind),
            )
        )

    @router.get("/pods", response_model=KubePodsResponse)
    async def list_pods(
        namespace: str | None = None,
        label_selector: str | None = None,
    ) -> KubePodsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().list_pods(
                namespace=_clean_opt(namespace),
                label_selector=_clean_opt(label_selector),
            )
        )

    @router.get("/network", response_model=KubeNetworkResponse)
    async def get_network(namespace: str | None = None) -> KubeNetworkResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_network(namespace=_clean_opt(namespace))
        )

    @router.get("/storage", response_model=KubeStorageResponse)
    async def get_storage(namespace: str | None = None) -> KubeStorageResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_storage(namespace=_clean_opt(namespace))
        )

    @router.get("/events", response_model=KubeEventsResponse)
    async def list_events(
        namespace: str | None = None,
        event_type: Annotated[str | None, Query(alias="type")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> KubeEventsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().list_events(
                namespace=_clean_opt(namespace),
                event_type=_clean_opt(event_type),
                limit=limit,
            )
        )


def _register_manifest_and_log_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get(
        "/resources/{kind}/{namespace}/{name}/manifest",
        response_model=KubeResourceManifestResponse,
    )
    async def get_manifest(
        kind: str,
        namespace: str,
        name: str,
    ) -> KubeResourceManifestResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_resource_manifest(
                kind=kind,
                namespace=namespace,
                name=name,
            )
        )

    @router.get("/pods/{namespace}/{pod}/logs", response_model=KubePodLogsResponse)
    async def get_pod_logs(
        namespace: str,
        pod: str,
        container: str | None = None,
        tail_lines: Annotated[int, Query(ge=1, le=2000)] = 200,
        previous: bool = False,
    ) -> KubePodLogsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_pod_logs(
                namespace=namespace,
                pod=pod,
                container=_clean_opt(container),
                tail_lines=tail_lines,
                previous=previous,
            )
        )

    @router.get("/pods/{namespace}/{pod}/logs/stream")
    async def stream_pod_logs(
        request: Request,
        namespace: str,
        pod: str,
        container: str | None = None,
        tail_lines: Annotated[int, Query(ge=1, le=2000)] = 200,
        previous: bool = False,
    ) -> StreamingResponse:
        service = plugin.require_service()
        if not service.is_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Kubernetes plugin is not configured",
            )
        cleaned_container = _clean_opt(container)
        try:
            safe_ns = validate_k8s_segment(namespace, "namespace")
            safe_pod = validate_k8s_segment(pod, "pod")
            safe_container = (
                validate_k8s_segment(cleaned_container, "container") if cleaned_container else None
            )
        except KubeValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        events_iter = service.stream_pod_logs(
            namespace=safe_ns,
            pod=safe_pod,
            container=safe_container,
            tail_lines=tail_lines,
            previous=previous,
        )
        return sse_response(
            request,
            events_iter,
            ping_interval=plugin.sse_ping_interval,
            disconnect_poll_interval=plugin.sse_disconnect_poll_interval,
        )


def _register_action_and_exec_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.post("/actions/preview", response_model=KubeActionPreviewResponse)
    async def preview_action(
        body: KubeActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> KubeActionPreviewResponse:
        return await _run_service_call(
            lambda: plugin.require_service().preview_action(actor=principal.identity, req=body)
        )

    @router.post("/actions/execute", response_model=KubeActionExecuteResponse)
    async def execute_action(
        body: KubeActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> KubeActionExecuteResponse:
        return await _run_service_call(
            lambda: plugin.require_service().execute_action(
                actor=principal.identity,
                token=body.token,
            )
        )

    @router.websocket("/ws/pods/{namespace}/{pod}/exec")
    async def pod_exec_ws(
        websocket: WebSocket,
        namespace: str,
        pod: str,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
        container: str | None = None,
        shell: str = "/bin/sh",
    ) -> None:
        await handle_pod_exec(
            plugin=plugin,
            service=plugin.require_service(),
            sessions=plugin.require_sessions(),
            ws_connect=plugin.ws_connect,
            websocket=websocket,
            actor=principal.identity,
            namespace=namespace,
            pod=pod,
            container=_clean_opt(container),
            shell=shell,
            idle_check_interval=plugin.exec_idle_check_interval,
        )


def create_router(plugin: Plugin) -> APIRouter:
    """Create authenticated Kubernetes routes protected by require_running."""

    router = APIRouter(
        tags=["kubernetes"],
        dependencies=[Depends(require_running(plugin))],
    )
    _register_inventory_routes(router, plugin)
    _register_manifest_and_log_routes(router, plugin)
    _register_action_and_exec_routes(router, plugin)
    return router
