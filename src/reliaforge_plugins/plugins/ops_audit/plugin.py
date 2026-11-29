"""Lifecycle entrypoint for the ops_audit plugin."""

from __future__ import annotations

from reliaforge.events import PluginEvent
from reliaforge.plugins.contract import BasePlugin, HealthStatus, PluginHealth, PluginManifest

from reliaforge_plugins._shared.audit import AuditOutcome, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel

from .router import create_router
from .service import AuditRecorderService
from .settings import OpsAuditSettings
from .store import AuditStore
from .webhook import AuditWebhookNotifier

LIFECYCLE_EVENT_TOPIC = "platform.plugin.lifecycle"


class Plugin(BasePlugin):
    """Operations audit recorder plugin backed by a single serialized SQLite store."""

    settings_class = OpsAuditSettings

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)
        self._store: AuditStore | None = None
        self._notifier: AuditWebhookNotifier | None = None
        self._service: AuditRecorderService | None = None
        self.router = create_router(self)

    def require_service(self) -> AuditRecorderService:
        """Return the active recorder service or raise when stopped."""

        if self._service is None:
            raise RuntimeError("ops_audit service is unavailable")
        return self._service

    async def _on_initialize(self) -> None:
        if self.context is None:
            raise RuntimeError("plugin context is unavailable")
        settings = self.context.get_settings(OpsAuditSettings)
        store = AuditStore(db_path=settings.db_path, max_entries=settings.max_entries)
        await store.open()
        notifier: AuditWebhookNotifier | None = None
        if settings.webhook_url is not None:
            notifier = AuditWebhookNotifier(
                webhook_url=settings.webhook_url,
                webhook_format=settings.webhook_format,
                timeout_seconds=settings.webhook_timeout_seconds,
                verify_tls=settings.webhook_verify_tls,
                telegram_chat_id=settings.webhook_telegram_chat_id,
            )
        self._store = store
        self._notifier = notifier
        self._service = AuditRecorderService(store, notifier=notifier)
        self.context.register_service("ops_audit.recorder", self._service)
        self.context.subscribe(LIFECYCLE_EVENT_TOPIC, self._handle_lifecycle_event)

    async def _on_start(self) -> None:
        if self._store is None or self._service is None:
            raise RuntimeError("ops_audit store is unavailable")

    async def _on_stop(self) -> None:
        store = self._store
        notifier = self._notifier
        self._service = None
        self._notifier = None
        self._store = None
        try:
            if notifier is not None:
                await notifier.aclose()
        finally:
            if store is not None:
                await store.close()

    def _on_health_check(self) -> PluginHealth:
        if self._store is None or self._store.is_closed:
            return PluginHealth(status=HealthStatus.STOPPED)
        if not self._store.persistent:
            return PluginHealth(
                status=HealthStatus.DEGRADED,
                details={"reason": "audit_not_persistent", "persistent": False},
            )
        return PluginHealth(
            status=HealthStatus.HEALTHY,
            details={"persistent": True},
        )

    async def _handle_lifecycle_event(self, event: PluginEvent) -> None:
        if self._service is None or self._store is None or self._store.is_closed:
            return
        payload = event.payload
        target_plugin = str(payload.get("plugin_id") or "unknown")
        action = str(payload.get("action") or "lifecycle")
        actor = str(payload.get("actor") or "system")
        raw_outcome = str(payload.get("outcome") or "succeeded")
        state_value = str(payload.get("state") or "unknown")
        outcome: AuditOutcome = "succeeded" if raw_outcome == "succeeded" else "failed"
        await self._service.record(
            AuditRecordInput(
                plugin_id="platform",
                actor=actor,
                action=f"plugin.{action}",
                target=target_plugin,
                risk=RiskLevel.REVERSIBLE,
                outcome=outcome,
                reason=f"Plugin {target_plugin} {action} {raw_outcome} (state={state_value})",
                metadata={
                    "target_plugin": target_plugin,
                    "state": state_value,
                },
            )
        )
