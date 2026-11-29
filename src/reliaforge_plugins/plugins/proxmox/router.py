"""FastAPI router for Proxmox VE endpoints and LXC WebSocket terminal."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, status
from reliaforge.auth import ManagementPrincipal

from reliaforge_plugins._shared.guards import require_admin, require_operator, require_running
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
)

from .client import ProxmoxNotConfiguredError, ProxmoxUpstreamError, ProxmoxValidationError
from .models import (
    GuestKind,
    ProxmoxActionExecuteRequest,
    ProxmoxActionExecuteResponse,
    ProxmoxActionPreviewRequest,
    ProxmoxActionPreviewResponse,
    ProxmoxBackupsResponse,
    ProxmoxDisksResponse,
    ProxmoxGuestAgentResponse,
    ProxmoxGuestsResponse,
    ProxmoxOverviewResponse,
    ProxmoxRrdResponse,
    ProxmoxSnapshotsResponse,
    ProxmoxStorageResponse,
    ProxmoxSyslogResponse,
    ProxmoxTaskLogResponse,
    ProxmoxTasksResponse,
    RrdTimeframe,
)
from .service import ProxmoxAuditUnavailableError, ProxmoxPolicyError
from .terminal import handle_lxc_terminal

if TYPE_CHECKING:
    from .plugin import Plugin

T = TypeVar("T")


async def _run_service_call(call: Callable[[], Awaitable[T]]) -> T:
    try:
        return await call()
    except ProxmoxNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except ProxmoxAuditUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="audit_unavailable",
        ) from exc
    except ProxmoxValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (ProxmoxPolicyError, IntentRejectedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except IntentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (IntentExpiredError, IntentMismatchError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ProxmoxUpstreamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _register_inventory_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/overview", response_model=ProxmoxOverviewResponse)
    async def get_overview() -> ProxmoxOverviewResponse:
        return await _run_service_call(plugin.require_service().get_overview)

    @router.get("/nodes/{node}/guests", response_model=ProxmoxGuestsResponse)
    async def get_node_guests(node: str) -> ProxmoxGuestsResponse:
        return await _run_service_call(lambda: plugin.require_service().get_node_guests(node))

    @router.get("/nodes/{node}/storage", response_model=ProxmoxStorageResponse)
    async def get_node_storage(node: str) -> ProxmoxStorageResponse:
        return await _run_service_call(lambda: plugin.require_service().get_node_storage(node))

    @router.get("/nodes/{node}/rrd", response_model=ProxmoxRrdResponse)
    async def get_node_rrd(node: str, timeframe: RrdTimeframe = "hour") -> ProxmoxRrdResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_node_rrd(node, timeframe)
        )

    @router.get("/nodes/{node}/{kind}/{vmid}/rrd", response_model=ProxmoxRrdResponse)
    async def get_guest_rrd(
        node: str,
        kind: GuestKind,
        vmid: int,
        timeframe: RrdTimeframe = "hour",
    ) -> ProxmoxRrdResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_guest_rrd(node, kind, vmid, timeframe)
        )

    @router.get("/nodes/{node}/{kind}/{vmid}/snapshots", response_model=ProxmoxSnapshotsResponse)
    async def get_guest_snapshots(
        node: str,
        kind: GuestKind,
        vmid: int,
    ) -> ProxmoxSnapshotsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_guest_snapshots(node, kind, vmid)
        )

    @router.get("/nodes/{node}/backups", response_model=ProxmoxBackupsResponse)
    async def get_node_backups(
        node: str,
        stale_hours: Annotated[int, Query(ge=1, le=720)] = 48,
    ) -> ProxmoxBackupsResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_node_backups(node, stale_hours=stale_hours)
        )

    @router.get("/nodes/{node}/disks", response_model=ProxmoxDisksResponse)
    async def get_node_disks(node: str) -> ProxmoxDisksResponse:
        return await _run_service_call(lambda: plugin.require_service().get_node_disks(node))

    @router.get("/nodes/{node}/qemu/{vmid}/agent-info", response_model=ProxmoxGuestAgentResponse)
    async def get_guest_agent_info(
        node: str,
        vmid: int,
    ) -> ProxmoxGuestAgentResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_guest_agent_info(node, vmid)
        )


def _register_task_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.get("/nodes/{node}/tasks", response_model=ProxmoxTasksResponse)
    async def get_node_tasks(
        node: str,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> ProxmoxTasksResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_node_tasks(node, limit=limit)
        )

    @router.get("/nodes/{node}/tasks/{upid}/log", response_model=ProxmoxTaskLogResponse)
    async def get_task_log(node: str, upid: str) -> ProxmoxTaskLogResponse:
        return await _run_service_call(lambda: plugin.require_service().get_task_log(node, upid))

    @router.get("/nodes/{node}/syslog", response_model=ProxmoxSyslogResponse)
    async def get_node_syslog(
        node: str,
        limit: Annotated[int, Query(ge=1, le=2000)] = 200,
    ) -> ProxmoxSyslogResponse:
        return await _run_service_call(
            lambda: plugin.require_service().get_node_syslog(node, limit=limit)
        )


def _register_action_and_ws_routes(router: APIRouter, plugin: Plugin) -> None:
    @router.post(
        "/nodes/{node}/{kind}/{vmid}/actions/preview",
        response_model=ProxmoxActionPreviewResponse,
    )
    async def preview_action(
        node: str,
        kind: GuestKind,
        vmid: int,
        body: ProxmoxActionPreviewRequest,
        principal: Annotated[ManagementPrincipal, Depends(require_operator)],
    ) -> ProxmoxActionPreviewResponse:
        return await _run_service_call(
            lambda: plugin.require_service().preview_action(
                actor=principal.identity,
                node=node,
                kind=kind,
                vmid=vmid,
                action=body.action,
                snapname=body.snapname,
                description=body.description,
                include_ram=body.include_ram,
                principal=principal,
            )
        )

    @router.post(
        "/nodes/{node}/{kind}/{vmid}/actions/execute",
        response_model=ProxmoxActionExecuteResponse,
    )
    async def execute_action(
        node: str,
        kind: GuestKind,
        vmid: int,
        body: ProxmoxActionExecuteRequest,
        principal: Annotated[ManagementPrincipal, Depends(require_operator)],
    ) -> ProxmoxActionExecuteResponse:
        return await _run_service_call(
            lambda: plugin.require_service().execute_action(
                actor=principal.identity,
                node=node,
                kind=kind,
                vmid=vmid,
                token=body.token,
                principal=principal,
            )
        )

    @router.websocket("/ws/nodes/{node}/lxc/{vmid}/terminal")
    async def lxc_terminal_ws(
        websocket: WebSocket,
        node: str,
        vmid: int,
        principal: Annotated[ManagementPrincipal, Depends(require_admin)],
    ) -> None:
        await handle_lxc_terminal(
            plugin=plugin,
            service=plugin.require_service(),
            sessions=plugin.require_sessions(),
            ws_connect=plugin.ws_connect,
            websocket=websocket,
            principal=principal,
            actor=principal.identity,
            node=node,
            vmid=vmid,
            heartbeat_interval=plugin.terminal_heartbeat_interval,
            idle_check_interval=plugin.terminal_idle_check_interval,
        )


def create_router(plugin: Plugin) -> APIRouter:
    """Create authenticated Proxmox routes protected by require_running."""

    router = APIRouter(
        tags=["proxmox"],
        dependencies=[Depends(require_running(plugin))],
    )
    _register_inventory_routes(router, plugin)
    _register_task_routes(router, plugin)
    _register_action_and_ws_routes(router, plugin)
    return router
