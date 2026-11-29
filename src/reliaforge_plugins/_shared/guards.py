"""FastAPI route guards, 3-tier RBAC helpers, and fail-closed audit helpers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import HTTPException, WebSocketException, status
from reliaforge.auth import ManagementPrincipal, current_principal
from reliaforge.plugins.contract import PluginState
from starlette.requests import HTTPConnection

from reliaforge_plugins._shared.audit import AuditRecorderProtocol

RoleName = Literal["viewer", "operator", "admin"]

ROLE_RANK: dict[RoleName, int] = {
    "viewer": 0,
    "operator": 1,
    "admin": 2,
}

_VALID_ROLES: dict[str, RoleName] = {
    "viewer": "viewer",
    "operator": "operator",
    "admin": "admin",
}


def resolve_principal_role(principal: object) -> RoleName:
    """Resolve a principal's RBAC role, failing closed on unknown values.

    Principals missing a ``role`` attribute or having ``role=None`` default to
    ``"admin"`` for backward compatibility with v0.1 ``ManagementPrincipal``.
    Any unrecognized string or non-string role value resolves strictly to
    ``"viewer"``.
    """

    if principal is None:
        return "viewer"
    raw_role = getattr(principal, "role", "admin")
    if raw_role is None:
        return "admin"
    if isinstance(raw_role, str):
        return _VALID_ROLES.get(raw_role, "viewer")
    return "viewer"


def has_minimum_role(principal: object, minimum_role: RoleName) -> bool:
    """Return whether ``principal`` holds at least ``minimum_role``."""

    return ROLE_RANK[resolve_principal_role(principal)] >= ROLE_RANK[minimum_role]


def enforce_minimum_role(
    principal: object,
    minimum_role: RoleName,
    *,
    is_websocket: bool = False,
) -> None:
    """Raise HTTP 403 or WebSocket 1008 when ``principal`` lacks ``minimum_role``."""

    if has_minimum_role(principal, minimum_role):
        return
    message = f"Requires {minimum_role} role"
    if is_websocket:
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason=message)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=message)


def require_minimum_role(
    minimum_role: RoleName,
) -> Callable[[HTTPConnection], Awaitable[ManagementPrincipal]]:
    """Return a FastAPI dependency enforcing ``minimum_role`` on HTTP and WS routes."""

    async def _require_minimum_role(conn: HTTPConnection) -> ManagementPrincipal:
        principal = current_principal(conn)
        enforce_minimum_role(
            principal,
            minimum_role,
            is_websocket=(conn.scope.get("type") == "websocket"),
        )
        return principal

    return _require_minimum_role


require_operator = require_minimum_role("operator")
require_admin = require_minimum_role("admin")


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
