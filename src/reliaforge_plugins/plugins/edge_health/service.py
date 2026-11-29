"""Service orchestration, bounded concurrent probing, and guarded actions."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TypeVar

from fastapi import HTTPException, status
from pydantic import BaseModel
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)

from .models import (
    DnsCheckResult,
    EdgeActionExecuteResponse,
    EdgeActionPreviewResponse,
    EdgeAttentionItem,
    EdgeHealthSnapshotResponse,
    EdgeHealthSummaryResponse,
    EndpointProbeResult,
    TlsCertResult,
)
from .probes import EdgeProbers, build_default_probers
from .settings import DnsCheckConfig, EdgeHealthSettings, EdgeTargetConfig, TlsDomainConfig

_T = TypeVar("_T")
_ModelT = TypeVar("_ModelT", bound=BaseModel)
_ACTION_TARGET = "edge_health:all"
_ACTION_ID = "probe_now"


def _coerce_model(model_cls: type[_ModelT], value: object) -> _ModelT:
    if isinstance(value, model_cls):
        return value
    if isinstance(value, BaseModel):
        return model_cls.model_validate(value.model_dump())
    return model_cls.model_validate(value)


class EdgeHealthServiceError(Exception):
    """Domain error mapped cleanly to HTTP errors by the router."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _build_target_issue(result: EndpointProbeResult) -> EdgeAttentionItem | None:
    if result.status == "down":
        return EdgeAttentionItem(
            id=result.id,
            kind=result.kind,
            target=result.target,
            severity="danger",
            detail=result.detail,
        )
    if result.status == "degraded":
        return EdgeAttentionItem(
            id=result.id,
            kind=result.kind,
            target=result.target,
            severity="warning",
            detail=result.detail,
        )
    return None


def _build_tls_issue(
    result: TlsCertResult,
    critical_days: int,
) -> EdgeAttentionItem | None:
    target = f"{result.host}:{result.port}"
    if result.status in {"expired", "error"}:
        return EdgeAttentionItem(
            id=result.id,
            kind="tls",
            target=target,
            severity="danger",
            detail=result.detail,
        )
    if result.status == "expiring_soon":
        severity = (
            "danger"
            if result.days_remaining is not None and result.days_remaining <= critical_days
            else "warning"
        )
        return EdgeAttentionItem(
            id=result.id,
            kind="tls",
            target=target,
            severity=severity,
            detail=result.detail,
        )
    return None


def _build_dns_issue(result: DnsCheckResult) -> EdgeAttentionItem | None:
    if result.status in {"mismatch", "error"}:
        return EdgeAttentionItem(
            id=result.id,
            kind="dns",
            target=result.hostname,
            severity="danger",
            detail=result.detail,
        )
    return None


class EdgeHealthService:
    """Service layer backing edge probing, capability queries, and manual refresh actions."""

    def __init__(self, settings: EdgeHealthSettings) -> None:
        self._settings = settings
        self._targets = settings.parsed_targets()
        self._tls_domains = settings.parsed_tls_domains()
        self._dns_checks = settings.parsed_dns_checks()
        self._critical_days_by_id = {cfg.id: cfg.critical_days for cfg in self._tls_domains}
        self._probers = build_default_probers(
            default_timeout_seconds=settings.default_timeout_seconds
        )
        self._semaphore = asyncio.Semaphore(settings.max_concurrency)
        self._probe_lock = asyncio.Lock()
        self._history: dict[str, deque[float]] = {}
        self._target_results: list[EndpointProbeResult] = []
        self._tls_results: list[TlsCertResult] = []
        self._dns_results: list[DnsCheckResult] = []
        self._last_probed_at: datetime | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._intents = IntentStore(ttl_seconds=60.0)

    @property
    def is_configured(self) -> bool:
        return self._settings.is_configured

    def set_probers(self, probers: EdgeProbers) -> None:
        """Replace probers (primarily for deterministic offline unit testing)."""

        self._probers = probers

    async def start(self) -> None:
        """Start the bounded background probing loop when targets are configured."""

        if not self._settings.is_configured:
            return
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """Cancel background polling, clear pending intents, and release prober resources."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        await self._probers.aclose()

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot with zero URLs or hostnames."""

        if not self._settings.is_configured:
            return PluginHealth(status=HealthStatus.DEGRADED, details={"configured": False})
        summary = self._build_summary()
        return PluginHealth(
            status=HealthStatus.HEALTHY,
            details={
                "configured": True,
                "probed": self._last_probed_at is not None,
                "targets_total": summary.targets_total,
                "certs_total": summary.certs_total,
                "dns_total": summary.dns_total,
                "issues": len(summary.issues),
            },
        )

    async def _poll_loop(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.probe_all_once()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def _run_bounded(self, fn: Callable[[], Awaitable[_T]]) -> _T:
        async with self._semaphore:
            return await fn()

    async def _probe_single_target(self, target: EdgeTargetConfig) -> EndpointProbeResult:
        try:
            if target.kind == "http":
                raw = await self._run_bounded(lambda: self._probers.http_probe(target))
            else:
                raw = await self._run_bounded(lambda: self._probers.tcp_probe(target))
            return _coerce_model(EndpointProbeResult, raw)
        except Exception as exc:
            endpoint = target.url or f"{target.host}:{target.port}"
            return EndpointProbeResult(
                id=target.id,
                name=target.name,
                kind=target.kind,
                target=endpoint,
                status="down",
                status_code=None,
                latency_ms=None,
                latency_history_ms=[],
                detail=f"Probe error ({type(exc).__name__})",
                checked_at=datetime.now(UTC),
            )

    async def _probe_single_tls(self, domain: TlsDomainConfig) -> TlsCertResult:
        try:
            raw = await self._run_bounded(lambda: self._probers.tls_probe(domain))
            return _coerce_model(TlsCertResult, raw)
        except Exception as exc:
            return TlsCertResult(
                id=domain.id,
                host=domain.host,
                port=domain.port,
                status="error",
                days_remaining=None,
                not_after=None,
                issuer="",
                subject="",
                sans=[],
                detail=f"TLS probe error ({type(exc).__name__})",
                checked_at=datetime.now(UTC),
            )

    async def _probe_single_dns(self, check: DnsCheckConfig) -> DnsCheckResult:
        try:
            raw = await self._run_bounded(lambda: self._probers.dns_probe(check))
            return _coerce_model(DnsCheckResult, raw)
        except Exception as exc:
            return DnsCheckResult(
                id=check.id,
                hostname=check.hostname,
                record_type=check.record_type,
                resolver=check.resolver or "system",
                status="error",
                expected_values=list(check.expected_values),
                resolved_values=[],
                latency_ms=None,
                detail=f"DNS probe error ({type(exc).__name__})",
                checked_at=datetime.now(UTC),
            )

    def _record_target_history(self, result: EndpointProbeResult) -> EndpointProbeResult:
        ring = self._history.setdefault(
            result.id,
            deque(maxlen=self._settings.history_size),
        )
        if result.latency_ms is not None:
            ring.append(round(result.latency_ms, 2))
        return result.model_copy(update={"latency_history_ms": list(ring)})

    async def probe_all_once(self) -> EdgeHealthSnapshotResponse:
        """Execute one bounded concurrent pass across endpoints, TLS domains, and DNS."""

        async with self._probe_lock:
            target_results, tls_results, dns_results = await asyncio.gather(
                asyncio.gather(*(self._probe_single_target(t) for t in self._targets)),
                asyncio.gather(*(self._probe_single_tls(d) for d in self._tls_domains)),
                asyncio.gather(*(self._probe_single_dns(c) for c in self._dns_checks)),
            )
            self._target_results = [self._record_target_history(res) for res in target_results]
            self._tls_results = list(tls_results)
            self._dns_results = list(dns_results)
            self._last_probed_at = datetime.now(UTC)
            return self._build_snapshot()

    def _build_summary(self) -> EdgeHealthSummaryResponse:
        if not self._settings.is_configured:
            return EdgeHealthSummaryResponse(
                configured=False,
                targets_total=0,
                targets_healthy=0,
                targets_degraded=0,
                targets_down=0,
                certs_total=0,
                certs_expiring_soon=0,
                certs_expired=0,
                dns_total=0,
                dns_failing=0,
                min_cert_days_remaining=None,
                issues=[],
            )
        issues: list[EdgeAttentionItem] = []
        for target_res in self._target_results:
            issue = _build_target_issue(target_res)
            if issue is not None:
                issues.append(issue)
        for tls_res in self._tls_results:
            critical_days = self._critical_days_by_id.get(tls_res.id, 7)
            issue = _build_tls_issue(tls_res, critical_days)
            if issue is not None:
                issues.append(issue)
        for dns_res in self._dns_results:
            issue = _build_dns_issue(dns_res)
            if issue is not None:
                issues.append(issue)

        days_values = [
            cert.days_remaining for cert in self._tls_results if cert.days_remaining is not None
        ]
        return EdgeHealthSummaryResponse(
            configured=True,
            targets_total=len(self._targets),
            targets_healthy=sum(1 for t in self._target_results if t.status == "healthy"),
            targets_degraded=sum(1 for t in self._target_results if t.status == "degraded"),
            targets_down=sum(1 for t in self._target_results if t.status == "down"),
            certs_total=len(self._tls_domains),
            certs_expiring_soon=sum(1 for c in self._tls_results if c.status == "expiring_soon"),
            certs_expired=sum(1 for c in self._tls_results if c.status == "expired"),
            dns_total=len(self._dns_checks),
            dns_failing=sum(1 for d in self._dns_results if d.status in {"mismatch", "error"}),
            min_cert_days_remaining=min(days_values) if days_values else None,
            issues=issues,
        )

    def _build_snapshot(self) -> EdgeHealthSnapshotResponse:
        return EdgeHealthSnapshotResponse(
            configured=self._settings.is_configured,
            last_probed_at=self._last_probed_at,
            summary=self._build_summary(),
            targets=list(self._target_results),
            tls_certs=list(self._tls_results),
            dns_checks=list(self._dns_results),
        )

    async def get_summary(self) -> EdgeHealthSummaryResponse:
        """Capability method (edge.health) returning the aggregated edge health summary."""

        if self._settings.is_configured and self._last_probed_at is None:
            await self.probe_all_once()
        return self._build_summary()

    async def probe_now(self) -> EdgeHealthSnapshotResponse:
        """Run an immediate probe pass when configured and return a fresh snapshot."""

        if not self._settings.is_configured:
            return self._build_snapshot()
        return await self.probe_all_once()

    async def get_snapshot(self, *, refresh: bool = False) -> EdgeHealthSnapshotResponse:
        """Return the latest full probe snapshot, running an initial or refresh pass if needed."""

        if refresh:
            return await self.probe_now()
        if self._settings.is_configured and self._last_probed_at is None:
            return await self.probe_all_once()
        return self._build_snapshot()

    def _require_operator_and_audit(
        self,
        *,
        role: str,
        plugin: object,
    ) -> AuditRecorderProtocol:
        if role not in {"operator", "admin"}:
            raise EdgeHealthServiceError(
                status.HTTP_403_FORBIDDEN,
                "Operator or admin role is required",
            )
        recorder = require_audit_recorder(plugin, read_only=False)
        if recorder is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="audit_unavailable",
            )
        return recorder

    def preview_probe_now(
        self,
        *,
        actor: str,
        role: str,
        plugin: object,
    ) -> EdgeActionPreviewResponse:
        """Validate RBAC and audit readiness, then issue a single-use probe_now intent."""

        self._require_operator_and_audit(role=role, plugin=plugin)
        warnings: list[str] = []
        if not self._settings.is_configured:
            warnings.append("No edge targets, TLS domains, or DNS checks are configured.")
        intent = self._intents.issue(
            actor=actor,
            plugin_id="edge_health",
            action_id=_ACTION_ID,
            target=_ACTION_TARGET,
            risk=RiskLevel.SAFE,
            payload={"action": _ACTION_ID},
        )
        return EdgeActionPreviewResponse(
            token=intent.token,
            action_id=_ACTION_ID,
            target=_ACTION_TARGET,
            risk=RiskLevel.SAFE,
            summary="Run an immediate edge health probe across all configured checks",
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_probe_now(
        self,
        *,
        token: str,
        actor: str,
        role: str,
        plugin: object,
    ) -> EdgeActionExecuteResponse:
        """Re-validate RBAC & audit, consume intent once, probe all targets, and audit."""

        recorder = self._require_operator_and_audit(role=role, plugin=plugin)
        try:
            self._intents.consume(
                token,
                actor=actor,
                plugin_id="edge_health",
                action_id=_ACTION_ID,
                target=_ACTION_TARGET,
                payload={"action": _ACTION_ID},
            )
        except IntentNotFoundError as exc:
            raise EdgeHealthServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise EdgeHealthServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise EdgeHealthServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        snapshot = await self.probe_all_once()
        summary = snapshot.summary
        message = (
            f"Probed {summary.targets_total} endpoint(s), "
            f"{summary.certs_total} TLS cert(s), {summary.dns_total} DNS check(s)"
        )
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="edge_health",
                actor=actor,
                action="edge_health.probe_now",
                target=_ACTION_TARGET,
                risk=RiskLevel.SAFE,
                outcome="succeeded",
                reason=message,
                metadata={
                    "targets_total": summary.targets_total,
                    "targets_healthy": summary.targets_healthy,
                    "certs_total": summary.certs_total,
                    "dns_total": summary.dns_total,
                    "issues_count": len(summary.issues),
                },
            )
        )
        return EdgeActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=_ACTION_ID,
            target=_ACTION_TARGET,
            status="succeeded",
            message=message,
            details={
                "targets_total": summary.targets_total,
                "certs_total": summary.certs_total,
                "dns_total": summary.dns_total,
                "issues_count": len(summary.issues),
            },
        )
