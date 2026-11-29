"""Asynchronous failure-isolated webhook notifier for ops_audit events."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from typing import Any

import httpx
from pydantic import SecretStr

from reliaforge_plugins._shared.audit import AuditEntryView

from .models import AuditHttpStatus
from .settings import WebhookFormat, normalize_webhook_url

logger = logging.getLogger("reliaforge.plugins.ops_audit.webhook")

MAX_PENDING_WEBHOOK_TASKS = 32


@dataclass(frozen=True)
class AuditWebhookEvent:
    """Secret-free audit snapshot formatted for outbound webhook delivery."""

    id: str
    occurred_at: str
    plugin_id: str
    actor: str
    action_id: str
    target: str
    risk: str
    status: AuditHttpStatus
    outcome: str
    summary: str


def _format_json(event: AuditWebhookEvent, _chat_id: str | None) -> dict[str, Any]:
    return {
        "id": event.id,
        "occurred_at": event.occurred_at,
        "plugin_id": event.plugin_id,
        "actor": event.actor,
        "action_id": event.action_id,
        "target": event.target,
        "risk": event.risk,
        "status": event.status,
        "outcome": event.outcome,
        "summary": event.summary,
    }


def _format_slack(event: AuditWebhookEvent, _chat_id: str | None) -> dict[str, Any]:
    headline = f"[{event.status.upper()}] {event.plugin_id}.{event.action_id} on {event.target}"
    text = f"{headline} — {event.summary} (actor={event.actor}, risk={event.risk}, id={event.id})"
    return {
        "text": text,
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"ReliaForge Audit · {event.status.upper()}",
                },
            },
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Plugin / Action:*\n`{event.plugin_id}` · `{event.action_id}`",
                    },
                    {"type": "mrkdwn", "text": f"*Target:*\n`{event.target}`"},
                    {"type": "mrkdwn", "text": f"*Actor:*\n{event.actor}"},
                    {"type": "mrkdwn", "text": f"*Risk / Status:*\n{event.risk} / {event.status}"},
                ],
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Summary:* {event.summary}"},
            },
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"ID: `{event.id}` · {event.occurred_at}"}],
            },
        ],
    }


def _plain_sre_summary(event: AuditWebhookEvent) -> str:
    return (
        f"[ReliaForge Audit | {event.status.upper()}] "
        f"{event.plugin_id}.{event.action_id}\n"
        f"Target: {event.target}\n"
        f"Actor: {event.actor} | Risk: {event.risk} | Outcome: {event.outcome}\n"
        f"Summary: {event.summary}\n"
        f"ID: {event.id} @ {event.occurred_at}"
    )


def _format_feishu(event: AuditWebhookEvent, _chat_id: str | None) -> dict[str, Any]:
    return {
        "msg_type": "text",
        "content": {"text": _plain_sre_summary(event)},
    }


def _format_discord(event: AuditWebhookEvent, _chat_id: str | None) -> dict[str, Any]:
    content = (
        f"**[ReliaForge Audit · {event.status.upper()}]** "
        f"`{event.plugin_id}.{event.action_id}`\n"
        f"Target: `{event.target}` | Actor: `{event.actor}` | Risk: `{event.risk}`\n"
        f"Summary: {event.summary}\n"
        f"ID: `{event.id}` · {event.occurred_at}"
    )
    return {"content": content[:1900]}


def _format_telegram(event: AuditWebhookEvent, chat_id: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"text": _plain_sre_summary(event)}
    if chat_id:
        payload["chat_id"] = chat_id
    return payload


_FORMATTERS: dict[
    WebhookFormat,
    Callable[[AuditWebhookEvent, str | None], dict[str, Any]],
] = {
    "json": _format_json,
    "slack": _format_slack,
    "feishu": _format_feishu,
    "discord": _format_discord,
    "telegram": _format_telegram,
}


def format_webhook_payload(
    event: AuditWebhookEvent,
    *,
    webhook_format: WebhookFormat,
    telegram_chat_id: str | None = None,
) -> dict[str, Any]:
    """Build a secret-free outbound payload for the configured webhook format."""

    formatter = _FORMATTERS[webhook_format]
    return formatter(event, telegram_chat_id)


def _validate_webhook_target(raw_url: str | SecretStr) -> SecretStr:
    normalized = normalize_webhook_url(raw_url)
    if normalized is None:
        raise ValueError("webhook_url must use http or https with a valid host")
    return normalized


class AuditWebhookNotifier:
    """Bounded async webhook dispatcher that never blocks or fails audit recording."""

    def __init__(
        self,
        *,
        webhook_url: str | SecretStr,
        webhook_format: WebhookFormat = "json",
        timeout_seconds: float = 3.0,
        verify_tls: bool = True,
        telegram_chat_id: str | None = None,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_pending_tasks: int = MAX_PENDING_WEBHOOK_TASKS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_pending_tasks < 1:
            raise ValueError("max_pending_tasks must be at least 1")

        self._webhook_url = _validate_webhook_target(webhook_url)
        self._webhook_format = webhook_format
        self._timeout_seconds = timeout_seconds
        self._telegram_chat_id = telegram_chat_id.strip() if telegram_chat_id else None
        self._telegram_chat_id = self._telegram_chat_id or None
        self._max_pending_tasks = max_pending_tasks
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            verify=verify_tls,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
            transport=transport,
        )
        # Insertion-ordered dict gives O(1) removal and O(1) oldest-task eviction.
        self._pending_tasks: dict[asyncio.Task[None], None] = {}
        self._dropped_count = 0
        self._closed = False

    def __repr__(self) -> str:
        return (
            f"AuditWebhookNotifier(format={self._webhook_format!r}, "
            f"pending={len(self._pending_tasks)}, closed={self._closed})"
        )

    @property
    def pending_count(self) -> int:
        return len(self._pending_tasks)

    @property
    def dropped_count(self) -> int:
        return self._dropped_count

    def notify(
        self,
        entry: AuditEntryView,
        *,
        status: AuditHttpStatus,
        summary: str,
    ) -> None:
        """Schedule asynchronous webhook delivery without waiting on network I/O."""

        if self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("Skipping webhook delivery for %s (no active event loop)", entry.id)
            return

        if len(self._pending_tasks) >= self._max_pending_tasks:
            oldest = next(iter(self._pending_tasks))
            self._pending_tasks.pop(oldest, None)
            oldest.cancel()
            self._dropped_count += 1
            logger.warning(
                "Dropped oldest pending audit webhook task (limit=%d)",
                self._max_pending_tasks,
            )

        event = AuditWebhookEvent(
            id=entry.id,
            occurred_at=entry.timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            plugin_id=entry.plugin_id,
            actor=entry.actor,
            action_id=entry.action,
            target=entry.target,
            risk=entry.risk.value,
            status=status,
            outcome=entry.outcome,
            summary=summary,
        )
        payload = format_webhook_payload(
            event,
            webhook_format=self._webhook_format,
            telegram_chat_id=self._telegram_chat_id,
        )
        task = loop.create_task(self._deliver_safe(entry.id, payload))
        self._pending_tasks[task] = None
        task.add_done_callback(self._on_task_done)

    async def flush(self) -> None:
        """Await all currently scheduled webhook tasks without raising delivery errors."""

        pending = list(self._pending_tasks)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def aclose(self) -> None:
        """Drain bounded pending tasks, cancel stragglers, and close owned HTTP client."""

        self._closed = True
        pending = list(self._pending_tasks)
        if pending:
            _, still_pending = await asyncio.wait(
                pending,
                timeout=min(self._timeout_seconds + 0.25, 2.0),
            )
            for task in still_pending:
                self._pending_tasks.pop(task, None)
                task.cancel()
            if still_pending:
                await asyncio.gather(*still_pending, return_exceptions=True)
        if self._owns_client:
            await self._client.aclose()

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        self._pending_tasks.pop(task, None)
        if not task.cancelled():
            # Retrieve exception so asyncio never warns on unretrieved task exceptions.
            _ = task.exception()

    async def _deliver_safe(self, entry_id: str, payload: dict[str, Any]) -> None:
        try:
            response = await self._client.post(
                self._webhook_url.get_secret_value(),
                json=payload,
                timeout=self._timeout_seconds,
            )
            if response.status_code >= 400:
                logger.warning(
                    "Audit webhook returned HTTP %s for entry %s",
                    response.status_code,
                    entry_id,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Audit webhook delivery failed for entry %s (%s)",
                entry_id,
                type(exc).__name__,
            )
