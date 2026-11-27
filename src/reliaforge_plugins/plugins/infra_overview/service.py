"""Resilient concurrent infrastructure aggregation with caller-owned Protocols."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel
from reliaforge.plugins.context import (
    PluginContext,
    RuntimeInterface,
    ServiceInterfaceError,
    UndeclaredDependencyError,
)
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared.audit import AuditEntryView, AuditOutcome, AuditRecorderProtocol

from .models import (
    AlertsOverviewSummary,
    ArgoCdOverviewSummary,
    CatalogEntryView,
    CatalogItemConfig,
    InfraSnapshotResponse,
    KubernetesOverviewSummary,
    ProviderHealthSummary,
    RecentAuditItem,
    TopologyGuest,
    TopologyHost,
)
from .settings import InfraOverviewSettings

_T = TypeVar("_T")


@runtime_checkable
class ProxmoxInventoryProtocol(Protocol):
    """Caller-owned interface for proxmox.inventory capability."""

    async def get_overview(self) -> Any: ...

    async def list_all_guests(self) -> Any: ...


@runtime_checkable
class KubernetesInventoryProtocol(Protocol):
    """Caller-owned interface for kubernetes.inventory capability."""

    async def get_summary(self) -> Any: ...

    async def list_workloads(self) -> Any: ...


@runtime_checkable
class ObservabilityAlertsProtocol(Protocol):
    """Caller-owned interface for observability.alerts capability."""

    async def get_alert_counts(self) -> Any: ...


@runtime_checkable
class ArgoCdApplicationsProtocol(Protocol):
    """Caller-owned interface for argocd.applications capability."""

    async def get_summary(self) -> Any: ...


@dataclass(frozen=True)
class _ProxmoxResult:
    provider: ProviderHealthSummary
    topology: list[TopologyHost]


@dataclass(frozen=True)
class _KubernetesResult:
    provider: ProviderHealthSummary
    summary: KubernetesOverviewSummary
    workloads: dict[tuple[str, str, str], dict[str, Any]]


@dataclass(frozen=True)
class _AlertsResult:
    provider: ProviderHealthSummary
    alerts: AlertsOverviewSummary


@dataclass(frozen=True)
class _ArgoResult:
    provider: ProviderHealthSummary
    argocd: ArgoCdOverviewSummary


@dataclass(frozen=True)
class _AuditResult:
    provider: ProviderHealthSummary
    recent_audit: list[RecentAuditItem]


def _to_mapping(obj: object) -> dict[str, Any]:
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, Mapping):
        return dict(obj)
    return {}


def _to_list(obj: object, *, wrapper_key: str) -> list[Any]:
    if isinstance(obj, BaseModel):
        obj = obj.model_dump()
    if isinstance(obj, Mapping):
        wrapped = obj.get(wrapper_key)
        if isinstance(wrapped, list):
            return wrapped
        return []
    if isinstance(obj, list):
        return obj
    return []


def _map_audit_status(outcome: AuditOutcome | str) -> Literal["succeeded", "failed", "blocked"]:
    if outcome == "failed":
        return "failed"
    if outcome == "denied":
        return "blocked"
    return "succeeded"


def _build_guest_map(
    raw_guests: object,
    *,
    host_names: list[str],
    vmid_to_k8s: dict[int, str],
) -> dict[str, list[TopologyGuest]]:
    by_host: dict[str, list[TopologyGuest]] = {name: [] for name in host_names}
    default_host = host_names[0] if len(host_names) == 1 else ""

    if isinstance(raw_guests, BaseModel):
        raw_guests = raw_guests.model_dump()
    if isinstance(raw_guests, Mapping) and "guests" not in raw_guests:
        for node_name, items in raw_guests.items():
            if isinstance(items, list):
                for item in items:
                    _append_topology_guest(by_host, str(node_name), item, vmid_to_k8s)
        return by_host

    for item in _to_list(raw_guests, wrapper_key="guests"):
        guest_map = _to_mapping(item)
        host_name = str(guest_map.get("node") or default_host)
        if host_name:
            _append_topology_guest(by_host, host_name, guest_map, vmid_to_k8s)
    return by_host


def _append_topology_guest(
    by_host: dict[str, list[TopologyGuest]],
    host_name: str,
    raw_guest: object,
    vmid_to_k8s: dict[int, str],
) -> None:
    guest = _to_mapping(raw_guest)
    if not guest:
        return
    vmid = int(guest.get("vmid", 0))
    by_host.setdefault(host_name, []).append(
        TopologyGuest(
            vmid=vmid,
            kind=str(guest.get("kind") or "qemu"),
            name=str(guest.get("name") or f"guest-{vmid}"),
            status=str(guest.get("status") or "unknown"),
            k8s_node=vmid_to_k8s.get(vmid),
        )
    )


def _index_workloads(raw_workloads: object) -> dict[tuple[str, str, str], dict[str, Any]]:
    indexed: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in _to_list(raw_workloads, wrapper_key="workloads"):
        workload = _to_mapping(item)
        kind = str(workload.get("kind") or "").strip().lower()
        namespace = str(workload.get("namespace") or "").strip()
        name = str(workload.get("name") or "").strip()
        if kind and namespace and name:
            indexed[(kind, namespace, name)] = workload
    return indexed


def _resolve_catalog(
    items: tuple[CatalogItemConfig, ...],
    workloads: dict[tuple[str, str, str], dict[str, Any]],
) -> list[CatalogEntryView]:
    entries: list[CatalogEntryView] = []
    for item in items:
        matched: dict[str, Any] | None = None
        if item.workload_ref:
            parts = [part.strip() for part in item.workload_ref.split("/", maxsplit=2)]
            if len(parts) == 3:
                matched = workloads.get((parts[0].lower(), parts[1], parts[2]))
        if matched is None:
            entries.append(
                CatalogEntryView(
                    id=item.id,
                    name=item.name,
                    category=item.category,
                    status="unknown",
                    summary=item.summary or "Workload unavailable",
                    workload_ref=item.workload_ref,
                    links=list(item.links),
                )
            )
            continue
        raw_status = str(matched.get("status") or "unknown").lower()
        entry_status: Literal["healthy", "degraded", "unknown"]
        if raw_status == "healthy":
            entry_status = "healthy"
        elif raw_status in {"degraded", "progressing"}:
            entry_status = "degraded"
        else:
            entry_status = "unknown"
        ready = int(matched.get("ready", 0))
        desired = int(matched.get("desired", 0))
        entries.append(
            CatalogEntryView(
                id=item.id,
                name=item.name,
                category=item.category,
                status=entry_status,
                summary=f"{ready}/{desired} Ready",
                workload_ref=item.workload_ref,
                links=list(item.links),
            )
        )
    return entries


class InfraOverviewService:
    """Concurrent read-only aggregator over optional ReliaForge provider capabilities."""

    def __init__(self, settings: InfraOverviewSettings, context: PluginContext) -> None:
        self._settings = settings
        self._context = context
        self._catalog = settings.parsed_catalog()
        self._vmid_to_k8s = {vmid: node for node, vmid in settings.parsed_node_vm_mapping().items()}
        self._platform_links = list(settings.parsed_platform_links())

    def health_snapshot(self) -> PluginHealth:
        """Return a synchronous, side-effect-free health snapshot with no URLs."""

        return PluginHealth(
            status=HealthStatus.HEALTHY,
            details={
                "catalog_entries": len(self._catalog),
                "platform_links": len(self._platform_links),
                "node_mappings": len(self._vmid_to_k8s),
            },
        )

    def _try_resolve(
        self,
        capability: str,
        interface: RuntimeInterface[_T],
    ) -> tuple[_T | None, bool]:
        try:
            service = self._context.try_get_service(capability, interface)
        except (ServiceInterfaceError, UndeclaredDependencyError, LookupError, TypeError):
            return None, True
        return service, False

    async def get_snapshot(self) -> InfraSnapshotResponse:
        """Aggregate all optional providers concurrently with strict timeout isolation."""

        pve_res, k8s_res, obs_res, argo_res, audit_res = await asyncio.gather(
            self._collect_proxmox(),
            self._collect_kubernetes(),
            self._collect_observability(),
            self._collect_argocd(),
            self._collect_audit(),
        )
        providers = [
            pve_res.provider,
            k8s_res.provider,
            obs_res.provider,
            argo_res.provider,
            audit_res.provider,
        ]
        catalog = _resolve_catalog(self._catalog, k8s_res.workloads)
        return InfraSnapshotResponse(
            generated_at=datetime.now(UTC),
            providers=providers,
            topology=pve_res.topology,
            kubernetes=k8s_res.summary,
            alerts=obs_res.alerts,
            argocd=argo_res.argocd,
            recent_audit=audit_res.recent_audit,
            catalog=catalog,
            platform_links=list(self._platform_links),
        )

    async def _collect_proxmox(self) -> _ProxmoxResult:
        provider, interface_err = self._try_resolve("proxmox.inventory", ProxmoxInventoryProtocol)
        if interface_err:
            return _ProxmoxResult(
                ProviderHealthSummary(id="proxmox", status="degraded", summary="Interface error"),
                [],
            )
        if provider is None:
            return _ProxmoxResult(
                ProviderHealthSummary(id="proxmox", status="unavailable", summary="Unavailable"),
                [],
            )
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                overview_raw, guests_raw = await asyncio.gather(
                    provider.get_overview(),
                    provider.list_all_guests(),
                )
        except TimeoutError:
            return _ProxmoxResult(
                ProviderHealthSummary(id="proxmox", status="degraded", summary="Timed out"),
                [],
            )
        except Exception:
            return _ProxmoxResult(
                ProviderHealthSummary(id="proxmox", status="degraded", summary="Provider error"),
                [],
            )

        overview = _to_mapping(overview_raw)
        if overview.get("configured") is False:
            return _ProxmoxResult(
                ProviderHealthSummary(id="proxmox", status="unavailable", summary="Not configured"),
                [],
            )
        nodes_raw = overview.get("nodes")
        nodes = nodes_raw if isinstance(nodes_raw, list) else []
        host_names = [str(_to_mapping(n).get("node") or "") for n in nodes if _to_mapping(n)]
        guest_map = _build_guest_map(
            guests_raw,
            host_names=host_names,
            vmid_to_k8s=self._vmid_to_k8s,
        )
        topology: list[TopologyHost] = []
        total_guests = 0
        for node_item in nodes:
            node = _to_mapping(node_item)
            host_name = str(node.get("node") or "")
            if not host_name:
                continue
            mem_used = float(node.get("mem_used_bytes") or 0)
            mem_total = float(node.get("mem_total_bytes") or 0)
            mem_ratio = round(mem_used / mem_total, 4) if mem_total > 0 else 0.0
            guests = guest_map.get(host_name, [])
            total_guests += len(guests)
            topology.append(
                TopologyHost(
                    host=host_name,
                    status=str(node.get("status") or "unknown"),
                    cpu_ratio=float(node.get("cpu_ratio") or 0.0),
                    mem_ratio=mem_ratio,
                    guests=guests,
                )
            )
        node_label = "node" if len(topology) == 1 else "nodes"
        guest_label = "guest" if total_guests == 1 else "guests"
        return _ProxmoxResult(
            ProviderHealthSummary(
                id="proxmox",
                status="healthy",
                summary=f"{len(topology)} {node_label}, {total_guests} {guest_label}",
            ),
            topology,
        )

    async def _collect_kubernetes(self) -> _KubernetesResult:
        provider, interface_err = self._try_resolve(
            "kubernetes.inventory",
            KubernetesInventoryProtocol,
        )
        empty_summary = KubernetesOverviewSummary()
        if interface_err:
            return _KubernetesResult(
                ProviderHealthSummary(
                    id="kubernetes",
                    status="degraded",
                    summary="Interface error",
                ),
                empty_summary,
                {},
            )
        if provider is None:
            return _KubernetesResult(
                ProviderHealthSummary(id="kubernetes", status="unavailable", summary="Unavailable"),
                empty_summary,
                {},
            )
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                summary_raw, workloads_raw = await asyncio.gather(
                    provider.get_summary(),
                    provider.list_workloads(),
                )
        except TimeoutError:
            return _KubernetesResult(
                ProviderHealthSummary(id="kubernetes", status="degraded", summary="Timed out"),
                empty_summary,
                {},
            )
        except Exception:
            return _KubernetesResult(
                ProviderHealthSummary(id="kubernetes", status="degraded", summary="Provider error"),
                empty_summary,
                {},
            )

        summary_map = _to_mapping(summary_raw)
        if summary_map.get("configured") is False:
            return _KubernetesResult(
                ProviderHealthSummary(
                    id="kubernetes",
                    status="unavailable",
                    summary="Not configured",
                ),
                empty_summary,
                {},
            )
        nodes = summary_map.get("nodes")
        node_list = [_to_mapping(n) for n in nodes] if isinstance(nodes, list) else []
        counts = _to_mapping(summary_map.get("counts"))
        nodes_ready = sum(1 for n in node_list if bool(n.get("ready", False)))
        nodes_total = len(node_list)
        pods_running = int(counts.get("pods_running") or 0)
        pods_total = int(counts.get("pods_total") or 0)
        warning_events = int(counts.get("warning_events") or 0)
        k8s_summary = KubernetesOverviewSummary(
            nodes_ready=nodes_ready,
            nodes_total=nodes_total,
            pods_running=pods_running,
            pods_total=pods_total,
            warning_events=warning_events,
        )
        return _KubernetesResult(
            ProviderHealthSummary(
                id="kubernetes",
                status="healthy",
                summary=f"{nodes_ready}/{nodes_total} nodes, {pods_running}/{pods_total} pods",
            ),
            k8s_summary,
            _index_workloads(workloads_raw),
        )

    async def _collect_observability(self) -> _AlertsResult:
        provider, interface_err = self._try_resolve(
            "observability.alerts",
            ObservabilityAlertsProtocol,
        )
        if interface_err:
            return _AlertsResult(
                ProviderHealthSummary(
                    id="observability",
                    status="degraded",
                    summary="Interface error",
                ),
                AlertsOverviewSummary(),
            )
        if provider is None:
            return _AlertsResult(
                ProviderHealthSummary(
                    id="observability",
                    status="unavailable",
                    summary="Unavailable",
                ),
                AlertsOverviewSummary(),
            )
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                counts_raw = await provider.get_alert_counts()
        except TimeoutError:
            return _AlertsResult(
                ProviderHealthSummary(id="observability", status="degraded", summary="Timed out"),
                AlertsOverviewSummary(),
            )
        except Exception:
            return _AlertsResult(
                ProviderHealthSummary(
                    id="observability",
                    status="degraded",
                    summary="Provider error",
                ),
                AlertsOverviewSummary(),
            )

        if counts_raw is None:
            return _AlertsResult(
                ProviderHealthSummary(
                    id="observability",
                    status="unavailable",
                    summary="Not configured",
                ),
                AlertsOverviewSummary(),
            )
        counts = _to_mapping(counts_raw)
        if counts.get("configured") is False:
            return _AlertsResult(
                ProviderHealthSummary(
                    id="observability",
                    status="unavailable",
                    summary="Not configured",
                ),
                AlertsOverviewSummary(),
            )
        firing = int(counts.get("firing") or 0)
        silenced = int(counts.get("silenced") or 0)
        return _AlertsResult(
            ProviderHealthSummary(
                id="observability",
                status="healthy",
                summary=f"{firing} firing, {silenced} silenced",
            ),
            AlertsOverviewSummary(firing=firing, silenced=silenced),
        )

    async def _collect_argocd(self) -> _ArgoResult:
        provider, interface_err = self._try_resolve(
            "argocd.applications",
            ArgoCdApplicationsProtocol,
        )
        if interface_err:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="degraded",
                    summary="Interface error",
                ),
                ArgoCdOverviewSummary(),
            )
        if provider is None:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="unavailable",
                    summary="Unavailable",
                ),
                ArgoCdOverviewSummary(),
            )
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                summary_raw = await provider.get_summary()
        except TimeoutError:
            return _ArgoResult(
                ProviderHealthSummary(id="gitops_argocd", status="degraded", summary="Timed out"),
                ArgoCdOverviewSummary(),
            )
        except Exception:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="degraded",
                    summary="Provider error",
                ),
                ArgoCdOverviewSummary(),
            )

        if summary_raw is None:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="unavailable",
                    summary="Not configured",
                ),
                ArgoCdOverviewSummary(),
            )
        summary = _to_mapping(summary_raw)
        if summary.get("configured") is False:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="unavailable",
                    summary="Not configured",
                ),
                ArgoCdOverviewSummary(),
            )
        total = int(summary.get("total") or 0)
        synced = int(summary.get("synced") or 0)
        healthy = int(summary.get("healthy") or 0)
        return _ArgoResult(
            ProviderHealthSummary(
                id="gitops_argocd",
                status="healthy",
                summary=f"{synced}/{total} synced, {healthy}/{total} healthy",
            ),
            ArgoCdOverviewSummary(total=total, synced=synced, healthy=healthy),
        )

    async def _collect_audit(self) -> _AuditResult:
        provider, interface_err = self._try_resolve("ops_audit.recorder", AuditRecorderProtocol)
        if interface_err:
            return _AuditResult(
                ProviderHealthSummary(
                    id="ops_audit",
                    status="degraded",
                    summary="Interface error",
                ),
                [],
            )
        if provider is None:
            return _AuditResult(
                ProviderHealthSummary(
                    id="ops_audit",
                    status="unavailable",
                    summary="Unavailable",
                ),
                [],
            )
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                raw_entries = await provider.query(limit=10, offset=0)
        except TimeoutError:
            return _AuditResult(
                ProviderHealthSummary(id="ops_audit", status="degraded", summary="Timed out"),
                [],
            )
        except Exception:
            return _AuditResult(
                ProviderHealthSummary(
                    id="ops_audit",
                    status="degraded",
                    summary="Provider error",
                ),
                [],
            )

        recent: list[RecentAuditItem] = []
        for entry in raw_entries:
            if isinstance(entry, AuditEntryView):
                recent.append(
                    RecentAuditItem(
                        id=entry.id,
                        occurred_at=entry.timestamp,
                        actor=entry.actor,
                        plugin_id=entry.plugin_id,
                        action_id=entry.action,
                        target=entry.target,
                        risk=entry.risk,
                        status=_map_audit_status(entry.outcome),
                        summary=entry.reason or f"{entry.action} {entry.target}",
                        metadata=dict(entry.metadata),
                    )
                )
        return _AuditResult(
            ProviderHealthSummary(
                id="ops_audit",
                status="healthy",
                summary=f"{len(recent)} recent entries",
            ),
            recent,
        )
