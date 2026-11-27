"""Resilient concurrent infrastructure aggregation with caller-owned Protocols."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
    AttentionItem,
    CatalogEntryView,
    CatalogItemConfig,
    InfraSnapshotResponse,
    KubernetesOverviewSummary,
    ProviderHealthSummary,
    RecentAuditItem,
    TopologyGuest,
    TopologyHost,
    TopologyK8sNodeDetail,
)
from .settings import InfraOverviewSettings

_T = TypeVar("_T")
_PVE_PRESSURE_WARN = 0.80
_PVE_PRESSURE_DANGER = 0.90
_RECENT_RESTART_WINDOW = timedelta(hours=24)
_DANGER_WAITING_REASONS = frozenset({"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"})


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
    guests_by_vmid: dict[int, TopologyGuest] = field(default_factory=dict)
    storages_by_host: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


@dataclass(frozen=True)
class _KubernetesResult:
    provider: ProviderHealthSummary
    summary: KubernetesOverviewSummary
    workloads: dict[tuple[str, str, str], dict[str, Any]]
    node_details: dict[str, TopologyK8sNodeDetail] = field(default_factory=dict)
    restarting_pods: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _AlertsResult:
    provider: ProviderHealthSummary
    alerts: AlertsOverviewSummary
    active_alerts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _ArgoResult:
    provider: ProviderHealthSummary
    argocd: ArgoCdOverviewSummary
    attention_apps: list[dict[str, Any]] = field(default_factory=list)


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


def _extract_count(mapping: Mapping[str, Any], primary: str, fallback: str) -> int:
    value = mapping.get(primary)
    if value is None:
        value = mapping.get(fallback)
    return int(value or 0)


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


def _optional_ratio(numerator: object, denominator: object) -> float | None:
    if numerator is None or denominator is None:
        return None
    try:
        num = float(numerator)  # type: ignore[arg-type]
        den = float(denominator)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if den <= 0:
        return None
    return round(num / den, 4)


def _extract_guest_ratios(guest: Mapping[str, Any]) -> tuple[float | None, float | None]:
    raw_cpu = guest.get("cpu_ratio")
    cpu_ratio = round(float(raw_cpu), 4) if isinstance(raw_cpu, (int, float)) else None
    raw_mem_ratio = guest.get("mem_ratio")
    if isinstance(raw_mem_ratio, (int, float)):
        mem_ratio: float | None = round(float(raw_mem_ratio), 4)
    else:
        mem_ratio = _optional_ratio(guest.get("mem_used_bytes"), guest.get("mem_total_bytes"))
    return cpu_ratio, mem_ratio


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
) -> tuple[dict[str, list[TopologyGuest]], dict[int, TopologyGuest]]:
    by_host: dict[str, list[TopologyGuest]] = {name: [] for name in host_names}
    by_vmid: dict[int, TopologyGuest] = {}
    default_host = host_names[0] if len(host_names) == 1 else ""

    if isinstance(raw_guests, BaseModel):
        raw_guests = raw_guests.model_dump()
    if isinstance(raw_guests, Mapping) and "guests" not in raw_guests:
        for node_name, items in raw_guests.items():
            if isinstance(items, list):
                for item in items:
                    _append_topology_guest(by_host, by_vmid, str(node_name), item, vmid_to_k8s)
        return by_host, by_vmid

    for item in _to_list(raw_guests, wrapper_key="guests"):
        guest_map = _to_mapping(item)
        host_name = str(guest_map.get("node") or default_host)
        if host_name:
            _append_topology_guest(by_host, by_vmid, host_name, guest_map, vmid_to_k8s)
    return by_host, by_vmid


def _append_topology_guest(
    by_host: dict[str, list[TopologyGuest]],
    by_vmid: dict[int, TopologyGuest],
    host_name: str,
    raw_guest: object,
    vmid_to_k8s: dict[int, str],
) -> None:
    guest = _to_mapping(raw_guest)
    if not guest:
        return
    vmid = int(guest.get("vmid", 0))
    cpu_ratio, mem_ratio = _extract_guest_ratios(guest)
    model = TopologyGuest(
        vmid=vmid,
        kind=str(guest.get("kind") or "qemu"),
        name=str(guest.get("name") or f"guest-{vmid}"),
        status=str(guest.get("status") or "unknown"),
        cpu_ratio=cpu_ratio,
        mem_ratio=mem_ratio,
        k8s_node=vmid_to_k8s.get(vmid),
    )
    by_host.setdefault(host_name, []).append(model)
    by_vmid[vmid] = model


def _count_proxmox_guests(
    overview: Mapping[str, Any],
    guests_by_vmid: Mapping[int, TopologyGuest],
) -> dict[str, int]:
    counts = _to_mapping(overview.get("counts"))
    if {"vms_running", "vms_total", "lxcs_running", "lxcs_total"} <= counts.keys():
        return {
            "vms_running": int(counts.get("vms_running") or 0),
            "vms_total": int(counts.get("vms_total") or 0),
            "lxcs_running": int(counts.get("lxcs_running") or 0),
            "lxcs_total": int(counts.get("lxcs_total") or 0),
        }
    vms_running = vms_total = lxcs_running = lxcs_total = 0
    for guest in guests_by_vmid.values():
        running = guest.status.lower() == "running"
        if guest.kind == "qemu":
            vms_total += 1
            vms_running += int(running)
        elif guest.kind == "lxc":
            lxcs_total += 1
            lxcs_running += int(running)
    return {
        "vms_running": vms_running,
        "vms_total": vms_total,
        "lxcs_running": lxcs_running,
        "lxcs_total": lxcs_total,
    }


def _attach_k8s_node_details(
    topology: list[TopologyHost],
    node_details: Mapping[str, TopologyK8sNodeDetail],
) -> list[TopologyHost]:
    if not node_details:
        return topology
    enriched_hosts: list[TopologyHost] = []
    for host in topology:
        enriched_guests = [
            guest.model_copy(update={"k8s_node_detail": node_details[guest.k8s_node]})
            if guest.k8s_node and guest.k8s_node in node_details
            else guest
            for guest in host.guests
        ]
        enriched_hosts.append(host.model_copy(update={"guests": enriched_guests}))
    return enriched_hosts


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


def _build_k8s_node_details(
    node_list: list[dict[str, Any]],
    pod_maps: list[dict[str, Any]] | None,
    cluster_pods_running: int,
    cluster_pods_total: int,
) -> dict[str, TopologyK8sNodeDetail]:
    pods_running_by_node: dict[str, int] = {}
    pods_total_by_node: dict[str, int] = {}
    if pod_maps is not None:
        for pod in pod_maps:
            node_name = str(pod.get("node_name") or "").strip()
            if not node_name:
                continue
            pods_total_by_node[node_name] = pods_total_by_node.get(node_name, 0) + 1
            if str(pod.get("phase") or "") == "Running":
                pods_running_by_node[node_name] = pods_running_by_node.get(node_name, 0) + 1

    details: dict[str, TopologyK8sNodeDetail] = {}
    single_node = len(node_list) == 1
    for node in node_list:
        name = str(node.get("name") or "").strip()
        if not name:
            continue
        if pod_maps is not None:
            running = pods_running_by_node.get(name, 0)
            total = pods_total_by_node.get(name, 0)
        elif single_node:
            running = cluster_pods_running
            total = cluster_pods_total
        else:
            running = 0
            total = 0
        details[name] = TopologyK8sNodeDetail(
            name=name,
            ready=bool(node.get("ready", False)),
            pods_running=running,
            pods_total=total,
            cpu_ratio=_optional_ratio(
                node.get("cpu_usage_cores"),
                node.get("cpu_capacity_cores"),
            ),
            mem_ratio=_optional_ratio(
                node.get("mem_usage_bytes"),
                node.get("mem_capacity_bytes"),
            ),
        )
    return details


def _catalog_entry_from_workload(
    item: CatalogItemConfig,
    matched: Mapping[str, Any],
) -> CatalogEntryView:
    raw_status = str(matched.get("status") or "unknown").lower()
    entry_status: Literal["healthy", "degraded", "stopped", "unknown"]
    if raw_status == "healthy":
        entry_status = "healthy"
    elif raw_status in {"degraded", "progressing"}:
        entry_status = "degraded"
    else:
        entry_status = "unknown"
    ready = int(matched.get("ready", 0))
    desired = int(matched.get("desired", 0))
    return CatalogEntryView(
        id=item.id,
        name=item.name,
        category=item.category,
        status=entry_status,
        summary=f"{ready}/{desired} Ready",
        workload_ref=item.workload_ref,
        proxmox_vmid=item.proxmox_vmid,
        links=list(item.links),
    )


def _catalog_entry_from_guest(
    item: CatalogItemConfig,
    guest: TopologyGuest,
) -> CatalogEntryView:
    guest_status = guest.status.lower()
    entry_status: Literal["healthy", "degraded", "stopped", "unknown"]
    if guest_status == "running":
        entry_status = "healthy"
    elif guest_status == "stopped":
        entry_status = "stopped"
    else:
        entry_status = "degraded"
    return CatalogEntryView(
        id=item.id,
        name=item.name,
        category=item.category,
        status=entry_status,
        summary=f"{guest.kind.upper()} {guest.vmid} · {guest.status}",
        workload_ref=item.workload_ref,
        proxmox_vmid=item.proxmox_vmid,
        links=list(item.links),
    )


def _resolve_catalog(
    items: tuple[CatalogItemConfig, ...],
    workloads: dict[tuple[str, str, str], dict[str, Any]],
    guests_by_vmid: Mapping[int, TopologyGuest],
) -> list[CatalogEntryView]:
    entries: list[CatalogEntryView] = []
    for item in items:
        matched_workload: dict[str, Any] | None = None
        if item.workload_ref:
            parts = [part.strip() for part in item.workload_ref.split("/", maxsplit=2)]
            if len(parts) == 3:
                matched_workload = workloads.get((parts[0].lower(), parts[1], parts[2]))
        if matched_workload is not None:
            entries.append(_catalog_entry_from_workload(item, matched_workload))
            continue
        if item.proxmox_vmid is not None and item.proxmox_vmid in guests_by_vmid:
            entries.append(_catalog_entry_from_guest(item, guests_by_vmid[item.proxmox_vmid]))
            continue
        entries.append(
            CatalogEntryView(
                id=item.id,
                name=item.name,
                category=item.category,
                status="unknown",
                summary=item.summary or "Workload unavailable",
                workload_ref=item.workload_ref,
                proxmox_vmid=item.proxmox_vmid,
                links=list(item.links),
            )
        )
    return entries


def _alert_attention_items(active_alerts: list[dict[str, Any]]) -> list[AttentionItem]:
    items: list[AttentionItem] = []
    for idx, alert in enumerate(active_alerts):
        if alert.get("is_meta") is True:
            continue
        alertname = str(alert.get("alertname") or "UnknownAlert")
        namespace = str(alert.get("namespace") or "").strip()
        raw_sev = str(alert.get("severity") or "warning").lower()
        severity: Literal["warning", "danger"] = (
            "danger" if raw_sev in {"critical", "danger", "error", "page"} else "warning"
        )
        fp = str(alert.get("fingerprint") or "").strip() or f"{alertname}-{idx}"
        target = f"{namespace}/{alertname}" if namespace else alertname
        items.append(
            AttentionItem(
                id=f"alert:{fp}",
                source="observability",
                severity=severity,
                kind="alert",
                target=target,
                count=None,
                detail=str(alert.get("summary") or raw_sev),
                route="/p/observability",
            )
        )
    return items


def _parse_rfc3339(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _is_recent_termination(last_terminated_at: object, *, now: datetime) -> bool:
    dt = _parse_rfc3339(last_terminated_at)
    return dt is not None and (now - dt) <= _RECENT_RESTART_WINDOW


def _classify_pod_attention(
    pod: Mapping[str, Any],
    *,
    now: datetime,
) -> tuple[Literal["warning", "danger"], str, int | None, str] | None:
    phase = str(pod.get("phase") or "Unknown")
    restarts = int(pod.get("restarts") or 0)
    waiting_raw = pod.get("waiting_reason")
    waiting_reason = str(waiting_raw).strip() if waiting_raw else ""
    if phase in {"Failed", "Unknown"} or waiting_reason in _DANGER_WAITING_REASONS:
        kind = "pod_restarts" if restarts > 0 else "pod_unhealthy"
        count = restarts if restarts > 0 else None
        detail = waiting_reason or phase
        return "danger", kind, count, detail
    if restarts > 0 and _is_recent_termination(pod.get("last_terminated_at"), now=now):
        return "warning", "pod_restarts", restarts, f"{restarts} restarts"
    return None


def _select_attention_pods(
    pod_maps: list[dict[str, Any]],
    *,
    now: datetime,
) -> tuple[list[dict[str, Any]], int]:
    recent_restarts_count = 0
    candidates: list[tuple[int, int, str, str, dict[str, Any]]] = []
    for pod in pod_maps:
        if int(pod.get("restarts") or 0) > 0 and _is_recent_termination(
            pod.get("last_terminated_at"),
            now=now,
        ):
            recent_restarts_count += 1
        classified = _classify_pod_attention(pod, now=now)
        if classified is None:
            continue
        sev, _, _, _ = classified
        candidates.append(
            (
                0 if sev == "danger" else 1,
                -int(pod.get("restarts") or 0),
                str(pod.get("namespace") or ""),
                str(pod.get("name") or ""),
                pod,
            )
        )
    candidates.sort(key=lambda entry: entry[:4])
    return [entry[4] for entry in candidates[:5]], recent_restarts_count


def _pod_attention_items(restarting_pods: list[dict[str, Any]]) -> list[AttentionItem]:
    now = datetime.now(UTC)
    items: list[AttentionItem] = []
    for pod in restarting_pods:
        ns = str(pod.get("namespace") or "default")
        name = str(pod.get("name") or "")
        if not name:
            continue
        classified = _classify_pod_attention(pod, now=now)
        if classified is None:
            continue
        severity, kind, count, detail = classified
        target = f"{ns}/{name}"
        items.append(
            AttentionItem(
                id=f"k8s-pod:{target}",
                source="kubernetes",
                severity=severity,
                kind=kind,
                target=target,
                count=count,
                detail=detail,
                route="/p/kubernetes",
            )
        )
    return items


def _argo_attention_items(attention_apps: list[dict[str, Any]]) -> list[AttentionItem]:
    items: list[AttentionItem] = []
    for app in attention_apps:
        name = str(app.get("name") or "").strip()
        if not name:
            continue
        sync_status = str(app.get("sync_status") or "Unknown")
        health_status = str(app.get("health_status") or "Unknown")
        out_of_sync_count = int(app.get("out_of_sync_count") or 0)
        severity: Literal["warning", "danger"] = (
            "danger" if health_status in {"Degraded", "Missing"} else "warning"
        )
        items.append(
            AttentionItem(
                id=f"argocd-app:{name}",
                source="gitops_argocd",
                severity=severity,
                kind="argocd_app",
                target=name,
                count=out_of_sync_count if out_of_sync_count > 0 else None,
                detail=f"{sync_status} / {health_status}",
                route="/p/gitops_argocd",
            )
        )
    return items


def _pve_attention_items(
    topology: list[TopologyHost],
    storages_by_host: Mapping[str, list[dict[str, Any]]],
) -> list[AttentionItem]:
    items: list[AttentionItem] = []
    for host in topology:
        if host.mem_ratio >= _PVE_PRESSURE_WARN:
            severity: Literal["warning", "danger"] = (
                "danger" if host.mem_ratio >= _PVE_PRESSURE_DANGER else "warning"
            )
            items.append(
                AttentionItem(
                    id=f"pve-mem:{host.host}",
                    source="proxmox",
                    severity=severity,
                    kind="node_memory",
                    target=host.host,
                    count=None,
                    detail=f"{round(host.mem_ratio * 100, 1)}% memory",
                    route="/p/proxmox",
                )
            )
        for pool in storages_by_host.get(host.host, []):
            storage_name = str(pool.get("storage") or "").strip()
            used_fraction = float(pool.get("used_fraction") or 0.0)
            total_bytes = int(pool.get("total_bytes") or 0)
            active = bool(pool.get("active", True))
            if not storage_name or not active or total_bytes <= 0:
                continue
            if used_fraction >= _PVE_PRESSURE_WARN:
                pool_severity: Literal["warning", "danger"] = (
                    "danger" if used_fraction >= _PVE_PRESSURE_DANGER else "warning"
                )
                target = f"{host.host}/{storage_name}"
                items.append(
                    AttentionItem(
                        id=f"pve-storage:{target}",
                        source="proxmox",
                        severity=pool_severity,
                        kind="storage_pool",
                        target=target,
                        count=None,
                        detail=f"{round(used_fraction * 100, 1)}% used",
                        route="/p/proxmox",
                    )
                )
    return items


def _build_attention_items(
    pve_res: _ProxmoxResult,
    k8s_res: _KubernetesResult,
    obs_res: _AlertsResult,
    argo_res: _ArgoResult,
) -> list[AttentionItem]:
    items = [
        *_alert_attention_items(obs_res.active_alerts),
        *_pod_attention_items(k8s_res.restarting_pods),
        *_argo_attention_items(argo_res.attention_apps),
        *_pve_attention_items(pve_res.topology, pve_res.storages_by_host),
    ]
    items.sort(key=lambda item: 0 if item.severity == "danger" else 1)
    return items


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
        topology = _attach_k8s_node_details(pve_res.topology, k8s_res.node_details)
        catalog = _resolve_catalog(self._catalog, k8s_res.workloads, pve_res.guests_by_vmid)
        attention_items = _build_attention_items(pve_res, k8s_res, obs_res, argo_res)
        return InfraSnapshotResponse(
            generated_at=datetime.now(UTC),
            providers=providers,
            attention_items=attention_items,
            topology=topology,
            kubernetes=k8s_res.summary,
            alerts=obs_res.alerts,
            argocd=argo_res.argocd,
            recent_audit=audit_res.recent_audit,
            catalog=catalog,
            platform_links=list(self._platform_links),
        )

    async def _fetch_proxmox_storages(
        self,
        provider: ProxmoxInventoryProtocol,
        host_names: list[str],
    ) -> dict[str, list[dict[str, Any]]]:
        get_storage = getattr(provider, "get_node_storage", None)
        if not callable(get_storage) or not host_names:
            return {}
        results = await asyncio.gather(
            *(get_storage(host) for host in host_names),
            return_exceptions=True,
        )
        storages_by_host: dict[str, list[dict[str, Any]]] = {}
        for host, res in zip(host_names, results, strict=True):
            if isinstance(res, BaseException):
                continue
            storages_by_host[host] = [
                _to_mapping(pool) for pool in _to_list(res, wrapper_key="storages")
            ]
        return storages_by_host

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
                overview = _to_mapping(overview_raw)
                if overview.get("configured") is False:
                    return _ProxmoxResult(
                        ProviderHealthSummary(
                            id="proxmox",
                            status="unavailable",
                            summary="Not configured",
                        ),
                        [],
                    )
                nodes_raw = overview.get("nodes")
                nodes = nodes_raw if isinstance(nodes_raw, list) else []
                host_names = [
                    str(_to_mapping(n).get("node") or "")
                    for n in nodes
                    if str(_to_mapping(n).get("node") or "")
                ]
                storages_by_host = await self._fetch_proxmox_storages(provider, host_names)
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

        guest_map, guests_by_vmid = _build_guest_map(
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
            mem_ratio = _optional_ratio(node.get("mem_used_bytes"), node.get("mem_total_bytes"))
            guests = guest_map.get(host_name, [])
            total_guests += len(guests)
            topology.append(
                TopologyHost(
                    host=host_name,
                    status=str(node.get("status") or "unknown"),
                    cpu_ratio=float(node.get("cpu_ratio") or 0.0),
                    mem_ratio=mem_ratio or 0.0,
                    guests=guests,
                )
            )
        guest_counts = _count_proxmox_guests(overview, guests_by_vmid)
        node_label = "node" if len(topology) == 1 else "nodes"
        guest_label = "guest" if total_guests == 1 else "guests"
        metrics = {
            "nodes": len(topology),
            "guests": total_guests,
            **guest_counts,
        }
        return _ProxmoxResult(
            ProviderHealthSummary(
                id="proxmox",
                status="healthy",
                summary=f"{len(topology)} {node_label}, {total_guests} {guest_label}",
                metrics=metrics,
            ),
            topology,
            guests_by_vmid=guests_by_vmid,
            storages_by_host=storages_by_host,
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
        list_pods_fn = getattr(provider, "list_pods", None)
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                if callable(list_pods_fn):
                    summary_raw, workloads_raw, pods_raw = await asyncio.gather(
                        provider.get_summary(),
                        provider.list_workloads(),
                        list_pods_fn(),
                    )
                else:
                    summary_raw, workloads_raw = await asyncio.gather(
                        provider.get_summary(),
                        provider.list_workloads(),
                    )
                    pods_raw = None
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
        pods_succeeded = int(counts.get("pods_succeeded") or 0)
        pods_failed = int(counts.get("pods_failed") or 0)
        pods_pending = int(counts.get("pods_pending") or 0)
        pods_unhealthy = int(counts.get("pods_unhealthy") or 0)
        warning_events = int(counts.get("warning_events") or 0)

        now = datetime.now(UTC)
        pod_maps = (
            [_to_mapping(p) for p in _to_list(pods_raw, wrapper_key="pods")]
            if pods_raw is not None
            else None
        )
        top_attention_pods, recent_restarts_count = _select_attention_pods(
            pod_maps or [],
            now=now,
        )

        node_details = _build_k8s_node_details(node_list, pod_maps, pods_running, pods_total)
        k8s_summary = KubernetesOverviewSummary(
            nodes_ready=nodes_ready,
            nodes_total=nodes_total,
            pods_running=pods_running,
            pods_total=pods_total,
            pods_succeeded=pods_succeeded,
            pods_failed=pods_failed,
            pods_pending=pods_pending,
            pods_unhealthy=pods_unhealthy,
            warning_events=warning_events,
            restarting_pods=recent_restarts_count,
        )
        metrics = {
            "nodes_ready": nodes_ready,
            "nodes_total": nodes_total,
            "pods_running": pods_running,
            "pods_total": pods_total,
            "pods_succeeded": pods_succeeded,
            "pods_failed": pods_failed,
            "pods_pending": pods_pending,
            "pods_unhealthy": pods_unhealthy,
            "warning_events": warning_events,
            "restarting_pods": recent_restarts_count,
        }
        return _KubernetesResult(
            ProviderHealthSummary(
                id="kubernetes",
                status="healthy",
                summary=f"{nodes_ready}/{nodes_total} nodes, {pods_running}/{pods_total} pods",
                metrics=metrics,
            ),
            k8s_summary,
            _index_workloads(workloads_raw),
            node_details=node_details,
            restarting_pods=top_attention_pods,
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
        summary_fn = getattr(provider, "get_alert_summary", None)
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                counts_raw = (
                    await summary_fn()
                    if callable(summary_fn)
                    else await provider.get_alert_counts()
                )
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
        firing = _extract_count(counts, "firing", "firing_count")
        silenced = _extract_count(counts, "silenced", "silenced_count")
        meta = _extract_count(counts, "meta", "meta_count")
        raw_active = counts.get("active_alerts")
        active_alerts = [_to_mapping(a) for a in raw_active] if isinstance(raw_active, list) else []
        return _AlertsResult(
            ProviderHealthSummary(
                id="observability",
                status="healthy",
                summary=f"{firing} firing, {silenced} silenced",
                metrics={"firing": firing, "silenced": silenced, "meta": meta},
            ),
            AlertsOverviewSummary(firing=firing, silenced=silenced, meta=meta),
            active_alerts=active_alerts,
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
        list_apps_fn = getattr(provider, "list_applications", None)
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                if callable(list_apps_fn):
                    raw_payload = await list_apps_fn()
                else:
                    raw_payload = await provider.get_summary()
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

        if raw_payload is None:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="unavailable",
                    summary="Not configured",
                ),
                ArgoCdOverviewSummary(),
            )
        payload = _to_mapping(raw_payload)
        if payload.get("configured") is False:
            return _ArgoResult(
                ProviderHealthSummary(
                    id="gitops_argocd",
                    status="unavailable",
                    summary="Not configured",
                ),
                ArgoCdOverviewSummary(),
            )
        if "applications" in payload and isinstance(payload["applications"], list):
            apps = [_to_mapping(app) for app in payload["applications"]]
            total = len(apps)
            synced = sum(1 for app in apps if str(app.get("sync_status") or "") == "Synced")
            healthy = sum(1 for app in apps if str(app.get("health_status") or "") == "Healthy")
            attention_apps = [
                app
                for app in apps
                if str(app.get("sync_status") or "") != "Synced"
                or str(app.get("health_status") or "") != "Healthy"
            ]
        else:
            total = int(payload.get("total") or 0)
            synced = int(payload.get("synced") or 0)
            healthy = int(payload.get("healthy") or 0)
            attention_apps = []

        out_of_sync = max(total - synced, 0)
        degraded = max(total - healthy, 0)
        metrics = {
            "synced": synced,
            "healthy": healthy,
            "total": total,
            "out_of_sync": out_of_sync,
            "degraded": degraded,
        }
        return _ArgoResult(
            ProviderHealthSummary(
                id="gitops_argocd",
                status="healthy",
                summary=f"{synced}/{total} synced, {healthy}/{total} healthy",
                metrics=metrics,
            ),
            ArgoCdOverviewSummary(
                total=total,
                synced=synced,
                healthy=healthy,
                out_of_sync=out_of_sync,
                degraded=degraded,
            ),
            attention_apps=attention_apps,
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
        summary_fn = getattr(provider, "get_summary", None)
        try:
            async with asyncio.timeout(self._settings.provider_timeout_seconds):
                if callable(summary_fn):
                    raw_entries, raw_summary = await asyncio.gather(
                        provider.query(limit=10, offset=0),
                        summary_fn(),
                    )
                else:
                    raw_entries = await provider.query(limit=10, offset=0)
                    raw_summary = None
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
        if raw_summary is not None:
            last_24h = _to_mapping(_to_mapping(raw_summary).get("last_24h"))
            entries_24h = int(last_24h.get("total") or 0)
            failed_24h = int(last_24h.get("failed") or 0)
        else:
            cutoff = datetime.now(UTC) - timedelta(hours=24)
            recent_24h = [item for item in recent if item.occurred_at >= cutoff]
            entries_24h = len(recent_24h)
            failed_24h = sum(1 for item in recent_24h if item.status == "failed")
        return _AuditResult(
            ProviderHealthSummary(
                id="ops_audit",
                status="healthy",
                summary=f"{len(recent)} recent entries",
                metrics={"entries_24h": entries_24h, "failed_24h": failed_24h},
            ),
            recent,
        )
