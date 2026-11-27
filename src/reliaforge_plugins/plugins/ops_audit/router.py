"""FastAPI router for ops_audit entries and summary endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, status

from reliaforge_plugins._shared.guards import require_running
from reliaforge_plugins._shared.intents import RiskLevel

from .models import AuditEntriesResponse, AuditHttpEntry, AuditHttpStatus, AuditSummaryResponse

if TYPE_CHECKING:
    from .plugin import Plugin

_VALID_STATUSES = frozenset({"succeeded", "failed", "blocked"})


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _parse_risk(value: str | None) -> RiskLevel | None:
    cleaned = _clean_optional_str(value)
    if cleaned is None:
        return None
    try:
        return RiskLevel(cleaned)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid risk filter",
        ) from exc


def _parse_status(value: str | None) -> AuditHttpStatus | None:
    cleaned = _clean_optional_str(value)
    if cleaned is None:
        return None
    if cleaned not in _VALID_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid status filter",
        )
    return cast(AuditHttpStatus, cleaned)


def create_router(plugin: Plugin) -> APIRouter:
    """Create authenticated audit query routes protected by require_running."""

    router = APIRouter(
        tags=["ops_audit"],
        dependencies=[Depends(require_running(plugin))],
    )

    @router.get("/entries", response_model=AuditEntriesResponse)
    async def list_entries(
        plugin_filter: Annotated[str | None, Query(alias="plugin")] = None,
        actor: str | None = None,
        risk: str | None = None,
        status_filter: Annotated[str | None, Query(alias="status")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> AuditEntriesResponse:
        service = plugin.require_service()
        return await service.list_entries(
            plugin=_clean_optional_str(plugin_filter),
            actor=_clean_optional_str(actor),
            risk=_parse_risk(risk),
            status=_parse_status(status_filter),
            limit=limit,
            offset=offset,
        )

    @router.get("/entries/{audit_id}", response_model=AuditHttpEntry)
    async def get_entry(audit_id: str) -> AuditHttpEntry:
        service = plugin.require_service()
        entry = await service.get_entry(audit_id)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Audit entry not found",
            )
        return entry

    @router.get("/summary", response_model=AuditSummaryResponse)
    async def get_summary() -> AuditSummaryResponse:
        service = plugin.require_service()
        return await service.get_summary()

    return router
