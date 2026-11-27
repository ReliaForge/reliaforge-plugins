"""Audit recording service implementing AuditRecorderProtocol and REST queries."""

from __future__ import annotations

from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel

from .models import AuditEntriesResponse, AuditHttpEntry, AuditHttpStatus, AuditSummaryResponse
from .store import AuditStore


class AuditRecorderService:
    """Capability service exposing ops_audit.recorder and HTTP query methods."""

    def __init__(self, store: AuditStore) -> None:
        self._store = store

    async def record(self, entry: AuditRecordInput) -> AuditEntryView:
        """Validate and persist a secret-free audit record."""

        validated = AuditRecordInput.model_validate(entry)
        return await self._store.insert(validated)

    async def query(
        self,
        *,
        plugin_id: str | None = None,
        actor: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEntryView]:
        """Return persisted entries matching AuditRecorderProtocol."""

        bounded_limit = min(max(limit, 1), 500)
        bounded_offset = max(offset, 0)
        return await self._store.query_protocol(
            plugin_id=plugin_id,
            actor=actor,
            outcome=outcome,
            limit=bounded_limit,
            offset=bounded_offset,
        )

    async def list_entries(
        self,
        *,
        plugin: str | None = None,
        actor: str | None = None,
        risk: RiskLevel | None = None,
        status: AuditHttpStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AuditEntriesResponse:
        """Query entries shaped for the HTTP API contract."""

        return await self._store.list_http_entries(
            plugin=plugin,
            actor=actor,
            risk=risk,
            status=status,
            limit=limit,
            offset=offset,
        )

    async def get_entry(self, audit_id: str) -> AuditHttpEntry | None:
        """Return one HTTP audit entry by ID."""

        return await self._store.get_http_entry(audit_id)

    async def get_summary(self) -> AuditSummaryResponse:
        """Return persistence status and 24-hour outcome totals."""

        return await self._store.get_summary()
