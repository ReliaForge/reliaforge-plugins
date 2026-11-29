"""Proxmox LXC WebSocket terminal bridge using termproxy + vncwebsocket."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException, status
from websockets.typing import Subprotocol

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import _resolve_audit_recorder, enforce_minimum_role
from reliaforge_plugins._shared.intents import RiskLevel
from reliaforge_plugins._shared.sessions import SessionCapacityError, SessionRegistry
from reliaforge_plugins._shared.terminal import (
    PingControlMessage,
    ResizeControlMessage,
    TerminalBinaryFrame,
    TerminalControlFrame,
    TerminalDisconnect,
    TerminalProtocolError,
    decode_ws_client_event,
    encode_error,
    encode_exit,
    encode_pong,
)

from .client import ProxmoxError, ProxmoxValidationError
from .service import ProxmoxService, validate_node_name


def _cancel_siblings(tasks: list[asyncio.Task[None]]) -> None:
    current = asyncio.current_task()
    for task in tasks:
        if task is not current and not task.done():
            task.cancel()


async def _safe_close_browser(websocket: WebSocket, code: int = 1000, reason: str = "") -> None:
    with contextlib.suppress(Exception):
        await websocket.close(code=code, reason=reason)


async def _safe_record_denied(
    recorder: AuditRecorderProtocol | None,
    *,
    actor: str,
    target: str,
    reason: str,
) -> None:
    if recorder is None:
        return
    with contextlib.suppress(Exception):
        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action="lxc.terminal",
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=reason,
            )
        )


async def _authorize_terminal_connection(
    *,
    plugin: object,
    service: ProxmoxService,
    sessions: SessionRegistry,
    principal: object | None = None,
    actor: str,
    node: str,
    vmid: int,
) -> tuple[str, AuditRecorderProtocol]:
    try:
        safe_node = validate_node_name(node)
    except ProxmoxValidationError as exc:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Invalid node name",
        ) from exc

    target = f"{safe_node}/lxc/{vmid}"
    recorder = _resolve_audit_recorder(plugin)
    if principal is not None:
        try:
            enforce_minimum_role(principal, "admin", is_websocket=True)
        except WebSocketException:
            await _safe_record_denied(
                recorder,
                actor=actor,
                target=target,
                reason="Requires admin role",
            )
            raise

    if not service.is_configured:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Proxmox plugin is not configured",
        )

    if not service.settings.enable_terminal or vmid not in service.settings.allowed_terminal_vmids:
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=target,
            reason="LXC terminal is disabled or VMID not allowed",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="LXC terminal access denied",
        )

    if recorder is None:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="audit_unavailable",
        )

    if sessions.active_count >= sessions.max_sessions:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Maximum concurrent terminal sessions reached",
        )
    return safe_node, recorder


async def _handshake_pve_websocket(
    *,
    websocket: WebSocket,
    service: ProxmoxService,
    ws_connect: Callable[..., Any],
    node: str,
    vmid: int,
) -> Any | None:
    try:
        ticket_info = await service.create_lxc_termproxy(node, vmid)
    except ProxmoxError:
        await websocket.send_text(encode_error("pve_termproxy_failed"))
        await _safe_close_browser(websocket, code=1000, reason="pve_termproxy_failed")
        return None

    port = ticket_info.get("port")
    ticket = ticket_info.get("ticket")
    user = ticket_info.get("user")
    if port is None or not isinstance(ticket, str) or not isinstance(user, str) or not ticket:
        await websocket.send_text(encode_error("pve_termproxy_failed"))
        await _safe_close_browser(websocket, code=1000, reason="pve_termproxy_failed")
        return None

    ws_url = service.client.vnc_websocket_url(node, vmid, port=port, ticket=ticket)
    connect_kwargs: dict[str, Any] = {
        "additional_headers": {"Authorization": service.client.auth_header},
        "subprotocols": [Subprotocol("binary")],
    }
    if ws_url.startswith("wss://"):
        connect_kwargs["ssl"] = service.client.ssl_context()

    pve_ws: Any | None = None
    try:
        pve_ws = await ws_connect(ws_url, **connect_kwargs)
        await pve_ws.send(f"{user}:{ticket}\n".encode())
        ack = await asyncio.wait_for(pve_ws.recv(), timeout=5.0)
    except Exception:
        if pve_ws is not None:
            with contextlib.suppress(Exception):
                await pve_ws.close()
        await websocket.send_text(encode_error("pve_console_auth_rejected"))
        await _safe_close_browser(websocket, code=1000, reason="pve_console_auth_rejected")
        return None

    ack_text = ack.decode("utf-8", errors="replace") if isinstance(ack, bytes) else str(ack)
    if ack_text.strip() != "OK":
        with contextlib.suppress(Exception):
            await pve_ws.close()
        await websocket.send_text(encode_error("pve_console_auth_rejected"))
        await _safe_close_browser(websocket, code=1000, reason="pve_console_auth_rejected")
        return None
    return pve_ws


async def _pump_browser_to_pve(
    websocket: WebSocket,
    pve_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
) -> None:
    try:
        while True:
            event = await websocket.receive()
            decoded = decode_ws_client_event(event)
            if isinstance(decoded, TerminalDisconnect):
                return
            if isinstance(decoded, TerminalBinaryFrame):
                sessions.touch(session_id)
                sessions.record_bytes(session_id, bytes_in=len(decoded.data))
                header = f"0:{len(decoded.data)}:".encode("ascii")
                await pve_ws.send(header + decoded.data)
            elif isinstance(decoded, TerminalControlFrame):
                sessions.touch(session_id)
                msg = decoded.message
                if isinstance(msg, ResizeControlMessage):
                    await pve_ws.send(f"1:{msg.cols}:{msg.rows}:".encode("ascii"))
                elif isinstance(msg, PingControlMessage):
                    await websocket.send_text(encode_pong())
    except TerminalProtocolError as exc:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error(str(exc)))
    except WebSocketDisconnect:
        return
    finally:
        _cancel_siblings(tasks)


async def _pump_pve_to_browser(
    websocket: WebSocket,
    pve_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
) -> None:
    try:
        async for message in pve_ws:
            payload = message if isinstance(message, bytes) else str(message).encode("utf-8")
            if payload:
                sessions.touch(session_id)
                sessions.record_bytes(session_id, bytes_out=len(payload))
                await websocket.send_bytes(payload)
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_exit(0))
    except asyncio.CancelledError:
        raise
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error("pve_stream_error"))
    finally:
        _cancel_siblings(tasks)


async def _heartbeat_and_idle_watchdog(
    websocket: WebSocket,
    pve_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
    *,
    heartbeat_interval: float,
    idle_check_interval: float,
) -> None:
    loop = asyncio.get_running_loop()
    last_heartbeat = loop.time()
    step = min(heartbeat_interval, idle_check_interval)
    try:
        while True:
            await asyncio.sleep(step)
            if sessions.is_idle_expired(session_id):
                with contextlib.suppress(Exception):
                    await websocket.send_text(encode_error("session_idle_timeout"))
                return
            now = loop.time()
            if now - last_heartbeat >= heartbeat_interval:
                await pve_ws.send(b"2")
                last_heartbeat = now
    except asyncio.CancelledError:
        raise
    except Exception:
        return
    finally:
        _cancel_siblings(tasks)


async def _record_terminal_closed(
    recorder: AuditRecorderProtocol,
    sessions: SessionRegistry,
    session_id: str,
    *,
    actor: str,
    target: str,
    node: str,
    vmid: int,
) -> None:
    session_stats = sessions.stats(session_id)
    duration_seconds = session_stats.duration_seconds if session_stats is not None else 0.0
    bytes_in = session_stats.bytes_in if session_stats is not None else 0
    bytes_out = session_stats.bytes_out if session_stats is not None else 0
    with contextlib.suppress(Exception):
        await recorder.record(
            AuditRecordInput(
                plugin_id="proxmox",
                actor=actor,
                action="lxc.terminal",
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="closed",
                reason=(
                    f"Closed LXC terminal session on {target} (duration {duration_seconds:.3f}s)"
                ),
                metadata={
                    "node": node,
                    "vmid": vmid,
                    "duration_seconds": duration_seconds,
                    "bytes_in": bytes_in,
                    "bytes_out": bytes_out,
                },
            )
        )


async def handle_lxc_terminal(
    *,
    plugin: object,
    service: ProxmoxService,
    sessions: SessionRegistry,
    ws_connect: Callable[..., Any],
    websocket: WebSocket,
    principal: object | None = None,
    actor: str,
    node: str,
    vmid: int,
    heartbeat_interval: float = 30.0,
    idle_check_interval: float = 1.0,
) -> None:
    """Authenticate, audit, connect PVE termproxy/vncwebsocket, and relay terminal I/O."""

    safe_node, recorder = await _authorize_terminal_connection(
        plugin=plugin,
        service=service,
        sessions=sessions,
        principal=principal,
        actor=actor,
        node=node,
        vmid=vmid,
    )
    target = f"{safe_node}/lxc/{vmid}"
    await websocket.accept()

    try:
        async with sessions.track(websocket, actor=actor, target=target) as session_id:
            try:
                await recorder.record(
                    AuditRecordInput(
                        plugin_id="proxmox",
                        actor=actor,
                        action="lxc.terminal",
                        target=target,
                        risk=RiskLevel.SENSITIVE,
                        outcome="started",
                        reason=f"Opened LXC terminal session on {target}",
                        metadata={"node": safe_node, "vmid": vmid},
                    )
                )
            except Exception:
                await websocket.send_text(encode_error("audit_unavailable"))
                await _safe_close_browser(websocket, code=1013, reason="audit_unavailable")
                return
            pve_ws = None
            try:
                pve_ws = await _handshake_pve_websocket(
                    websocket=websocket,
                    service=service,
                    ws_connect=ws_connect,
                    node=safe_node,
                    vmid=vmid,
                )
                if pve_ws is None:
                    return
                tasks: list[asyncio.Task[None]] = []
                async with asyncio.TaskGroup() as tg:
                    tasks.append(
                        tg.create_task(
                            _pump_browser_to_pve(websocket, pve_ws, sessions, session_id, tasks)
                        )
                    )
                    tasks.append(
                        tg.create_task(
                            _pump_pve_to_browser(websocket, pve_ws, sessions, session_id, tasks)
                        )
                    )
                    tasks.append(
                        tg.create_task(
                            _heartbeat_and_idle_watchdog(
                                websocket,
                                pve_ws,
                                sessions,
                                session_id,
                                tasks,
                                heartbeat_interval=heartbeat_interval,
                                idle_check_interval=idle_check_interval,
                            )
                        )
                    )
                await _safe_close_browser(websocket, code=1000, reason="Session ended")
            finally:
                try:
                    if pve_ws is not None:
                        with contextlib.suppress(Exception):
                            await pve_ws.close()
                finally:
                    await _record_terminal_closed(
                        recorder,
                        sessions,
                        session_id,
                        actor=actor,
                        target=target,
                        node=safe_node,
                        vmid=vmid,
                    )
    except SessionCapacityError:
        await websocket.send_text(encode_error("session_capacity_exceeded"))
        await _safe_close_browser(websocket, code=1013, reason="Session capacity reached")
