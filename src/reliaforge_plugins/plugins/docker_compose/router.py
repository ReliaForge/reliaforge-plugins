"""FastAPI routes for Docker inventory, Compose diff, logs SSE, actions, and Exec WS."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import StreamingResponse
from reliaforge.auth import ManagementPrincipal, current_principal

from reliaforge_plugins._shared.guards import require_running
from reliaforge_plugins._shared.sse import sse_response

from .exec_ws import handle_container_exec, open_docker_exec_session
from .models import (
    DockerActionExecuteRequest,
    DockerActionExecuteResponse,
    DockerActionPreviewRequest,
    DockerActionPreviewResponse,
    DockerContainerDetailResponse,
    DockerContainersResponse,
    DockerLogsResponse,
    DockerStackDiffResponse,
    DockerStacksResponse,
    DockerSummaryResponse,
)
from .service import DockerComposeService, DockerServiceError

if TYPE_CHECKING:
    from .plugin import Plugin

_T = TypeVar("_T")


def _clean_opt(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _get_service(plugin: Plugin) -> DockerComposeService:
    return plugin.require_service()


async def _handle_async(plugin: Plugin, fn: Callable[[], Awaitable[_T]]) -> _T:
    try:
        return await fn()
    except DockerServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except HTTPException:
        raise
    except Exception as exc:
        plugin.logger.error("docker_compose request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def _register_inventory_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/summary", response_model=DockerSummaryResponse)
    async def get_summary() -> DockerSummaryResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, service.get_summary)

    @router.get("/stacks", response_model=DockerStacksResponse)
    async def list_stacks() -> DockerStacksResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, service.list_stacks)

    @router.get("/stacks/{project}/diff", response_model=DockerStackDiffResponse)
    async def get_stack_diff(project: str) -> DockerStackDiffResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, lambda: service.get_stack_diff(project))

    @router.get("/containers", response_model=DockerContainersResponse)
    async def list_containers(project: str | None = None) -> DockerContainersResponse:
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.list_containers(project=_clean_opt(project)),
        )

    @router.get("/containers/{container_id}", response_model=DockerContainerDetailResponse)
    async def get_container(container_id: str) -> DockerContainerDetailResponse:
        service = _get_service(plugin)
        return await _handle_async(plugin, lambda: service.get_container_detail(container_id))


def _register_log_and_action_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/containers/{container_id}/logs", response_model=DockerLogsResponse)
    async def get_container_logs(
        container_id: str,
        tail: Annotated[int, Query(ge=1, le=2000)] = 200,
        timestamps: bool = True,
    ) -> DockerLogsResponse:
        service = _get_service(plugin)
        return await _handle_async(
            plugin,
            lambda: service.get_logs(container_id, tail=tail, timestamps=timestamps),
        )

    @router.get("/containers/{container_id}/logs/stream")
    async def stream_container_logs(
        request: Request,
        container_id: str,
        tail: Annotated[int, Query(ge=1, le=2000)] = 100,
        timestamps: bool = False,
    ) -> StreamingResponse:
        service = _get_service(plugin)
        full_id, tty = await _handle_async(
            plugin,
            lambda: service.prepare_log_stream(container_id),
        )
        events_iter = service.stream_logs(
            container_id=full_id,
            tty=tty,
            tail=tail,
            timestamps=timestamps,
        )
        return sse_response(
            request,
            events_iter,
            ping_interval=plugin.sse_ping_interval,
            disconnect_poll_interval=plugin.sse_disconnect_poll_interval,
        )

    @router.post("/actions/preview", response_model=DockerActionPreviewResponse)
    async def preview_action(
        body: DockerActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> DockerActionPreviewResponse:
        service = _get_service(plugin)
        role = str(getattr(principal, "role", "admin"))
        return await _handle_async(
            plugin,
            lambda: service.preview_action(
                req=body,
                actor=principal.identity,
                actor_role=role,
                plugin=plugin,
            ),
        )

    @router.post("/actions/execute", response_model=DockerActionExecuteResponse)
    async def execute_action(
        body: DockerActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
    ) -> DockerActionExecuteResponse:
        service = _get_service(plugin)
        role = str(getattr(principal, "role", "admin"))
        return await _handle_async(
            plugin,
            lambda: service.execute_action(
                token=body.token,
                actor=principal.identity,
                actor_role=role,
                plugin=plugin,
            ),
        )

    @router.websocket("/ws/containers/{container_id}/exec")
    async def container_exec_ws(
        websocket: WebSocket,
        container_id: str,
        principal: Annotated[ManagementPrincipal, Depends(current_principal)],
        shell: str = "/bin/sh",
    ) -> None:
        service = _get_service(plugin)
        connector = plugin.exec_connector or service.exec_connector or open_docker_exec_session
        role = str(getattr(principal, "role", "admin"))
        await handle_container_exec(
            plugin=plugin,
            service=service,
            sessions=plugin.require_sessions(),
            exec_connector=connector,
            websocket=websocket,
            actor=principal.identity,
            actor_role=role,
            container_id=container_id,
            shell=shell,
            idle_check_interval=plugin.exec_idle_check_interval,
        )


def create_router(plugin: Plugin) -> APIRouter:
    """Create authenticated Docker Compose routes protected by require_running."""

    router = APIRouter(
        tags=["docker_compose"],
        dependencies=[Depends(require_running(plugin))],
    )
    _register_inventory_routes(router, plugin)
    _register_log_and_action_routes(router, plugin)
    return router
