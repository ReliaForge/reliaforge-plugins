"""Audit recording service implementing AuditRecorderProtocol and REST queries."""

from __future__ import annotations

import logging

from reliaforge_plugins._shared.audit import AuditEntryView, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel

from .models import AuditEntriesResponse, AuditHttpEntry, AuditHttpStatus, AuditSummaryResponse
from .store import AuditStore, _format_summary, map_outcome_to_status
from .webhook import AuditWebhookNotifier

logger = logging.getLogger("reliaforge.plugins.ops_audit.service")


class AuditRecorderService:
    """Capability service exposing ops_audit.recorder and HTTP query methods."""

    def __init__(
        self,
        store: AuditStore,
        *,
        notifier: AuditWebhookNotifier | None = None,
    ) -> None:
        self._store = store
        self._notifier = notifier

    async def record(self, entry: AuditRecordInput) -> AuditEntryView:
        """Validate, persist, and asynchronously notify configured webhooks."""

        validated = AuditRecordInput.model_validate(entry)
        view = await self._store.insert(validated)
        if self._notifier is not None:
            try:
                api_status = map_outcome_to_status(validated.outcome)
                summary = _format_summary(validated, api_status)
                self._notifier.notify(view, status=api_status, summary=summary)
            except Exception as exc:
                logger.warning(
                    "Failed to schedule audit webhook notification (%s)",
                    type(exc).__name__,
                )
        return view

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
        q: str | None = None,
        since_epoch: float | None = None,
        until_epoch: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AuditEntriesResponse:
        """Query entries shaped for the HTTP API contract."""

        return await self._store.list_http_entries(
            plugin=plugin,
            actor=actor,
            risk=risk,
            status=status,
            q=q,
            since_epoch=since_epoch,
            until_epoch=until_epoch,
            limit=limit,
            offset=offset,
        )

    async def export_entries(
        self,
        *,
        plugin: str | None = None,
        actor: str | None = None,
        risk: RiskLevel | None = None,
        status: AuditHttpStatus | None = None,
        q: str | None = None,
        since_epoch: float | None = None,
        until_epoch: float | None = None,
        limit: int = 1000,
    ) -> list[AuditHttpEntry]:
        """Query bounded entries for JSONL or CSV export."""

        return await self._store.export_http_entries(
            plugin=plugin,
            actor=actor,
            risk=risk,
            status=status,
            q=q,
            since_epoch=since_epoch,
            until_epoch=until_epoch,
            limit=limit,
        )

    async def get_entry(self, audit_id: str) -> AuditHttpEntry | None:
        """Return one HTTP audit entry by ID."""

        return await self._store.get_http_entry(audit_id)

    async def get_summary(self) -> AuditSummaryResponse:
        """Return persistence status and 24-hour outcome totals."""

        return await self._store.get_summary(webhook_enabled=self._notifier is not None)
