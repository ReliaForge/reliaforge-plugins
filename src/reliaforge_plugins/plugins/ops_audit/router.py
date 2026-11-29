"""FastAPI router for ops_audit entries, export, and summary endpoints."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from reliaforge_plugins._shared.guards import require_running
from reliaforge_plugins._shared.intents import RiskLevel

from .models import (
    AuditEntriesResponse,
    AuditExportFormat,
    AuditHttpEntry,
    AuditHttpStatus,
    AuditSummaryResponse,
)

if TYPE_CHECKING:
    from .plugin import Plugin

_VALID_STATUSES = frozenset({"succeeded", "failed", "blocked"})
_CSV_COLUMNS = (
    "id",
    "occurred_at",
    "actor",
    "plugin_id",
    "action_id",
    "target",
    "risk",
    "status",
    "summary",
)
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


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


def _parse_timestamp(value: str | None, *, label: str) -> float | None:
    cleaned = _clean_optional_str(value)
    if cleaned is None:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid {label} timestamp",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _neutralize_csv_cell(value: str) -> str:
    if value.startswith(_CSV_FORMULA_PREFIXES) or value.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


def _render_csv(entries: list[AuditHttpEntry]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    for entry in entries:
        writer.writerow(
            [
                _neutralize_csv_cell(entry.id),
                _neutralize_csv_cell(entry.occurred_at),
                _neutralize_csv_cell(entry.actor),
                _neutralize_csv_cell(entry.plugin_id),
                _neutralize_csv_cell(entry.action_id),
                _neutralize_csv_cell(entry.target),
                _neutralize_csv_cell(entry.risk.value),
                _neutralize_csv_cell(entry.status),
                _neutralize_csv_cell(entry.summary),
            ]
        )
    return buffer.getvalue()


def _render_jsonl(entries: list[AuditHttpEntry]) -> str:
    if not entries:
        return ""
    return "".join(f"{entry.model_dump_json()}\n" for entry in entries)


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
        q: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> AuditEntriesResponse:
        service = plugin.require_service()
        return await service.list_entries(
            plugin=_clean_optional_str(plugin_filter),
            actor=_clean_optional_str(actor),
            risk=_parse_risk(risk),
            status=_parse_status(status_filter),
            q=_clean_optional_str(q),
            since_epoch=_parse_timestamp(since, label="since"),
            until_epoch=_parse_timestamp(until, label="until"),
            limit=limit,
            offset=offset,
        )

    @router.get("/entries/export")
    async def export_entries(
        export_format: Annotated[AuditExportFormat, Query(alias="format")] = "jsonl",
        plugin_filter: Annotated[str | None, Query(alias="plugin")] = None,
        actor: str | None = None,
        risk: str | None = None,
        status_filter: Annotated[str | None, Query(alias="status")] = None,
        q: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
    ) -> Response:
        service = plugin.require_service()
        entries = await service.export_entries(
            plugin=_clean_optional_str(plugin_filter),
            actor=_clean_optional_str(actor),
            risk=_parse_risk(risk),
            status=_parse_status(status_filter),
            q=_clean_optional_str(q),
            since_epoch=_parse_timestamp(since, label="since"),
            until_epoch=_parse_timestamp(until, label="until"),
            limit=limit,
        )
        if export_format == "csv":
            body = _render_csv(entries)
            media_type = "text/csv; charset=utf-8"
        else:
            body = _render_jsonl(entries)
            media_type = "application/x-ndjson; charset=utf-8"
        disposition = f'attachment; filename="reliaforge-ops-audit.{export_format}"'
        return Response(
            content=body,
            media_type=media_type,
            headers={
                "Content-Disposition": disposition,
                "X-Content-Type-Options": "nosniff",
            },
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
