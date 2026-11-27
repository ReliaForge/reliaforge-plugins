"""FastAPI route guards and fail-closed audit helpers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import HTTPException, WebSocketException, status
from reliaforge.plugins.contract import PluginState
from starlette.requests import HTTPConnection

from reliaforge_plugins._shared.audit import AuditRecorderProtocol


def require_running(plugin: object) -> Callable[[HTTPConnection], Awaitable[None]]:
    """Return a FastAPI dependency rejecting HTTP and WS requests unless plugin is RUNNING."""

    async def _require_running(conn: HTTPConnection) -> None:
        if getattr(plugin, "state", None) is PluginState.RUNNING:
            return
        if conn.scope.get("type") == "websocket":
            raise WebSocketException(
                code=status.WS_1013_TRY_AGAIN_LATER,
                reason="Plugin is not running",
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Plugin is not running",
        )

    return _require_running


def _resolve_audit_recorder(plugin: object) -> AuditRecorderProtocol | None:
    context = getattr(plugin, "context", None)
    if context is None:
        return None
    try:
        try_get = getattr(context, "try_get_service", None)
        if callable(try_get):
            recorder = try_get("ops_audit.recorder", AuditRecorderProtocol)
        else:
            recorder = context.get_service("ops_audit.recorder", AuditRecorderProtocol)
    except (LookupError, RuntimeError, TypeError):
        return None
    if isinstance(recorder, AuditRecorderProtocol):
        return recorder
    return None


def require_audit_recorder(plugin: object, read_only: bool) -> AuditRecorderProtocol | None:
    """Resolve ops_audit.recorder and fail closed with HTTP 503 when mutations are enabled."""

    recorder = _resolve_audit_recorder(plugin)
    if recorder is None and not read_only:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="audit_unavailable",
        )
    return recorder
