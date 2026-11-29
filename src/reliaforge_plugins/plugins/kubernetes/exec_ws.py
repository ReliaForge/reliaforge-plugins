"""Kubernetes Pod Exec WebSocket relay implementing v5/v4.channel.k8s.io."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException, status
from websockets.typing import Subprotocol

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import _resolve_audit_recorder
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

from .client import KubeValidationError
from .service import KubernetesService, validate_k8s_segment

_ALLOWED_SHELLS = frozenset({"/bin/sh", "/bin/bash", "/bin/ash"})
_K8S_EXEC_SUBPROTOCOLS = [
    Subprotocol("v5.channel.k8s.io"),
    Subprotocol("v4.channel.k8s.io"),
]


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
                plugin_id="kubernetes",
                actor=actor,
                action="pod.exec",
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=reason,
            )
        )


def parse_k8s_status_exit_code(payload: bytes) -> int:
    """Parse exit code from Kubernetes channel 3 metav1.Status JSON payload."""

    try:
        doc = json.loads(payload.decode("utf-8", errors="replace"))
    except ValueError:
        return 1
    if not isinstance(doc, dict):
        return 1
    if doc.get("status") == "Success":
        return 0
    details = doc.get("details")
    if isinstance(details, dict):
        causes = details.get("causes")
        if isinstance(causes, list):
            for cause in causes:
                if isinstance(cause, dict) and cause.get("reason") == "ExitCode":
                    try:
                        return int(str(cause.get("message", "1")))
                    except ValueError:
                        return 1
    return 1


async def _authorize_exec_connection(
    *,
    plugin: object,
    service: KubernetesService,
    sessions: SessionRegistry,
    actor: str,
    namespace: str,
    pod: str,
    container: str | None,
    shell: str,
) -> tuple[str, str, str | None, str, AuditRecorderProtocol]:
    try:
        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_pod = validate_k8s_segment(pod, "pod")
        safe_container = validate_k8s_segment(container, "container") if container else None
    except KubeValidationError as exc:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason=str(exc),
        ) from exc

    resolved_shell = shell.strip() or "/bin/sh"
    target = f"{safe_ns}/{safe_pod}"
    if not service.is_configured:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Kubernetes plugin is not configured",
        )

    recorder = _resolve_audit_recorder(plugin)
    if not service.settings.enable_exec or safe_ns not in service.settings.exec_allowed_namespaces:
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=target,
            reason="Pod exec is disabled or namespace is not allowed",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Pod exec access denied",
        )

    if resolved_shell not in _ALLOWED_SHELLS:
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=target,
            reason=f"Shell not allowed: {resolved_shell}",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Shell is not in exec allowlist",
        )

    if recorder is None:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="audit_unavailable",
        )

    if sessions.active_count >= sessions.max_sessions:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Maximum concurrent exec sessions reached",
        )

    return safe_ns, safe_pod, safe_container, resolved_shell, recorder


async def _connect_k8s_exec(
    *,
    websocket: WebSocket,
    service: KubernetesService,
    ws_connect: Callable[..., Any],
    namespace: str,
    pod: str,
    container: str | None,
    shell: str,
) -> Any | None:
    ws_url = service.client.exec_websocket_url(
        namespace=namespace,
        pod=pod,
        container=container,
        shell=shell,
    )
    connect_kwargs = service.client.websocket_connect_kwargs(ws_url)
    connect_kwargs["subprotocols"] = _K8S_EXEC_SUBPROTOCOLS

    k8s_ws: Any | None = None
    try:
        k8s_ws = await ws_connect(ws_url, **connect_kwargs)
        initial_resize = b"\x04" + json.dumps({"Width": 80, "Height": 24}).encode("utf-8")
        await k8s_ws.send(initial_resize)
    except Exception:
        if k8s_ws is not None:
            with contextlib.suppress(Exception):
                await k8s_ws.close()
        await websocket.send_text(encode_error("k8s_exec_connect_failed"))
        await _safe_close_browser(websocket, code=1000, reason="k8s_exec_connect_failed")
        return None
    return k8s_ws


async def _send_control_to_k8s(
    websocket: WebSocket,
    k8s_ws: Any,
    msg: ResizeControlMessage | PingControlMessage,
) -> None:
    if isinstance(msg, ResizeControlMessage):
        payload = json.dumps({"Width": msg.cols, "Height": msg.rows}).encode("utf-8")
        await k8s_ws.send(b"\x04" + payload)
    elif isinstance(msg, PingControlMessage):
        await websocket.send_text(encode_pong())


async def _send_v5_close_stdin(k8s_ws: Any) -> None:
    if getattr(k8s_ws, "subprotocol", None) == "v5.channel.k8s.io":
        with contextlib.suppress(Exception):
            await k8s_ws.send(b"\xff\x00")


async def _pump_browser_to_k8s(
    websocket: WebSocket,
    k8s_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
) -> None:
    try:
        while True:
            event = await websocket.receive()
            decoded = decode_ws_client_event(event)
            if isinstance(decoded, TerminalDisconnect):
                await _send_v5_close_stdin(k8s_ws)
                return
            sessions.touch(session_id)
            if isinstance(decoded, TerminalBinaryFrame):
                await k8s_ws.send(b"\x00" + decoded.data)
                sessions.record_bytes(session_id, bytes_in=len(decoded.data))
            elif isinstance(decoded, TerminalControlFrame):
                await _send_control_to_k8s(websocket, k8s_ws, decoded.message)
    except TerminalProtocolError as exc:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error(str(exc)))
    except WebSocketDisconnect:
        await _send_v5_close_stdin(k8s_ws)
    finally:
        _cancel_siblings(tasks)


async def _pump_k8s_to_browser(
    websocket: WebSocket,
    k8s_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
) -> None:
    try:
        async for frame in k8s_ws:
            raw = frame if isinstance(frame, bytes) else str(frame).encode("utf-8")
            if not raw:
                continue
            channel = raw[0]
            payload = raw[1:]
            if channel in {1, 2}:
                if payload:
                    sessions.touch(session_id)
                    await websocket.send_bytes(payload)
                    sessions.record_bytes(session_id, bytes_out=len(payload))
            elif channel == 3:
                exit_code = parse_k8s_status_exit_code(payload)
                await websocket.send_text(encode_exit(exit_code))
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error("k8s_exec_stream_error"))
    finally:
        _cancel_siblings(tasks)


async def _idle_watchdog(
    websocket: WebSocket,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
    *,
    idle_check_interval: float,
) -> None:
    try:
        while True:
            await asyncio.sleep(idle_check_interval)
            if sessions.is_idle_expired(session_id):
                with contextlib.suppress(Exception):
                    await websocket.send_text(encode_error("session_idle_timeout"))
                return
    except asyncio.CancelledError:
        raise
    finally:
        _cancel_siblings(tasks)


async def _record_session_closed(
    recorder: AuditRecorderProtocol,
    *,
    actor: str,
    target: str,
    safe_ns: str,
    safe_pod: str,
    safe_container: str | None,
    resolved_shell: str,
    target_id: str,
    sessions: SessionRegistry,
    session_id: str,
) -> None:
    stats = sessions.stats(session_id)
    duration = stats.duration_seconds if stats is not None else 0.0
    bytes_in = stats.bytes_in if stats is not None else 0
    bytes_out = stats.bytes_out if stats is not None else 0
    with contextlib.suppress(Exception):
        await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor=actor,
                action="pod.exec",
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="closed",
                reason=(
                    f"Closed pod exec session on {target} "
                    f"(duration {duration:.1f}s, {bytes_in}B in, {bytes_out}B out)"
                ),
                metadata={
                    "namespace": safe_ns,
                    "pod": safe_pod,
                    "container": safe_container or "",
                    "shell": resolved_shell,
                    "target_id": target_id,
                    "duration_seconds": duration,
                    "bytes_in": bytes_in,
                    "bytes_out": bytes_out,
                },
            )
        )


async def _relay_exec_tasks(
    *,
    websocket: WebSocket,
    k8s_ws: Any,
    sessions: SessionRegistry,
    session_id: str,
    idle_check_interval: float,
) -> None:
    tasks: list[asyncio.Task[None]] = []
    async with asyncio.TaskGroup() as tg:
        tasks.append(
            tg.create_task(_pump_browser_to_k8s(websocket, k8s_ws, sessions, session_id, tasks))
        )
        tasks.append(
            tg.create_task(_pump_k8s_to_browser(websocket, k8s_ws, sessions, session_id, tasks))
        )
        tasks.append(
            tg.create_task(
                _idle_watchdog(
                    websocket,
                    sessions,
                    session_id,
                    tasks,
                    idle_check_interval=idle_check_interval,
                )
            )
        )
    await _safe_close_browser(websocket, code=1000, reason="Session ended")


async def handle_pod_exec(
    *,
    plugin: object,
    service: KubernetesService,
    sessions: SessionRegistry,
    ws_connect: Callable[..., Any],
    websocket: WebSocket,
    actor: str,
    namespace: str,
    pod: str,
    container: str | None,
    shell: str,
    idle_check_interval: float = 1.0,
) -> None:
    """Authorize, audit, connect v5/v4.channel.k8s.io exec, and relay frames."""

    safe_ns, safe_pod, safe_container, resolved_shell, recorder = await _authorize_exec_connection(
        plugin=plugin,
        service=service,
        sessions=sessions,
        actor=actor,
        namespace=namespace,
        pod=pod,
        container=container,
        shell=shell,
    )
    target = f"{safe_ns}/{safe_pod}"
    await websocket.accept()

    try:
        async with sessions.track(websocket, actor=actor, target=target) as session_id:
            try:
                await recorder.record(
                    AuditRecordInput(
                        plugin_id="kubernetes",
                        actor=actor,
                        action="pod.exec",
                        target=target,
                        risk=RiskLevel.SENSITIVE,
                        outcome="started",
                        reason=f"Opened pod exec session on {target}",
                        metadata={
                            "namespace": safe_ns,
                            "pod": safe_pod,
                            "container": safe_container or "",
                            "shell": resolved_shell,
                            "target_id": service.target_id,
                        },
                    )
                )
            except Exception:
                await websocket.send_text(encode_error("audit_unavailable"))
                await _safe_close_browser(websocket, code=1013, reason="audit_unavailable")
                return
            k8s_ws = None
            try:
                k8s_ws = await _connect_k8s_exec(
                    websocket=websocket,
                    service=service,
                    ws_connect=ws_connect,
                    namespace=safe_ns,
                    pod=safe_pod,
                    container=safe_container,
                    shell=resolved_shell,
                )
                if k8s_ws is None:
                    return
                await _relay_exec_tasks(
                    websocket=websocket,
                    k8s_ws=k8s_ws,
                    sessions=sessions,
                    session_id=session_id,
                    idle_check_interval=idle_check_interval,
                )
            finally:
                try:
                    if k8s_ws is not None:
                        with contextlib.suppress(Exception):
                            await k8s_ws.close()
                finally:
                    await _record_session_closed(
                        recorder,
                        actor=actor,
                        target=target,
                        safe_ns=safe_ns,
                        safe_pod=safe_pod,
                        safe_container=safe_container,
                        resolved_shell=resolved_shell,
                        target_id=service.target_id,
                        sessions=sessions,
                        session_id=session_id,
                    )
    except SessionCapacityError:
        await websocket.send_text(encode_error("session_capacity_exceeded"))
        await _safe_close_browser(websocket, code=1013, reason="Session capacity reached")
