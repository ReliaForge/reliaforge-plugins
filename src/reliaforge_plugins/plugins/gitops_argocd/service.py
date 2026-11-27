"""Argo CD HTTP client integration, polling, and guarded action orchestration."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)

from .models import (
    ArgoAction,
    ArgoActionExecuteResponse,
    ArgoActionPreviewResponse,
    ArgoApplication,
    ArgoApplicationDetailResponse,
    ArgoApplicationsResponse,
    ArgoResource,
)
from .settings import GitOpsArgoCdSettings

_APP_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ALL_ACTIONS: tuple[ArgoAction, ...] = ("refresh", "hard_refresh", "sync")


class ArgoCdServiceError(Exception):
    """Domain error mapped cleanly by the router."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _validate_app_name(name: str) -> str:
    cleaned = name.strip()
    if _APP_NAME_PATTERN.fullmatch(cleaned) is None:
        raise ArgoCdServiceError(status.HTTP_400_BAD_REQUEST, "Invalid Argo CD application name")
    return cleaned


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _parse_resources(raw_resources: object) -> list[ArgoResource]:
    if not isinstance(raw_resources, list):
        return []
    parsed: list[ArgoResource] = []
    for item in raw_resources:
        entry = _as_dict(item)
        health_block = _as_dict(entry.get("health"))
        parsed.append(
            ArgoResource(
                kind=str(entry.get("kind") or "Resource"),
                namespace=str(entry.get("namespace") or ""),
                name=str(entry.get("name") or ""),
                status=str(entry.get("status") or "Unknown"),
                health=str(health_block.get("status") or "Unknown"),
            )
        )
    return parsed


def _parse_application(
    raw: object,
    *,
    web_base_url: str,
    allow_actions: set[str],
    read_only: bool,
    app_namespace: str,
) -> tuple[ArgoApplication, list[ArgoResource], str]:
    root = _as_dict(raw)
    metadata = _as_dict(root.get("metadata"))
    spec = _as_dict(root.get("spec"))
    destination = _as_dict(spec.get("destination"))
    sync_policy = _as_dict(spec.get("syncPolicy"))
    automated = _as_dict(sync_policy.get("automated"))
    status_block = _as_dict(root.get("status"))
    sync_block = _as_dict(status_block.get("sync"))
    health_block = _as_dict(status_block.get("health"))
    op_state = _as_dict(status_block.get("operationState"))
    sync_result = _as_dict(op_state.get("syncResult"))

    name = str(metadata.get("name") or "")
    raw_ns = metadata.get("namespace")
    meta_namespace = raw_ns.strip() if isinstance(raw_ns, str) else ""
    namespace_ok = not meta_namespace or meta_namespace == app_namespace
    resources = _parse_resources(status_block.get("resources"))
    out_of_sync_count = sum(1 for res in resources if res.status == "OutOfSync")
    revision = str(sync_block.get("revision") or sync_result.get("revision") or "")
    web_url = f"{web_base_url}/applications/{quote(name, safe='')}" if web_base_url and name else ""
    allowed = (
        list(_ALL_ACTIONS) if (not read_only and namespace_ok and name in allow_actions) else []
    )

    app = ArgoApplication(
        name=name,
        project=str(spec.get("project") or "default"),
        namespace=str(destination.get("namespace") or ""),
        sync_status=str(sync_block.get("status") or "Unknown"),
        health_status=str(health_block.get("status") or "Unknown"),
        revision=revision,
        self_heal=bool(automated.get("selfHeal", False)),
        prune=bool(automated.get("prune", False)),
        out_of_sync_count=out_of_sync_count,
        web_url=web_url,
        allowed_actions=allowed,
    )
    return app, resources, meta_namespace


class ArgoCdService:
    """Service layer backing Argo CD queries, guarded actions, and capability checks."""

    def __init__(self, settings: GitOpsArgoCdSettings) -> None:
        self._settings = settings
        self._intents = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, tuple[str, ArgoAction]] = {}
        self._client: BoundedClient | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._healthy = False
        self._last_app_count = 0
        self._allowed_apps = frozenset(settings.allowed_action_apps)
        self._cross_namespace_apps: set[str] = set()

    @property
    def is_configured(self) -> bool:
        return self._settings.is_configured

    @property
    def is_healthy(self) -> bool:
        return self._healthy

    def set_client(self, client: BoundedClient) -> None:
        """Replace the HTTP client (primarily for deterministic unit testing)."""

        self._client = client

    async def start(self) -> None:
        """Initialize the bounded HTTP client and start background polling."""

        if not self._settings.is_configured:
            self._healthy = False
            return
        if self._client is None:
            assert self._settings.argocd_url is not None
            assert self._settings.api_token is not None
            raw_client = shared_http.build_async_client(
                self._settings.argocd_url,
                timeout_seconds=self._settings.query_timeout_seconds,
                verify_tls=self._settings.verify_tls,
                ca_bundle_path=self._settings.ca_bundle_path,
                headers={
                    "Authorization": f"Bearer {self._settings.api_token.get_secret_value()}",
                    "Accept": "application/json",
                },
            )
            self._client = BoundedClient(raw_client, max_concurrency=8)
        self._healthy = True
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """Stop background polling, clear pending intents, and close HTTP resources."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        self._pending_actions.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._cross_namespace_apps.clear()
        self._healthy = False

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot without URLs or hostnames."""

        if not self._settings.is_configured:
            return PluginHealth(
                status=HealthStatus.DEGRADED,
                details={"configured": False},
            )
        return PluginHealth(
            status=HealthStatus.HEALTHY if self._healthy else HealthStatus.DEGRADED,
            details={
                "configured": True,
                "healthy": self._healthy,
                "applications": self._last_app_count,
            },
        )

    async def poll_health_once(self) -> bool:
        """Execute a single background health check against Argo CD."""

        if not self._settings.is_configured or self._client is None:
            self._healthy = False
            return False
        try:
            response = await self._client.get("/api/v1/applications")
            if not (200 <= response.status_code < 300):
                self._healthy = False
                return False
            payload = _as_dict(response.json())
        except (httpx.HTTPError, ValueError):
            self._healthy = False
            return False
        items = payload.get("items")
        if isinstance(items, list):
            self._last_app_count = len(items)
        self._healthy = True
        return True

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_health_once()
            except Exception:
                self._healthy = False
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def list_applications(self) -> ArgoApplicationsResponse:
        """Fetch and normalize all Argo CD applications."""

        if not self._settings.is_configured or self._client is None:
            return ArgoApplicationsResponse(
                configured=False,
                read_only=self._settings.read_only,
                argocd_web_url="",
                applications=[],
            )
        payload = await self._request_json("GET", "/api/v1/applications")
        raw_items = payload.get("items")
        apps: list[ArgoApplication] = []
        cross_ns: set[str] = set()
        if isinstance(raw_items, list):
            for item in raw_items:
                app, _, meta_ns = _parse_application(
                    item,
                    web_base_url=self._settings.effective_web_url,
                    allow_actions=set(self._allowed_apps),
                    read_only=self._settings.read_only,
                    app_namespace=self._settings.app_namespace,
                )
                if meta_ns and meta_ns != self._settings.app_namespace and app.name:
                    cross_ns.add(app.name)
                apps.append(app)
        self._cross_namespace_apps = cross_ns
        self._last_app_count = len(apps)
        self._healthy = True
        return ArgoApplicationsResponse(
            configured=True,
            read_only=self._settings.read_only,
            argocd_web_url=self._settings.effective_web_url,
            applications=apps,
        )

    async def get_application(self, name: str) -> ArgoApplicationDetailResponse:
        """Fetch one Argo CD application and its resource tree."""

        app_name = _validate_app_name(name)
        self._require_configured()
        payload = await self._request_json(
            "GET",
            f"/api/v1/applications/{quote(app_name, safe='')}",
            params={"appNamespace": self._settings.app_namespace},
            not_found_detail=f"Argo CD application not found: {app_name}",
        )
        app, resources, meta_ns = _parse_application(
            payload,
            web_base_url=self._settings.effective_web_url,
            allow_actions=set(self._allowed_apps),
            read_only=self._settings.read_only,
            app_namespace=self._settings.app_namespace,
        )
        if meta_ns and meta_ns != self._settings.app_namespace:
            self._cross_namespace_apps.add(app_name)
        else:
            self._cross_namespace_apps.discard(app_name)
        self._healthy = True
        return ArgoApplicationDetailResponse(**app.model_dump(), resources=resources)

    async def get_summary(self) -> dict[str, int | bool]:
        """Capability method consumed by infra_overview (argocd.applications)."""

        if not self._settings.is_configured or self._client is None:
            return {"configured": False, "total": 0, "synced": 0, "healthy": 0}
        inventory = await self.list_applications()
        apps = inventory.applications
        return {
            "configured": True,
            "total": len(apps),
            "synced": sum(1 for app in apps if app.sync_status == "Synced"),
            "healthy": sum(1 for app in apps if app.health_status == "Healthy"),
        }

    async def preview_action(
        self,
        *,
        name: str,
        action: ArgoAction,
        actor: str,
        plugin: object,
    ) -> ArgoActionPreviewResponse:
        """Validate policies and issue a single-use confirmation intent."""

        app_name = _validate_app_name(name)
        self._enforce_write_policy(app_name, plugin)
        await self._verify_app_namespace(app_name)

        risk = RiskLevel.REVERSIBLE if action == "sync" else RiskLevel.SAFE
        warnings: list[str] = []
        if action == "sync":
            warnings.append("Sync executes with prune=false; orphaned resources are preserved.")
        elif action == "hard_refresh":
            warnings.append("Hard refresh invalidates Argo CD manifest cache.")

        intent = self._intents.issue(
            actor=actor,
            plugin_id="gitops_argocd",
            action_id=action,
            target=app_name,
            risk=risk,
            payload={"app": app_name, "action": action},
        )
        if len(self._pending_actions) >= 1024:
            oldest = next(iter(self._pending_actions))
            self._pending_actions.pop(oldest, None)
        self._pending_actions[intent.token] = (app_name, action)
        return ArgoActionPreviewResponse(
            token=intent.token,
            action_id=action,
            target=app_name,
            risk=risk,
            summary=f"Run Argo CD '{action}' on application '{app_name}'",
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_action(
        self,
        *,
        name: str,
        token: str,
        actor: str,
        plugin: object,
    ) -> ArgoActionExecuteResponse:
        """Re-validate policy, consume intent once, execute with prune=false, and audit."""

        app_name = _validate_app_name(name)
        recorder = self._enforce_write_policy(app_name, plugin)
        await self._verify_app_namespace(app_name)
        pending = self._pending_actions.pop(token, None)
        if pending is None:
            raise ArgoCdServiceError(
                status.HTTP_404_NOT_FOUND,
                "Confirmation intent was not found or already used",
            )
        _, action = pending
        risk = RiskLevel.REVERSIBLE if action == "sync" else RiskLevel.SAFE
        try:
            self._intents.consume(
                token,
                actor=actor,
                plugin_id="gitops_argocd",
                action_id=action,
                target=app_name,
                payload={"app": app_name, "action": action},
            )
        except IntentNotFoundError as exc:
            raise ArgoCdServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise ArgoCdServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise ArgoCdServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        return await self._perform_upstream_action(
            app_name=app_name,
            action=action,
            risk=risk,
            actor=actor,
            recorder=recorder,
        )

    async def _perform_upstream_action(
        self,
        *,
        app_name: str,
        action: ArgoAction,
        risk: RiskLevel,
        actor: str,
        recorder: AuditRecorderProtocol,
    ) -> ArgoActionExecuteResponse:
        assert self._client is not None
        encoded_name = quote(app_name, safe="")
        try:
            if action == "sync":
                # Guardrail: sync never enables resource pruning automatically.
                response = await self._client.post(
                    f"/api/v1/applications/{encoded_name}/sync",
                    params={"appNamespace": self._settings.app_namespace},
                    json={"prune": False, "dryRun": False},
                )
            elif action == "hard_refresh":
                response = await self._client.get(
                    f"/api/v1/applications/{encoded_name}",
                    params={"refresh": "hard", "appNamespace": self._settings.app_namespace},
                )
            else:
                response = await self._client.get(
                    f"/api/v1/applications/{encoded_name}",
                    params={"refresh": "normal", "appNamespace": self._settings.app_namespace},
                )
        except httpx.HTTPError as exc:
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="gitops_argocd",
                    actor=actor,
                    action=f"argocd.{action}",
                    target=app_name,
                    risk=risk,
                    outcome="failed",
                    reason=f"Upstream request failed ({type(exc).__name__})",
                    metadata={"prune": False},
                )
            )
            return ArgoActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=app_name,
                status="failed",
                message=f"Argo CD {action} failed due to upstream error",
                details={"prune": False},
            )

        if not (200 <= response.status_code < 300):
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="gitops_argocd",
                    actor=actor,
                    action=f"argocd.{action}",
                    target=app_name,
                    risk=risk,
                    outcome="failed",
                    reason=f"Argo CD rejected {action} with HTTP {response.status_code}",
                    metadata={"prune": False, "upstream_status": response.status_code},
                )
            )
            return ArgoActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=app_name,
                status="failed",
                message=f"Argo CD returned HTTP {response.status_code} for {action}",
                details={"prune": False, "upstream_status": response.status_code},
            )

        success_text = (
            f"Argo CD sync submitted asynchronously for {app_name}"
            if action == "sync"
            else f"Argo CD {action} completed for {app_name}"
        )
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="gitops_argocd",
                actor=actor,
                action=f"argocd.{action}",
                target=app_name,
                risk=risk,
                outcome="succeeded",
                reason=success_text,
                metadata={"prune": False},
            )
        )
        return ArgoActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action,
            target=app_name,
            status="succeeded",
            message=success_text,
            details={"prune": False},
        )

    def _require_configured(self) -> None:
        if not self._settings.is_configured or self._client is None:
            raise ArgoCdServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Argo CD plugin is not configured",
            )

    def _enforce_write_policy(self, app_name: str, plugin: object) -> AuditRecorderProtocol:
        self._require_configured()
        if self._settings.read_only:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                "GitOps Argo CD plugin is in read-only mode",
            )
        if app_name not in self._allowed_apps:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is not in allowed_action_apps: {app_name}",
            )
        if app_name in self._cross_namespace_apps:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is outside configured app_namespace: {app_name}",
            )
        recorder = require_audit_recorder(plugin, self._settings.read_only)
        if recorder is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="audit_unavailable",
            )
        return recorder

    async def _verify_app_namespace(self, app_name: str) -> None:
        payload = await self._request_json(
            "GET",
            f"/api/v1/applications/{quote(app_name, safe='')}",
            params={"appNamespace": self._settings.app_namespace},
            not_found_detail=f"Argo CD application not found: {app_name}",
        )
        metadata = _as_dict(payload.get("metadata"))
        raw_ns = metadata.get("namespace")
        meta_ns = raw_ns.strip() if isinstance(raw_ns, str) else ""
        if meta_ns and meta_ns != self._settings.app_namespace:
            self._cross_namespace_apps.add(app_name)
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is outside configured app_namespace: {app_name}",
            )
        self._cross_namespace_apps.discard(app_name)

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        not_found_detail: str = "Argo CD resource not found",
    ) -> dict[str, Any]:
        assert self._client is not None
        try:
            response = await self._client.request(method, path, params=params)
        except httpx.HTTPError as exc:
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Argo CD upstream request failed ({type(exc).__name__})",
            ) from exc
        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise ArgoCdServiceError(status.HTTP_404_NOT_FOUND, not_found_detail)
        if not (200 <= response.status_code < 300):
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Argo CD returned upstream status {response.status_code}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                "Argo CD returned invalid JSON payload",
            ) from exc
        return _as_dict(data)
