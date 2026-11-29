"""Docker Engine Exec PTY session adapter and browser WebSocket relay."""

from __future__ import annotations

import asyncio
import contextlib
import json
import ssl
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote, urlsplit

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException, status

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

from .service import DockerComposeService, DockerServiceError, validate_container_ref

_ALLOWED_SHELLS = frozenset({"/bin/sh", "/bin/bash", "/bin/ash"})


@runtime_checkable
class DockerExecSessionProtocol(Protocol):
    """Bidirectional exec session interface (implemented by Docker API or test fake)."""

    async def read(self) -> bytes: ...

    async def write(self, data: bytes) -> None: ...

    async def resize(self, cols: int, rows: int) -> None: ...

    async def exit_code(self) -> int: ...

    async def aclose(self) -> None: ...


ExecConnector = Callable[..., Awaitable[DockerExecSessionProtocol]]


class _DockerEngineExecSession:
    """Live Docker Engine API /exec/{id}/start raw upgraded stream session."""

    def __init__(
        self,
        *,
        service: DockerComposeService,
        exec_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        initial_bytes: bytes,
    ) -> None:
        self._service = service
        self._exec_id = exec_id
        self._reader = reader
        self._writer = writer
        self._initial_bytes = initial_bytes

    async def read(self) -> bytes:
        if self._initial_bytes:
            chunk = self._initial_bytes
            self._initial_bytes = b""
            return chunk
        return await self._reader.read(4096)

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def resize(self, cols: int, rows: int) -> None:
        path = f"/{self._service.settings.api_version}/exec/{quote(self._exec_id, safe='')}/resize"
        await self._service.client.post(path, params={"h": str(rows), "w": str(cols)})

    async def exit_code(self) -> int:
        path = f"/{self._service.settings.api_version}/exec/{quote(self._exec_id, safe='')}/json"
        try:
            resp = await self._service.client.get(path)
            if 200 <= resp.status_code < 300:
                doc = resp.json()
                if isinstance(doc, Mapping):
                    code = doc.get("ExitCode")
                    if isinstance(code, int) and not isinstance(code, bool):
                        return code
        except Exception:
            return 1
        return 0

    async def aclose(self) -> None:
        self._writer.close()
        with contextlib.suppress(Exception):
            await self._writer.wait_closed()


def _build_ws_ssl_context(service: DockerComposeService) -> ssl.SSLContext | None:
    api_url = service.settings.api_url or ""
    if urlsplit(api_url).scheme != "https":
        return None
    if not service.settings.verify_tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if service.settings.ca_bundle_path:
        return ssl.create_default_context(cafile=service.settings.ca_bundle_path)
    return ssl.create_default_context()


async def _open_raw_docker_stream(
    service: DockerComposeService,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    settings = service.settings
    if settings.is_unix_socket:
        open_unix = getattr(asyncio, "open_unix_connection", None)
        if not callable(open_unix) or settings.unix_socket_path is None:
            raise RuntimeError("Unix domain socket streaming is unsupported on this platform")
        reader, writer = await open_unix(settings.unix_socket_path)
        return reader, writer, "docker"
    parsed = urlsplit(settings.api_url or "")
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    ssl_ctx = _build_ws_ssl_context(service)
    reader, writer = await asyncio.open_connection(host, port, ssl=ssl_ctx)
    return reader, writer, parsed.netloc


async def open_docker_exec_session(
    *,
    service: DockerComposeService,
    container_id: str,
    shell: str,
) -> DockerExecSessionProtocol:
    """Create a Docker exec instance, upgrade TCP/Unix socket, and issue initial resize."""

    api_ver = service.settings.api_version
    create_resp = await service.client.post(
        f"/{api_ver}/containers/{quote(container_id, safe='')}/exec",
        json={
            "AttachStdin": True,
            "AttachStdout": True,
            "AttachStderr": True,
            "Tty": True,
            "Cmd": [shell],
        },
    )
    if not (200 <= create_resp.status_code < 300):
        raise RuntimeError(f"Docker exec creation failed with HTTP {create_resp.status_code}")
    exec_doc = create_resp.json()
    exec_id = str(exec_doc.get("Id") or "").strip() if isinstance(exec_doc, Mapping) else ""
    if not exec_id:
        raise RuntimeError("Docker exec creation returned empty exec Id")

    reader, writer, host_header = await _open_raw_docker_stream(service)
    body = json.dumps({"Detach": False, "Tty": True}).encode("utf-8")
    token_hdr = ""
    if service.settings.api_token is not None:
        tok = service.settings.api_token.get_secret_value().strip()
        if tok:
            token_hdr = f"Authorization: Bearer {tok}\r\n"
    request_bytes = (
        f"POST /{api_ver}/exec/{quote(exec_id, safe='')}/start HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        "Connection: Upgrade\r\n"
        "Upgrade: tcp\r\n"
        "Content-Type: application/json\r\n"
        f"{token_hdr}"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode("ascii") + body
    writer.write(request_bytes)
    await writer.drain()

    header_buf = bytearray()
    while b"\r\n\r\n" not in header_buf:
        chunk = await reader.read(1024)
        if not chunk:
            writer.close()
            raise RuntimeError("Docker exec stream closed before upgrade handshake")
        header_buf.extend(chunk)
        if len(header_buf) > 16384:
            writer.close()
            raise RuntimeError("Docker exec upgrade header exceeded limit")

    sep = header_buf.index(b"\r\n\r\n") + 4
    initial_bytes = bytes(header_buf[sep:])
    session = _DockerEngineExecSession(
        service=service,
        exec_id=exec_id,
        reader=reader,
        writer=writer,
        initial_bytes=initial_bytes,
    )
    with contextlib.suppress(Exception):
        await session.resize(80, 24)
    return session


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
                plugin_id="docker_compose",
                actor=actor,
                action="container.exec",
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=reason,
            )
        )


async def _resolve_exec_target(
    service: DockerComposeService,
    ref: str,
) -> tuple[str, str]:
    allowed = frozenset(service.settings.allowed_exec_containers)
    try:
        doc = await service.inspect_container_raw(ref)
    except DockerServiceError as exc:
        if ref in allowed and service.exec_connector is not None:
            return ref, ref
        if exc.status_code == status.HTTP_404_NOT_FOUND and ref not in allowed:
            raise WebSocketException(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Container exec access denied",
            ) from exc
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason=exc.detail,
        ) from exc

    full_id = str(doc.get("Id") or ref)
    names = doc.get("Names")
    raw_name = doc.get("Name") or (names[0] if isinstance(names, list) and names else "")
    name = str(raw_name).lstrip("/").strip() or full_id[:12]
    return full_id, name


async def _authorize_exec_connection(
    *,
    plugin: object,
    service: DockerComposeService,
    sessions: SessionRegistry,
    actor: str,
    actor_role: str,
    container_id: str,
    shell: str,
) -> tuple[str, str, str, AuditRecorderProtocol]:
    try:
        ref = validate_container_ref(container_id)
    except DockerServiceError as exc:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason=exc.detail,
        ) from exc

    if not service.is_configured:
        raise WebSocketException(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Docker Compose plugin is not configured",
        )

    recorder = _resolve_audit_recorder(plugin)
    if actor_role != "admin":
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=ref,
            reason="Admin role required for container exec",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Admin role required for container exec",
        )

    resolved_shell = shell.strip() or "/bin/sh"
    if not service.settings.enable_exec:
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=ref,
            reason="Container exec is disabled",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Container exec is disabled",
        )

    full_id, container_name = await _resolve_exec_target(service, ref)
    allowed = frozenset(service.settings.allowed_exec_containers)
    candidates = {ref, full_id, full_id[:12], container_name}
    if not (candidates & allowed):
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=container_name,
            reason=f"Container is not in allowed_exec_containers: {container_name}",
        )
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Container exec access denied",
        )

    if resolved_shell not in _ALLOWED_SHELLS:
        await _safe_record_denied(
            recorder,
            actor=actor,
            target=container_name,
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

    return full_id, container_name, resolved_shell, recorder


async def _pump_browser_to_container(
    websocket: WebSocket,
    exec_session: DockerExecSessionProtocol,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
    counters: dict[str, int],
) -> None:
    try:
        while True:
            event = await websocket.receive()
            decoded = decode_ws_client_event(event)
            if isinstance(decoded, TerminalDisconnect):
                return
            sessions.touch(session_id)
            if isinstance(decoded, TerminalBinaryFrame):
                counters["bytes_in"] += len(decoded.data)
                await exec_session.write(decoded.data)
            elif isinstance(decoded, TerminalControlFrame):
                msg = decoded.message
                if isinstance(msg, ResizeControlMessage):
                    await exec_session.resize(msg.cols, msg.rows)
                elif isinstance(msg, PingControlMessage):
                    await websocket.send_text(encode_pong())
    except TerminalProtocolError as exc:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error(str(exc)))
    except WebSocketDisconnect:
        return
    finally:
        _cancel_siblings(tasks)


async def _pump_container_to_browser(
    websocket: WebSocket,
    exec_session: DockerExecSessionProtocol,
    sessions: SessionRegistry,
    session_id: str,
    tasks: list[asyncio.Task[None]],
    counters: dict[str, int],
) -> None:
    try:
        while True:
            chunk = await exec_session.read()
            if not chunk:
                code = await exec_session.exit_code()
                counters["exit_code"] = code
                await websocket.send_text(encode_exit(code))
                return
            sessions.touch(session_id)
            counters["bytes_out"] += len(chunk)
            await websocket.send_bytes(chunk)
    except asyncio.CancelledError:
        raise
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.send_text(encode_error("docker_exec_stream_error"))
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
    container_id: str,
    container_name: str,
    shell: str,
    started_monotonic: float,
    counters: Mapping[str, int],
) -> None:
    duration_seconds = round(max(0.0, time.monotonic() - started_monotonic), 2)
    metadata: dict[str, Any] = {
        "container_id": container_id,
        "container_name": container_name,
        "shell": shell,
        "duration_seconds": duration_seconds,
        "bytes_in": counters["bytes_in"],
        "bytes_out": counters["bytes_out"],
    }
    if counters["exit_code"] >= 0:
        metadata["exit_code"] = counters["exit_code"]
    with contextlib.suppress(Exception):
        await recorder.record(
            AuditRecordInput(
                plugin_id="docker_compose",
                actor=actor,
                action="container.exec",
                target=container_name,
                risk=RiskLevel.SENSITIVE,
                outcome="closed",
                reason=(
                    f"Closed container exec session on {container_name} ({duration_seconds:.2f}s)"
                ),
                metadata=metadata,
            )
        )


async def handle_container_exec(
    *,
    plugin: object,
    service: DockerComposeService,
    sessions: SessionRegistry,
    exec_connector: ExecConnector,
    websocket: WebSocket,
    actor: str,
    actor_role: str,
    container_id: str,
    shell: str,
    idle_check_interval: float = 1.0,
) -> None:
    """Authorize, audit, attach Docker exec PTY, and relay WebSocket frames."""

    full_id, container_name, resolved_shell, recorder = await _authorize_exec_connection(
        plugin=plugin,
        service=service,
        sessions=sessions,
        actor=actor,
        actor_role=actor_role,
        container_id=container_id,
        shell=shell,
    )
    await websocket.accept()
    started_monotonic = time.monotonic()
    counters = {"bytes_in": 0, "bytes_out": 0, "exit_code": -1}

    try:
        async with sessions.track(websocket, actor=actor, target=container_name) as session_id:
            try:
                await recorder.record(
                    AuditRecordInput(
                        plugin_id="docker_compose",
                        actor=actor,
                        action="container.exec",
                        target=container_name,
                        risk=RiskLevel.SENSITIVE,
                        outcome="started",
                        reason=f"Opened container exec session on {container_name}",
                        metadata={
                            "container_id": full_id,
                            "container_name": container_name,
                            "shell": resolved_shell,
                        },
                    )
                )
            except Exception:
                await websocket.send_text(encode_error("audit_unavailable"))
                await _safe_close_browser(websocket, code=1013, reason="audit_unavailable")
                return

            exec_session: DockerExecSessionProtocol | None = None
            try:
                try:
                    exec_session = await exec_connector(
                        service=service,
                        container_id=full_id,
                        shell=resolved_shell,
                    )
                except Exception:
                    await websocket.send_text(encode_error("docker_exec_connect_failed"))
                    await _safe_close_browser(
                        websocket,
                        code=1000,
                        reason="docker_exec_connect_failed",
                    )
                    return

                tasks: list[asyncio.Task[None]] = []
                async with asyncio.TaskGroup() as tg:
                    tasks.append(
                        tg.create_task(
                            _pump_browser_to_container(
                                websocket,
                                exec_session,
                                sessions,
                                session_id,
                                tasks,
                                counters,
                            )
                        )
                    )
                    tasks.append(
                        tg.create_task(
                            _pump_container_to_browser(
                                websocket,
                                exec_session,
                                sessions,
                                session_id,
                                tasks,
                                counters,
                            )
                        )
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
            finally:
                if exec_session is not None:
                    with contextlib.suppress(Exception):
                        await exec_session.aclose()
                await _record_session_closed(
                    recorder,
                    actor=actor,
                    container_id=full_id,
                    container_name=container_name,
                    shell=resolved_shell,
                    started_monotonic=started_monotonic,
                    counters=counters,
                )
    except SessionCapacityError:
        await websocket.send_text(encode_error("session_capacity_exceeded"))
        await _safe_close_browser(websocket, code=1013, reason="Session capacity reached")
