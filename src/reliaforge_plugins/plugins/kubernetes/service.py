"""Kubernetes inventory, manifest sanitization, log streaming, and guarded action service."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import enforce_minimum_role, require_audit_recorder
from reliaforge_plugins._shared.intents import IntentStore, RiskLevel
from reliaforge_plugins._shared.sse import format_sse_event

from .auth import KubeConfigError, load_kube_auth
from .client import (
    KubeAuditUnavailableError,
    KubeError,
    KubeNotConfiguredError,
    KubePolicyError,
    KubernetesClient,
    KubeUpstreamError,
    KubeValidationError,
)
from .diagnostics import (
    build_pod_diagnostics,
    event_sort_key,
    extract_pod_summary_diagnostics,
    extract_workload_match_labels,
    fetch_single_pod_log_lines,
    filter_pods_by_labels,
    resolve_loggable_workload_kind,
    resolve_pod_target_container,
    stream_multiplexed_pod_logs,
)
from .maintenance import (
    build_node_detail,
    classify_drain_pod,
    classify_pvc_shared_fs,
    fetch_pvc_usage_map,
)
from .models import (
    KubeActionExecuteResponse,
    KubeActionId,
    KubeActionPreviewRequest,
    KubeActionPreviewResponse,
    KubeAggregatedLogLine,
    KubeCertificateItem,
    KubeEventItem,
    KubeEventsResponse,
    KubeHealthSnapshot,
    KubeHttpRouteItem,
    KubeNamespaceItem,
    KubeNamespacesResponse,
    KubeNetworkResponse,
    KubeNodeDetail,
    KubeNodesResponse,
    KubeNodeSummary,
    KubePodDiagnosticsResponse,
    KubePodItem,
    KubePodLogsResponse,
    KubePodsResponse,
    KubePvcItem,
    KubeResourceManifestResponse,
    KubeServiceItem,
    KubeStorageResponse,
    KubeSummaryCounts,
    KubeSummaryResponse,
    KubeWorkloadItem,
    KubeWorkloadKind,
    KubeWorkloadLogsResponse,
    KubeWorkloadsResponse,
)
from .settings import KubernetesSettings

_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$")
_SECRET_LAST_APPLIED_ANNOTATION = "kubectl.kubernetes.io/last-applied-configuration"
_UNHEALTHY_WAITING_REASONS = frozenset({"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"})
_NODE_MAINTENANCE_ACTIONS = frozenset({"cordon", "uncordon", "drain"})

_RESOURCE_ENDPOINTS: dict[str, tuple[str, str]] = {
    "Deployment": ("/apis/apps/v1", "deployments"),
    "StatefulSet": ("/apis/apps/v1", "statefulsets"),
    "DaemonSet": ("/apis/apps/v1", "daemonsets"),
    "CronJob": ("/apis/batch/v1", "cronjobs"),
    "Job": ("/apis/batch/v1", "jobs"),
    "Pod": ("/api/v1", "pods"),
    "Service": ("/api/v1", "services"),
    "ConfigMap": ("/api/v1", "configmaps"),
    "PersistentVolumeClaim": ("/api/v1", "persistentvolumeclaims"),
    "HTTPRoute": ("/apis/gateway.networking.k8s.io/v1", "httproutes"),
    "Gateway": ("/apis/gateway.networking.k8s.io/v1", "gateways"),
    "Certificate": ("/apis/cert-manager.io/v1", "certificates"),
    "Secret": ("/api/v1", "secrets"),
}
_KIND_CANONICAL_BY_LOWER: dict[str, str] = {key.lower(): key for key in _RESOURCE_ENDPOINTS}
_ACTION_KIND_BY_LOWER: dict[str, str] = {**_KIND_CANONICAL_BY_LOWER, "node": "Node"}
_WORKLOAD_KINDS: tuple[KubeWorkloadKind, ...] = (
    "Deployment",
    "StatefulSet",
    "DaemonSet",
    "CronJob",
    "Job",
)
_WORKLOAD_KIND_BY_LOWER: dict[str, KubeWorkloadKind] = {
    kind.lower(): kind for kind in _WORKLOAD_KINDS
}
_MEMORY_UNITS: tuple[tuple[str, int], ...] = (
    ("Ki", 1024),
    ("Mi", 1024**2),
    ("Gi", 1024**3),
    ("Ti", 1024**4),
    ("Pi", 1024**5),
    ("Ei", 1024**6),
    ("k", 1000),
    ("K", 1000),
    ("M", 1000**2),
    ("G", 1000**3),
    ("T", 1000**4),
    ("P", 1000**5),
    ("E", 1000**6),
)


@dataclass(frozen=True)
class _PendingKubeAction:
    action_id: KubeActionId
    namespace: str
    kind: str
    name: str
    replicas: int | None
    target: str
    payload: dict[str, Any]
    expires_at: float


def _submap(obj: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    val = obj.get(key)
    return val if isinstance(val, Mapping) else {}


def _sublist(obj: Mapping[str, Any], key: str) -> list[Any]:
    val = obj.get(key)
    return val if isinstance(val, list) else []


def validate_k8s_segment(value: str, label: str) -> str:
    """Validate a Kubernetes namespace, resource name, pod, or container segment."""

    cleaned = value.strip()
    if _SEGMENT_PATTERN.fullmatch(cleaned) is None or ".." in cleaned:
        raise KubeValidationError(f"invalid Kubernetes {label}")
    return cleaned


def parse_cpu_cores(raw: object) -> float:
    """Parse a Kubernetes CPU quantity (cores, millicores, nanocores) into cores."""

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if not isinstance(raw, str):
        return 0.0
    text = raw.strip()
    if not text:
        return 0.0
    try:
        if text.endswith("n"):
            return float(text[:-1]) / 1_000_000_000.0
        if text.endswith("u"):
            return float(text[:-1]) / 1_000_000.0
        if text.endswith("m"):
            return float(text[:-1]) / 1000.0
        return float(text)
    except ValueError:
        return 0.0


def parse_memory_bytes(raw: object) -> int:
    """Parse a Kubernetes memory quantity into integer bytes."""

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw)
    if not isinstance(raw, str):
        return 0
    text = raw.strip()
    if not text:
        return 0
    for suffix, factor in _MEMORY_UNITS:
        if text.endswith(suffix):
            try:
                return int(float(text[: -len(suffix)]) * factor)
            except ValueError:
                return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _detect_gitops_app(metadata: Mapping[str, Any]) -> tuple[bool, str | None]:
    labels = _submap(metadata, "labels")
    instance = labels.get("argocd.argoproj.io/instance")
    if isinstance(instance, str) and instance.strip():
        return True, instance.strip()
    annotations = _submap(metadata, "annotations")
    tracking = annotations.get("argocd.argoproj.io/tracking-id")
    if isinstance(tracking, str) and tracking.strip():
        app_name = tracking.strip().split(":", 1)[0].strip()
        return True, app_name or None
    return False, None


def _extract_workload_images(kind: KubeWorkloadKind, raw: Mapping[str, Any]) -> list[str]:
    spec = _submap(raw, "spec")
    if kind == "CronJob":
        job_spec = _submap(_submap(spec, "jobTemplate"), "spec")
        template = _submap(job_spec, "template")
    else:
        template = _submap(spec, "template")
    containers = _sublist(_submap(template, "spec"), "containers")
    return [
        str(c["image"])
        for c in containers
        if isinstance(c, Mapping) and isinstance(c.get("image"), str)
    ]


def _workload_ready_desired_status(
    kind: KubeWorkloadKind,
    raw: Mapping[str, Any],
) -> tuple[int, int, Literal["healthy", "progressing", "degraded"]]:
    spec = _submap(raw, "spec")
    status_obj = _submap(raw, "status")

    if kind in {"Deployment", "StatefulSet"}:
        desired = int(spec.get("replicas", 1) or 0)
        ready = int(status_obj.get("readyReplicas", 0) or 0)
        if desired == 0 or ready >= desired:
            return ready, desired, "healthy"
        updated = int(status_obj.get("updatedReplicas", 0) or 0)
        state: Literal["healthy", "progressing", "degraded"] = (
            "progressing" if updated > ready else "degraded"
        )
        return ready, desired, state

    if kind == "DaemonSet":
        desired = int(status_obj.get("desiredNumberScheduled", 0) or 0)
        ready = int(status_obj.get("numberReady", 0) or 0)
        return ready, desired, "healthy" if ready >= desired else "degraded"

    if kind == "CronJob":
        active_count = len(_sublist(status_obj, "active"))
        suspended = bool(spec.get("suspend", False))
        return active_count, (1 if active_count else 0), ("progressing" if suspended else "healthy")

    desired = int(spec.get("completions", 1) or 1)
    succeeded = int(status_obj.get("succeeded", 0) or 0)
    failed = int(status_obj.get("failed", 0) or 0)
    if succeeded >= desired:
        return succeeded, desired, "healthy"
    if failed > 0:
        return succeeded, desired, "degraded"
    return succeeded, desired, "progressing"


def _workload_allowed_actions(
    settings: KubernetesSettings,
    kind: KubeWorkloadKind,
    namespace: str,
) -> list[str]:
    if settings.read_only or namespace not in settings.allowed_action_namespaces:
        return []
    if kind in {"Deployment", "StatefulSet"}:
        return ["rollout_restart", "scale"]
    if kind == "DaemonSet":
        return ["rollout_restart"]
    if kind == "CronJob":
        return ["trigger_cronjob"]
    return []


def sanitize_manifest(
    kind: str,
    raw_manifest: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Return a deep-copied, secret-sanitized manifest JSON and redacted field paths."""

    sanitized: dict[str, Any] = copy.deepcopy(dict(raw_manifest))
    redacted: list[str] = []

    metadata = sanitized.get("metadata")
    if isinstance(metadata, dict):
        if "managedFields" in metadata:
            del metadata["managedFields"]
            redacted.append("metadata.managedFields")
        if kind == "Secret":
            annotations = metadata.get("annotations")
            if isinstance(annotations, dict) and _SECRET_LAST_APPLIED_ANNOTATION in annotations:
                del annotations[_SECRET_LAST_APPLIED_ANNOTATION]
                redacted.append(f"metadata.annotations.{_SECRET_LAST_APPLIED_ANNOTATION}")

    if kind == "Secret":
        for secret_field in ("data", "stringData"):
            if secret_field in sanitized:
                del sanitized[secret_field]
                redacted.append(secret_field)

    return sanitized, redacted


def _count_pod_summary_states(pods: list[Mapping[str, Any]]) -> dict[str, int]:
    counts = {
        "pods_running": 0,
        "pods_succeeded": 0,
        "pods_failed": 0,
        "pods_pending": 0,
        "pods_unhealthy": 0,
    }
    for pod in pods:
        status_obj = _submap(pod, "status")
        phase = str(status_obj.get("phase") or "Unknown")
        _, _, _, waiting_reason, _, _, _ = extract_pod_summary_diagnostics(status_obj)
        if phase == "Running":
            counts["pods_running"] += 1
        elif phase == "Succeeded":
            counts["pods_succeeded"] += 1
        elif phase == "Failed":
            counts["pods_failed"] += 1
        elif phase == "Pending":
            counts["pods_pending"] += 1
        if phase not in {"Running", "Succeeded"} or waiting_reason in _UNHEALTHY_WAITING_REASONS:
            counts["pods_unhealthy"] += 1
    return counts


def _canonical_resource_kind(raw_kind: str) -> str:
    canonical = _KIND_CANONICAL_BY_LOWER.get(raw_kind.strip().lower())
    if canonical is None:
        raise KubeValidationError(f"resource kind is not in allowlist: {raw_kind}")
    return canonical


def _canonical_action_kind(raw_kind: str) -> str:
    canonical = _ACTION_KIND_BY_LOWER.get(raw_kind.strip().lower())
    if canonical is None:
        raise KubeValidationError(f"resource kind is not in allowlist: {raw_kind}")
    return canonical


def _node_roles_and_ip(raw: Mapping[str, Any]) -> tuple[list[str], str | None, str, float, int]:
    metadata = _submap(raw, "metadata")
    status_obj = _submap(raw, "status")
    labels = _submap(metadata, "labels")
    roles = sorted(
        key[len("node-role.kubernetes.io/") :]
        for key in labels
        if isinstance(key, str) and key.startswith("node-role.kubernetes.io/")
    )
    node_info = _submap(status_obj, "nodeInfo")
    internal_ip: str | None = None
    for addr in _sublist(status_obj, "addresses"):
        if isinstance(addr, Mapping) and addr.get("type") == "InternalIP":
            internal_ip = str(addr.get("address") or "") or None
            break
    capacity = _submap(status_obj, "capacity")
    return (
        roles,
        internal_ip,
        str(node_info.get("kubeletVersion") or ""),
        round(parse_cpu_cores(capacity.get("cpu")), 4),
        parse_memory_bytes(capacity.get("memory")),
    )


class KubernetesService:
    """Core Kubernetes operations service owning APIServer client, poller, and IntentStore."""

    def __init__(
        self,
        plugin: object,
        settings: KubernetesSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        target_id: str = "default",
    ) -> None:
        self._plugin = plugin
        self._settings = settings
        self._target_id = target_id
        auth = load_kube_auth(settings)
        self._client: KubernetesClient | None = (
            KubernetesClient(settings, auth, transport=transport) if auth is not None else None
        )
        self._intent_store = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, _PendingKubeAction] = {}
        self._snapshot = KubeHealthSnapshot(configured=self._client is not None)
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def target_id(self) -> str:
        return self._target_id

    @property
    def settings(self) -> KubernetesSettings:
        return self._settings

    @property
    def is_configured(self) -> bool:
        return self._client is not None

    @property
    def health_snapshot(self) -> KubeHealthSnapshot:
        return self._snapshot

    @property
    def client(self) -> KubernetesClient:
        if self._client is None:
            raise KubeNotConfiguredError("Kubernetes plugin is not configured")
        return self._client

    def start_polling(self) -> None:
        """Start background node health polling when cluster connectivity is configured."""

        if not self.is_configured or self._poll_task is not None:
            return
        self._poll_task = asyncio.create_task(
            self._poll_loop(),
            name=f"kubernetes-health-poller-{self._target_id}",
        )

    async def stop(self) -> None:
        """Cancel polling, clear intents, and close APIServer HTTP client."""

        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._intent_store.clear()
        self._pending_actions.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def refresh_health(self) -> KubeHealthSnapshot:
        """Poll cluster nodes once and update the side-effect-free health snapshot."""

        if self._client is None:
            self._snapshot = KubeHealthSnapshot(configured=False)
            return self._snapshot
        try:
            data = await self._client.request_json("GET", "/api/v1/nodes")
            node_items = self._items(data)
            ready_count = sum(1 for item in node_items if self._is_node_ready(item))
            self._snapshot = KubeHealthSnapshot(
                configured=True,
                nodes_ready=ready_count,
                nodes_total=len(node_items),
                last_poll_ok=True,
            )
        except (KubeError, KubeConfigError):
            self._snapshot = KubeHealthSnapshot(
                configured=True,
                nodes_ready=self._snapshot.nodes_ready,
                nodes_total=self._snapshot.nodes_total,
                last_poll_ok=False,
            )
        return self._snapshot

    async def _poll_loop(self) -> None:
        while True:
            await self.refresh_health()
            await asyncio.sleep(self._settings.poll_interval_seconds)

    @staticmethod
    def _is_node_ready(node_obj: Mapping[str, Any]) -> bool:
        conditions = _sublist(_submap(node_obj, "status"), "conditions")
        return any(
            isinstance(cond, Mapping)
            and cond.get("type") == "Ready"
            and cond.get("status") == "True"
            for cond in conditions
        )

    async def get_summary(self) -> KubeSummaryResponse:
        """Return cluster nodes, optional metrics usage, links, and counts."""

        links = self._settings.parsed_links()
        if self._client is None:
            return KubeSummaryResponse(
                cluster_name=self._settings.cluster_name,
                configured=False,
                read_only=self._settings.read_only,
                links=links,
                nodes=[],
                counts=KubeSummaryCounts(
                    namespaces=0,
                    pods_running=0,
                    pods_total=0,
                    deployments=0,
                    warning_events=0,
                ),
            )

        nodes_doc, ns_doc, pods_doc, deps_doc, events_doc, metrics_map = await asyncio.gather(
            self._client.request_json("GET", "/api/v1/nodes"),
            self._client.request_json("GET", "/api/v1/namespaces"),
            self._client.request_json("GET", "/api/v1/pods"),
            self._client.request_json("GET", "/apis/apps/v1/deployments"),
            self._client.request_json(
                "GET",
                "/api/v1/events",
                params={"fieldSelector": "type=Warning"},
            ),
            self._fetch_node_metrics_map(),
        )
        nodes = [self._build_node_summary(item, metrics_map) for item in self._items(nodes_doc)]
        pods = self._items(pods_doc)
        pod_counts = _count_pod_summary_states(pods)
        return KubeSummaryResponse(
            cluster_name=self._settings.cluster_name,
            configured=True,
            read_only=self._settings.read_only,
            links=links,
            nodes=sorted(nodes, key=lambda n: n.name),
            counts=KubeSummaryCounts(
                namespaces=len(self._items(ns_doc)),
                pods_running=pod_counts["pods_running"],
                pods_total=len(pods),
                pods_succeeded=pod_counts["pods_succeeded"],
                pods_failed=pod_counts["pods_failed"],
                pods_pending=pod_counts["pods_pending"],
                pods_unhealthy=pod_counts["pods_unhealthy"],
                deployments=len(self._items(deps_doc)),
                warning_events=len(self._items(events_doc)),
            ),
        )

    async def list_nodes(self) -> KubeNodesResponse:
        """List detailed cluster nodes including taints, conditions, pod counts, and actions."""

        nodes_doc, pods_doc, metrics_map = await asyncio.gather(
            self.client.request_json("GET", "/api/v1/nodes"),
            self.client.request_json("GET", "/api/v1/pods"),
            self._fetch_node_metrics_map(),
        )
        pod_counts: dict[str, int] = {}
        for pod in self._items(pods_doc):
            node_name = str(_submap(pod, "spec").get("nodeName") or "").strip()
            if node_name:
                pod_counts[node_name] = pod_counts.get(node_name, 0) + 1

        details: list[KubeNodeDetail] = []
        for item in self._items(nodes_doc):
            name = str(self._meta(item).get("name") or "")
            roles, internal_ip, version, cpu_cap, mem_cap = _node_roles_and_ip(item)
            usage = metrics_map.get(name)
            details.append(
                build_node_detail(
                    item,
                    ready=self._is_node_ready(item),
                    roles=roles,
                    internal_ip=internal_ip,
                    version=version,
                    cpu_usage_cores=usage[0] if usage is not None else None,
                    cpu_capacity_cores=cpu_cap,
                    mem_usage_bytes=usage[1] if usage is not None else None,
                    mem_capacity_bytes=mem_cap,
                    pod_count=pod_counts.get(name, 0),
                    read_only=self._settings.read_only,
                    allowed_nodes=self._settings.allowed_maintenance_nodes,
                )
            )
        details.sort(key=lambda n: n.name)
        return KubeNodesResponse(nodes=details)

    async def _fetch_node_metrics_map(self) -> dict[str, tuple[float, int]]:
        try:
            doc = await self.client.request_json("GET", "/apis/metrics.k8s.io/v1beta1/nodes")
        except KubeUpstreamError:
            return {}
        result: dict[str, tuple[float, int]] = {}
        for item in self._items(doc):
            name = str(self._meta(item).get("name") or "")
            usage = _submap(item, "usage")
            if name and usage:
                result[name] = (
                    round(parse_cpu_cores(usage.get("cpu")), 4),
                    parse_memory_bytes(usage.get("memory")),
                )
        return result

    def _build_node_summary(
        self,
        raw: Mapping[str, Any],
        metrics_map: Mapping[str, tuple[float, int]],
    ) -> KubeNodeSummary:
        name = str(self._meta(raw).get("name") or "")
        roles, internal_ip, version, cpu_cap, mem_cap = _node_roles_and_ip(raw)
        usage = metrics_map.get(name)
        return KubeNodeSummary(
            name=name,
            ready=self._is_node_ready(raw),
            version=version,
            roles=roles,
            internal_ip=internal_ip,
            cpu_usage_cores=usage[0] if usage is not None else None,
            cpu_capacity_cores=cpu_cap,
            mem_usage_bytes=usage[1] if usage is not None else None,
            mem_capacity_bytes=mem_cap,
        )

    async def list_namespaces(self) -> KubeNamespacesResponse:
        """List namespaces with pod counts and action eligibility."""

        ns_doc, pods_doc = await asyncio.gather(
            self.client.request_json("GET", "/api/v1/namespaces"),
            self.client.request_json("GET", "/api/v1/pods"),
        )
        pod_counts: dict[str, int] = {}
        for pod in self._items(pods_doc):
            ns = str(self._meta(pod).get("namespace") or "")
            if ns:
                pod_counts[ns] = pod_counts.get(ns, 0) + 1
        items: list[KubeNamespaceItem] = []
        for ns_obj in self._items(ns_doc):
            name = str(self._meta(ns_obj).get("name") or "")
            status_obj = _submap(ns_obj, "status")
            items.append(
                KubeNamespaceItem(
                    name=name,
                    phase=str(status_obj.get("phase") or "Active"),
                    pod_count=pod_counts.get(name, 0),
                    actions_allowed=(
                        not self._settings.read_only
                        and name in self._settings.allowed_action_namespaces
                    ),
                )
            )
        items.sort(key=lambda entry: entry.name)
        return KubeNamespacesResponse(namespaces=items)

    async def list_workloads(
        self,
        *,
        namespace: str | None = None,
        kind: str | None = None,
    ) -> KubeWorkloadsResponse:
        """List workloads across Deployment, StatefulSet, DaemonSet, CronJob, and Job."""

        if not self.is_configured:
            return KubeWorkloadsResponse(workloads=[])
        safe_ns = validate_k8s_segment(namespace, "namespace") if namespace else None
        selected_kinds = self._resolve_workload_kinds(kind)
        docs = await asyncio.gather(
            *(self._fetch_workload_kind(k, safe_ns) for k in selected_kinds),
        )
        workloads: list[KubeWorkloadItem] = []
        for k, doc in zip(selected_kinds, docs, strict=True):
            for raw in self._items(doc):
                workloads.append(self._build_workload_item(k, raw))
        workloads.sort(key=lambda w: (w.namespace, w.kind, w.name))
        return KubeWorkloadsResponse(workloads=workloads)

    @staticmethod
    def _resolve_workload_kinds(kind: str | None) -> tuple[KubeWorkloadKind, ...]:
        if not kind:
            return _WORKLOAD_KINDS
        canonical = _WORKLOAD_KIND_BY_LOWER.get(kind.strip().lower())
        if canonical is None:
            raise KubeValidationError(f"unsupported workload kind: {kind}")
        return (canonical,)

    async def _fetch_workload_kind(
        self,
        kind: KubeWorkloadKind,
        namespace: str | None,
    ) -> dict[str, Any]:
        api_prefix, plural = _RESOURCE_ENDPOINTS[kind]
        path = (
            f"{api_prefix}/namespaces/{namespace}/{plural}"
            if namespace
            else f"{api_prefix}/{plural}"
        )
        return await self.client.request_json("GET", path)

    def _build_workload_item(
        self,
        kind: KubeWorkloadKind,
        raw: Mapping[str, Any],
    ) -> KubeWorkloadItem:
        meta = self._meta(raw)
        namespace = str(meta.get("namespace") or "default")
        name = str(meta.get("name") or "")
        ready, desired, status_val = _workload_ready_desired_status(kind, raw)
        gitops_managed, gitops_app = _detect_gitops_app(meta)
        return KubeWorkloadItem(
            kind=kind,
            namespace=namespace,
            name=name,
            ready=ready,
            desired=desired,
            status=status_val,
            images=_extract_workload_images(kind, raw),
            gitops_managed=gitops_managed,
            gitops_app=gitops_app,
            allowed_actions=_workload_allowed_actions(self._settings, kind, namespace),
            created_at=str(meta.get("creationTimestamp") or ""),
        )

    async def list_pods(
        self,
        *,
        namespace: str | None = None,
        label_selector: str | None = None,
    ) -> KubePodsResponse:
        """List pods with readiness, restarts, diagnostics, exec, and delete eligibility."""

        safe_ns = validate_k8s_segment(namespace, "namespace") if namespace else None
        path = f"/api/v1/namespaces/{safe_ns}/pods" if safe_ns else "/api/v1/pods"
        params = {"labelSelector": label_selector} if label_selector else None
        doc = await self.client.request_json("GET", path, params=params)
        pods = [self._build_pod_item(raw) for raw in self._items(doc)]
        pods.sort(key=lambda p: (p.namespace, p.name))
        return KubePodsResponse(pods=pods)

    def _build_pod_item(self, raw: Mapping[str, Any]) -> KubePodItem:
        meta = self._meta(raw)
        namespace = str(meta.get("namespace") or "default")
        spec = _submap(raw, "spec")
        status_obj = _submap(raw, "status")
        containers = [
            str(c["name"])
            for c in _sublist(spec, "containers")
            if isinstance(c, Mapping) and "name" in c
        ]
        (
            ready_count,
            restarts,
            last_terminated_at,
            waiting_reason,
            last_exit_code,
            last_termination_reason,
            has_previous_logs,
        ) = extract_pod_summary_diagnostics(status_obj)
        return KubePodItem(
            namespace=namespace,
            name=str(meta.get("name") or ""),
            phase=str(status_obj.get("phase") or "Unknown"),
            ready=f"{ready_count}/{len(containers)}",
            restarts=restarts,
            last_terminated_at=last_terminated_at,
            last_exit_code=last_exit_code,
            last_termination_reason=last_termination_reason,
            has_previous_logs=has_previous_logs,
            waiting_reason=waiting_reason,
            node_name=str(spec["nodeName"]) if spec.get("nodeName") else None,
            pod_ip=str(status_obj["podIP"]) if status_obj.get("podIP") else None,
            containers=containers,
            exec_allowed=(
                self._settings.enable_exec and namespace in self._settings.exec_allowed_namespaces
            ),
            delete_allowed=(
                not self._settings.read_only
                and namespace in self._settings.allowed_action_namespaces
            ),
            created_at=str(meta.get("creationTimestamp") or ""),
        )

    async def get_pod_diagnostics(
        self,
        *,
        namespace: str,
        pod: str,
    ) -> KubePodDiagnosticsResponse:
        """Inspect container crash state, last termination info, and probe/warning events."""

        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_pod = validate_k8s_segment(pod, "pod")
        pod_doc, pod_events = await asyncio.gather(
            self.client.request_json("GET", f"/api/v1/namespaces/{safe_ns}/pods/{safe_pod}"),
            self._fetch_pod_events(safe_ns, safe_pod),
        )
        return build_pod_diagnostics(
            namespace=safe_ns,
            pod=safe_pod,
            pod_doc=pod_doc,
            pod_events=pod_events,
        )

    async def _fetch_pod_events(self, namespace: str, pod: str) -> list[KubeEventItem]:
        params = {"fieldSelector": f"involvedObject.kind=Pod,involvedObject.name={pod}"}
        try:
            doc = await self.client.request_json(
                "GET",
                f"/api/v1/namespaces/{namespace}/events",
                params=params,
            )
        except KubeUpstreamError as exc:
            if exc.status_code != 404:
                raise
            doc = await self.client.request_json("GET", "/api/v1/events", params=params)
        target_ref = f"Pod/{pod}"
        events: list[KubeEventItem] = []
        for raw in self._items(doc):
            item = self._build_event_item(raw)
            if item.involved_object == target_ref and item.namespace in {namespace, ""}:
                events.append(item)
        return events

    async def get_network(self, *, namespace: str | None = None) -> KubeNetworkResponse:
        """List Services plus Gateway API HTTPRoutes and cert-manager Certificates."""

        safe_ns = validate_k8s_segment(namespace, "namespace") if namespace else None
        svc_path = f"/api/v1/namespaces/{safe_ns}/services" if safe_ns else "/api/v1/services"
        route_path = (
            f"/apis/gateway.networking.k8s.io/v1/namespaces/{safe_ns}/httproutes"
            if safe_ns
            else "/apis/gateway.networking.k8s.io/v1/httproutes"
        )
        cert_path = (
            f"/apis/cert-manager.io/v1/namespaces/{safe_ns}/certificates"
            if safe_ns
            else "/apis/cert-manager.io/v1/certificates"
        )

        svc_doc, route_result, cert_result = await asyncio.gather(
            self.client.request_json("GET", svc_path),
            self._optional_list(route_path),
            self._optional_list(cert_path),
        )
        gateway_available, route_doc = route_result
        cert_available, cert_doc = cert_result
        return KubeNetworkResponse(
            gateway_api_available=gateway_available,
            cert_manager_available=cert_available,
            services=[self._build_service_item(item) for item in self._items(svc_doc)],
            http_routes=[self._build_httproute_item(item) for item in self._items(route_doc)],
            certificates=[self._build_certificate_item(item) for item in self._items(cert_doc)],
        )

    async def _optional_list(self, path: str) -> tuple[bool, dict[str, Any]]:
        try:
            return True, await self.client.request_json("GET", path)
        except KubeUpstreamError as exc:
            if exc.status_code in {403, 404}:
                return False, {"items": []}
            raise

    def _build_service_item(self, raw: Mapping[str, Any]) -> KubeServiceItem:
        meta = self._meta(raw)
        spec = _submap(raw, "spec")
        ports: list[str] = []
        for entry in _sublist(spec, "ports"):
            if isinstance(entry, Mapping) and entry.get("port") is not None:
                proto = str(entry.get("protocol") or "TCP")
                ports.append(f"{entry['port']}/{proto}")
        cluster_ip = str(spec["clusterIP"]) if spec.get("clusterIP") else None
        return KubeServiceItem(
            namespace=str(meta.get("namespace") or "default"),
            name=str(meta.get("name") or ""),
            type=str(spec.get("type") or "ClusterIP"),
            cluster_ip=cluster_ip,
            ports=ports,
        )

    @staticmethod
    def _extract_httproute_backend_refs(spec: Mapping[str, Any]) -> list[str]:
        backend_refs: list[str] = []
        seen: set[str] = set()
        for rule in _sublist(spec, "rules"):
            if not isinstance(rule, Mapping):
                continue
            for ref in _sublist(rule, "backendRefs"):
                if not isinstance(ref, Mapping):
                    continue
                raw_name = ref.get("name")
                if isinstance(raw_name, str):
                    cleaned = raw_name.strip()
                    if cleaned and cleaned not in seen:
                        seen.add(cleaned)
                        backend_refs.append(cleaned)
        return backend_refs

    def _build_httproute_item(self, raw: Mapping[str, Any]) -> KubeHttpRouteItem:
        meta = self._meta(raw)
        ns = str(meta.get("namespace") or "default")
        spec = _submap(raw, "spec")
        status_obj = _submap(raw, "status")
        hostnames = [str(h) for h in _sublist(spec, "hostnames")]
        gateways = [
            f"{ref.get('namespace') or ns!s}/{ref['name']}"
            for ref in _sublist(spec, "parentRefs")
            if isinstance(ref, Mapping) and ref.get("name")
        ]
        accepted = any(
            isinstance(c, Mapping) and c.get("type") == "Accepted" and c.get("status") == "True"
            for parent in _sublist(status_obj, "parents")
            if isinstance(parent, Mapping)
            for c in _sublist(parent, "conditions")
        )
        return KubeHttpRouteItem(
            namespace=ns,
            name=str(meta.get("name") or ""),
            hostnames=hostnames,
            gateways=gateways,
            accepted=accepted,
            backend_refs=self._extract_httproute_backend_refs(spec),
        )

    def _build_certificate_item(self, raw: Mapping[str, Any]) -> KubeCertificateItem:
        meta = self._meta(raw)
        status_obj = _submap(raw, "status")
        ready = any(
            isinstance(c, Mapping) and c.get("type") == "Ready" and c.get("status") == "True"
            for c in _sublist(status_obj, "conditions")
        )
        not_after = str(status_obj["notAfter"]) if status_obj.get("notAfter") else None
        return KubeCertificateItem(
            namespace=str(meta.get("namespace") or "default"),
            name=str(meta.get("name") or ""),
            ready=ready,
            not_after=not_after,
        )

    async def get_storage(self, *, namespace: str | None = None) -> KubeStorageResponse:
        """List PersistentVolumeClaims enriched with best-effort kubelet volume usage."""

        safe_ns = validate_k8s_segment(namespace, "namespace") if namespace else None
        path = (
            f"/api/v1/namespaces/{safe_ns}/persistentvolumeclaims"
            if safe_ns
            else "/api/v1/persistentvolumeclaims"
        )
        doc, usage_map = await asyncio.gather(
            self.client.request_json("GET", path),
            fetch_pvc_usage_map(self.client),
        )
        pvcs: list[KubePvcItem] = []
        for raw in self._items(doc):
            pvcs.append(self._build_pvc_item(raw, usage_map))
        return KubeStorageResponse(pvcs=pvcs)

    def _build_pvc_item(
        self,
        raw: Mapping[str, Any],
        usage_map: Mapping[tuple[str, str], tuple[int | None, int | None]],
    ) -> KubePvcItem:
        meta = self._meta(raw)
        ns = str(meta.get("namespace") or "default")
        name = str(meta.get("name") or "")
        spec = _submap(raw, "spec")
        status_obj = _submap(raw, "status")
        cap = _submap(status_obj, "capacity")
        reqs = _submap(_submap(spec, "resources"), "requests")
        capacity_val: str | None = None
        if cap.get("storage"):
            capacity_val = str(cap["storage"])
        elif reqs.get("storage"):
            capacity_val = str(reqs["storage"])

        storage_class = str(spec["storageClassName"]) if spec.get("storageClassName") else None
        parsed_req = parse_memory_bytes(capacity_val) if capacity_val else 0
        requested_bytes: int | None = parsed_req if parsed_req > 0 else None

        cap_bytes: int | None = None
        used_bytes: int | None = None
        used_percent: float | None = None
        shared_fs = False
        fs_capacity_bytes: int | None = None
        stats = usage_map.get((ns, name))
        if stats is not None:
            raw_cap_bytes, used_bytes = stats
            cap_bytes = raw_cap_bytes
            if cap_bytes is None and used_bytes is not None and requested_bytes is not None:
                cap_bytes = requested_bytes
            if cap_bytes and cap_bytes > 0 and used_bytes is not None:
                used_percent = round((used_bytes / cap_bytes) * 100.0, 2)
            shared_fs, fs_capacity_bytes = classify_pvc_shared_fs(
                requested_bytes=requested_bytes,
                cap_bytes=raw_cap_bytes,
                storage_class=storage_class,
            )

        return KubePvcItem(
            namespace=ns,
            name=name,
            phase=str(status_obj.get("phase") or "Pending"),
            capacity=capacity_val,
            storage_class=storage_class,
            capacity_bytes=cap_bytes,
            used_bytes=used_bytes,
            used_percent=used_percent,
            shared_fs=shared_fs,
            requested_bytes=requested_bytes,
            fs_capacity_bytes=fs_capacity_bytes,
        )

    async def list_events(
        self,
        *,
        namespace: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> KubeEventsResponse:
        """List Kubernetes events filtered by namespace and type, sorted newest-first."""

        safe_ns = validate_k8s_segment(namespace, "namespace") if namespace else None
        if event_type and event_type not in {"Normal", "Warning"}:
            raise KubeValidationError("event type must be Normal or Warning")
        path = f"/api/v1/namespaces/{safe_ns}/events" if safe_ns else "/api/v1/events"
        params: dict[str, Any] | None = (
            {"fieldSelector": f"type={event_type}"} if event_type else None
        )
        fell_back = False
        try:
            doc = await self.client.request_json("GET", path, params=params)
        except KubeUpstreamError as exc:
            if safe_ns is None or exc.status_code != 404:
                raise
            doc = await self.client.request_json("GET", "/api/v1/events", params=params)
            fell_back = True
        events = [self._build_event_item(raw) for raw in self._items(doc)]
        if fell_back and safe_ns is not None:
            events = [ev for ev in events if ev.namespace in {safe_ns, ""}]
        events.sort(key=event_sort_key, reverse=True)
        return KubeEventsResponse(events=events[:limit])

    def _build_event_item(self, raw: Mapping[str, Any]) -> KubeEventItem:
        meta = self._meta(raw)
        involved = _submap(raw, "involvedObject")
        i_kind = str(involved.get("kind") or "Object")
        i_name = str(involved.get("name") or "")
        involved_str = f"{i_kind}/{i_name}" if i_name else (i_kind if involved else "Unknown")
        series = _submap(raw, "series")
        count_val = raw.get("count") if raw.get("count") is not None else series.get("count")
        last_seen = (
            raw.get("lastTimestamp")
            or series.get("lastObservedTime")
            or raw.get("eventTime")
            or meta.get("creationTimestamp")
            or ""
        )
        return KubeEventItem(
            namespace=str(meta.get("namespace") or "default"),
            type=str(raw.get("type") or "Normal"),
            reason=str(raw.get("reason") or ""),
            involved_object=involved_str,
            message=str(raw.get("message") or ""),
            count=int(count_val or 1),
            last_seen=str(last_seen),
        )

    async def get_resource_manifest(
        self,
        *,
        kind: str,
        namespace: str,
        name: str,
    ) -> KubeResourceManifestResponse:
        """Fetch an allowlisted resource manifest and redact Secret material & managedFields."""

        canonical_kind = _canonical_resource_kind(kind)
        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_name = validate_k8s_segment(name, "resource name")
        api_prefix, plural = _RESOURCE_ENDPOINTS[canonical_kind]
        raw_manifest = await self.client.request_json(
            "GET",
            f"{api_prefix}/namespaces/{safe_ns}/{plural}/{safe_name}",
        )
        sanitized, redacted = sanitize_manifest(canonical_kind, raw_manifest)
        return KubeResourceManifestResponse(
            kind=canonical_kind,
            namespace=safe_ns,
            name=safe_name,
            redacted_fields=redacted,
            manifest=sanitized,
        )

    async def get_pod_logs(
        self,
        *,
        namespace: str,
        pod: str,
        container: str | None = None,
        tail_lines: int = 200,
        previous: bool = False,
    ) -> KubePodLogsResponse:
        """Fetch bounded historical pod log lines."""

        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_pod = validate_k8s_segment(pod, "pod")
        safe_container = validate_k8s_segment(container, "container") if container else None
        resolved_container = safe_container or await self._resolve_default_container(
            safe_ns,
            safe_pod,
        )
        params: dict[str, Any] = {
            "tailLines": tail_lines,
            "previous": "true" if previous else "false",
        }
        if resolved_container:
            params["container"] = resolved_container
        text = await self.client.get_text(
            f"/api/v1/namespaces/{safe_ns}/pods/{safe_pod}/log",
            params=params,
            headers={"Accept": "text/plain, */*"},
        )
        return KubePodLogsResponse(
            namespace=safe_ns,
            pod=safe_pod,
            container=resolved_container,
            lines=text.splitlines(),
        )

    async def stream_pod_logs(
        self,
        *,
        namespace: str,
        pod: str,
        container: str | None = None,
        tail_lines: int = 200,
        previous: bool = False,
    ) -> AsyncIterator[str]:
        """Yield formatted SSE events from a follow=true Kubernetes pod log stream."""

        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_pod = validate_k8s_segment(pod, "pod")
        safe_container = validate_k8s_segment(container, "container") if container else None
        resolved_container = safe_container or await self._resolve_default_container(
            safe_ns,
            safe_pod,
        )
        params: dict[str, Any] = {
            "follow": "true",
            "tailLines": tail_lines,
            "previous": "true" if previous else "false",
        }
        if resolved_container:
            params["container"] = resolved_container

        try:
            async with self.client.stream_lines(
                f"/api/v1/namespaces/{safe_ns}/pods/{safe_pod}/log",
                params=params,
                headers={"Accept": "text/plain, */*"},
            ) as resp:
                async for line in resp.aiter_lines():
                    yield format_sse_event(json.dumps({"line": line}), event="log")
            yield format_sse_event("{}", event="end")
        except (KubeError, httpx.HTTPError) as exc:
            reason = (
                str(exc) if isinstance(exc, KubeError) else f"stream error ({type(exc).__name__})"
            )
            yield format_sse_event(json.dumps({"reason": reason}), event="error")

    async def resolve_workload_pod_targets(
        self,
        *,
        kind: str,
        namespace: str,
        name: str,
        max_pods: int = 8,
        container: str | None = None,
    ) -> tuple[str, str, str, list[tuple[str, str]]]:
        """Resolve canonical kind, validated segments, and matching pod/container targets."""

        canonical_kind, path_template = resolve_loggable_workload_kind(kind)
        safe_ns = validate_k8s_segment(namespace, "namespace")
        safe_name = validate_k8s_segment(name, "workload name")
        safe_container = validate_k8s_segment(container, "container") if container else None

        workload_doc = await self.client.request_json(
            "GET",
            path_template.format(ns=safe_ns, name=safe_name),
        )
        match_labels = extract_workload_match_labels(canonical_kind, workload_doc)
        if not match_labels:
            return canonical_kind, safe_ns, safe_name, []

        label_selector = ",".join(f"{k}={v}" for k, v in sorted(match_labels.items()))
        pods_doc = await self.client.request_json(
            "GET",
            f"/api/v1/namespaces/{safe_ns}/pods",
            params={"labelSelector": label_selector},
        )
        matched_pods = filter_pods_by_labels(self._items(pods_doc), match_labels)
        matched_pods.sort(key=lambda p: str(self._meta(p).get("name") or ""))
        pod_targets: list[tuple[str, str]] = []
        for pod_doc in matched_pods[:max_pods]:
            pod_name = str(self._meta(pod_doc).get("name") or "").strip()
            if not pod_name:
                continue
            resolved_container = resolve_pod_target_container(pod_doc, safe_container)
            pod_targets.append((pod_name, resolved_container))
        return canonical_kind, safe_ns, safe_name, pod_targets

    async def get_workload_logs(
        self,
        *,
        kind: str,
        namespace: str,
        name: str,
        tail_lines: int = 100,
        max_pods: int = 8,
        container: str | None = None,
        previous: bool = False,
    ) -> KubeWorkloadLogsResponse:
        """Aggregate recent log lines concurrently across matching workload pods."""

        canonical_kind, safe_ns, safe_name, pod_targets = await self.resolve_workload_pod_targets(
            kind=kind,
            namespace=namespace,
            name=name,
            max_pods=max_pods,
            container=container,
        )
        if not pod_targets:
            return KubeWorkloadLogsResponse(
                kind=canonical_kind,
                namespace=safe_ns,
                name=safe_name,
                pods=[],
                lines=[],
            )
        per_pod_lines = await asyncio.gather(
            *(
                fetch_single_pod_log_lines(
                    self.client,
                    namespace=safe_ns,
                    pod_name=pod_name,
                    container_name=container_name,
                    tail_lines=tail_lines,
                    previous=previous,
                )
                for pod_name, container_name in pod_targets
            )
        )
        merged: list[KubeAggregatedLogLine] = [
            entry for pod_lines in per_pod_lines for entry in pod_lines
        ]
        return KubeWorkloadLogsResponse(
            kind=canonical_kind,
            namespace=safe_ns,
            name=safe_name,
            pods=[pod_name for pod_name, _ in pod_targets],
            lines=merged,
        )

    def stream_workload_logs(
        self,
        *,
        namespace: str,
        pod_targets: list[tuple[str, str]],
        tail_lines: int = 100,
        previous: bool = False,
    ) -> AsyncIterator[str]:
        """Return an async SSE iterator multiplexing concurrent pod log streams."""

        return stream_multiplexed_pod_logs(
            self.client,
            namespace=namespace,
            pod_targets=pod_targets,
            tail_lines=tail_lines,
            previous=previous,
        )

    async def _resolve_default_container(self, namespace: str, pod: str) -> str:
        try:
            pod_doc = await self.client.request_json(
                "GET",
                f"/api/v1/namespaces/{namespace}/pods/{pod}",
            )
        except KubeUpstreamError:
            return ""
        containers = _sublist(_submap(pod_doc, "spec"), "containers")
        if containers and isinstance(containers[0], Mapping):
            name = containers[0].get("name")
            if isinstance(name, str):
                return name
        return ""

    async def preview_action(
        self,
        *,
        actor: str,
        req: KubeActionPreviewRequest,
        principal: object | None = None,
    ) -> KubeActionPreviewResponse:
        """Validate RBAC and allowlist policy, check GitOps metadata, and issue intent."""

        canonical_kind = _canonical_action_kind(req.kind)
        if principal is not None:
            enforce_minimum_role(principal, "admin" if req.action == "drain" else "operator")

        if canonical_kind == "Node":
            return await self._preview_node_action(actor=actor, req=req)

        if req.action in _NODE_MAINTENANCE_ACTIONS:
            raise KubeValidationError(f"{req.action} requires kind Node")

        safe_ns = validate_k8s_segment(req.namespace, "namespace")
        safe_name = validate_k8s_segment(req.name, "resource name")
        target = f"{canonical_kind}/{safe_ns}/{safe_name}"
        if len(target) > 256:
            raise KubeValidationError("audit target exceeds maximum length of 256 characters")

        self._ensure_configured_and_writable()
        recorder = self._require_recorder()
        await self._enforce_namespace_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=req.action,
            target=target,
            namespace=safe_ns,
        )
        risk = self._validate_action_shape(req.action, canonical_kind, req.replicas)
        warnings = await self._check_argocd_warnings(canonical_kind, safe_ns, safe_name)
        return self._issue_pending_action(
            actor=actor,
            action=req.action,
            namespace=safe_ns,
            kind=canonical_kind,
            name=safe_name,
            replicas=req.replicas,
            target=target,
            risk=risk,
            warnings=warnings,
        )

    async def _preview_node_action(
        self,
        *,
        actor: str,
        req: KubeActionPreviewRequest,
    ) -> KubeActionPreviewResponse:
        if req.action not in _NODE_MAINTENANCE_ACTIONS:
            raise KubeValidationError(f"{req.action} is not supported on kind Node")
        safe_name = validate_k8s_segment(req.name, "node name")
        target = f"Node/{safe_name}"
        if len(target) > 256:
            raise KubeValidationError("audit target exceeds maximum length of 256 characters")

        self._ensure_configured_and_writable()
        recorder = self._require_recorder()
        await self._enforce_node_allowlist(
            recorder=recorder,
            actor=actor,
            action_id=req.action,
            target=target,
            node_name=safe_name,
        )
        risk = RiskLevel.SENSITIVE if req.action == "drain" else RiskLevel.REVERSIBLE
        warnings = (
            ["Draining cordons the node and evicts all non-DaemonSet, non-mirror pods."]
            if req.action == "drain"
            else []
        )
        return self._issue_pending_action(
            actor=actor,
            action=req.action,
            namespace="",
            kind="Node",
            name=safe_name,
            replicas=None,
            target=target,
            risk=risk,
            warnings=warnings,
        )

    def _issue_pending_action(
        self,
        *,
        actor: str,
        action: KubeActionId,
        namespace: str,
        kind: str,
        name: str,
        replicas: int | None,
        target: str,
        risk: RiskLevel,
        warnings: list[str],
    ) -> KubeActionPreviewResponse:
        payload: dict[str, Any] = {
            "action": action,
            "namespace": namespace,
            "kind": kind,
            "name": name,
            "replicas": replicas,
            "target_id": self._target_id,
        }
        self._prune_pending_actions()
        intent = self._intent_store.issue(
            actor=actor,
            plugin_id="kubernetes",
            action_id=action,
            target=target,
            risk=risk,
            payload=payload,
        )
        self._pending_actions[intent.token] = _PendingKubeAction(
            action_id=action,
            namespace=namespace,
            kind=kind,
            name=name,
            replicas=replicas,
            target=target,
            payload=payload,
            expires_at=intent.expires_at,
        )
        return KubeActionPreviewResponse(
            token=intent.token,
            action_id=action,
            target=target,
            risk=risk,
            summary=self._describe_action(action, target, replicas),
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    async def execute_action(
        self,
        *,
        actor: str,
        token: str,
        principal: object | None = None,
    ) -> KubeActionExecuteResponse:
        """Consume intent, re-verify RBAC & allowlist policy, execute K8s mutation, and audit."""

        peeked = self._pending_actions.get(token)
        if peeked is not None and principal is not None:
            enforce_minimum_role(
                principal,
                "admin" if peeked.action_id == "drain" else "operator",
            )
        self._ensure_configured_and_writable()
        recorder = self._require_recorder()

        pending = self._pending_actions.pop(token, None)
        if pending is None:
            self._intent_store.consume(
                token,
                actor=actor,
                plugin_id="kubernetes",
                action_id="unknown",
                target="unknown",
                payload=None,
            )
            raise AssertionError("unreachable")

        intent = self._intent_store.consume(
            token,
            actor=actor,
            plugin_id="kubernetes",
            action_id=pending.action_id,
            target=pending.target,
            payload=pending.payload,
        )
        if pending.kind == "Node":
            await self._enforce_node_allowlist(
                recorder=recorder,
                actor=actor,
                action_id=intent.action_id,
                target=pending.target,
                node_name=pending.name,
            )
        else:
            await self._enforce_namespace_allowlist(
                recorder=recorder,
                actor=actor,
                action_id=intent.action_id,
                target=pending.target,
                namespace=pending.namespace,
            )

        audit_meta: dict[str, Any] = {
            "namespace": pending.namespace,
            "kind": pending.kind,
            "target_id": self._target_id,
        }
        try:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="kubernetes",
                    actor=actor,
                    action=intent.action_id,
                    target=pending.target,
                    risk=intent.risk,
                    outcome="started",
                    reason=f"Starting {intent.action_id} on {pending.target}",
                    metadata=audit_meta,
                )
            )
        except Exception as exc:
            raise KubeAuditUnavailableError("audit_unavailable") from exc

        try:
            details = await self._dispatch_k8s_mutation(pending)
        except KubeError as exc:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="kubernetes",
                    actor=actor,
                    action=intent.action_id,
                    target=pending.target,
                    risk=intent.risk,
                    outcome="failed",
                    reason=str(exc),
                    metadata=audit_meta,
                )
            )
            raise

        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor=actor,
                action=intent.action_id,
                target=pending.target,
                risk=intent.risk,
                outcome="succeeded",
                reason=f"Executed {intent.action_id} on {pending.target}",
                metadata=audit_meta,
            )
        )
        return KubeActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=intent.action_id,
            target=pending.target,
            status="succeeded",
            message=f"{intent.action_id} succeeded on {pending.target}",
            details=details,
        )

    async def _dispatch_k8s_mutation(self, pending: _PendingKubeAction) -> dict[str, Any]:
        if pending.kind == "Node":
            return await self._dispatch_node_mutation(pending)

        api_prefix, plural = _RESOURCE_ENDPOINTS[pending.kind]
        ns = pending.namespace
        name = pending.name

        if pending.action_id == "rollout_restart":
            now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            await self.client.request_json(
                "PATCH",
                f"{api_prefix}/namespaces/{ns}/{plural}/{name}",
                headers={"Content-Type": "application/strategic-merge-patch+json"},
                json_body={
                    "spec": {
                        "template": {
                            "metadata": {
                                "annotations": {"kubectl.kubernetes.io/restartedAt": now_iso}
                            }
                        }
                    }
                },
            )
            return {"restarted_at": now_iso}

        if pending.action_id == "scale":
            assert pending.replicas is not None
            await self.client.request_json(
                "PATCH",
                f"{api_prefix}/namespaces/{ns}/{plural}/{name}/scale",
                headers={"Content-Type": "application/merge-patch+json"},
                json_body={"spec": {"replicas": pending.replicas}},
            )
            return {"replicas": pending.replicas}

        if pending.action_id == "delete_pod":
            await self.client.request_json("DELETE", f"/api/v1/namespaces/{ns}/pods/{name}")
            return {"deleted": True}

        return await self._trigger_cronjob_mutation(ns, name)

    async def _trigger_cronjob_mutation(self, ns: str, name: str) -> dict[str, Any]:
        cronjob = await self.client.request_json(
            "GET",
            f"/apis/batch/v1/namespaces/{ns}/cronjobs/{name}",
        )
        job_template = _submap(_submap(cronjob, "spec"), "jobTemplate")
        template_meta = _submap(job_template, "metadata")
        template_labels = {str(k): str(v) for k, v in _submap(template_meta, "labels").items()}
        template_annotations = {
            str(k): str(v) for k, v in _submap(template_meta, "annotations").items()
        }
        template_annotations["cronjob.kubernetes.io/instantiate"] = "manual"
        job_metadata: dict[str, Any] = {
            "generateName": f"{name}-manual-",
            "namespace": ns,
            "annotations": template_annotations,
        }
        if template_labels:
            job_metadata["labels"] = template_labels
        job_spec = _submap(job_template, "spec")
        created = await self.client.request_json(
            "POST",
            f"/apis/batch/v1/namespaces/{ns}/jobs",
            json_body={
                "apiVersion": "batch/v1",
                "kind": "Job",
                "metadata": job_metadata,
                "spec": dict(job_spec),
            },
        )
        job_name = str(self._meta(created).get("name") or "")
        return {"job_name": job_name}

    async def _dispatch_node_mutation(self, pending: _PendingKubeAction) -> dict[str, Any]:
        node_name = pending.name
        if pending.action_id == "cordon":
            await self.client.request_json(
                "PATCH",
                f"/api/v1/nodes/{node_name}",
                headers={"Content-Type": "application/merge-patch+json"},
                json_body={"spec": {"unschedulable": True}},
            )
            return {"unschedulable": True}

        if pending.action_id == "uncordon":
            await self.client.request_json(
                "PATCH",
                f"/api/v1/nodes/{node_name}",
                headers={"Content-Type": "application/merge-patch+json"},
                json_body={"spec": {"unschedulable": False}},
            )
            return {"unschedulable": False}

        await self.client.request_json(
            "PATCH",
            f"/api/v1/nodes/{node_name}",
            headers={"Content-Type": "application/merge-patch+json"},
            json_body={"spec": {"unschedulable": True}},
        )
        pods_doc = await self.client.request_json(
            "GET",
            "/api/v1/pods",
            params={"fieldSelector": f"spec.nodeName={node_name}"},
        )
        evicted: list[str] = []
        skipped: list[str] = []
        for pod in self._items(pods_doc):
            spec_node = str(_submap(pod, "spec").get("nodeName") or "").strip()
            if spec_node and spec_node != node_name:
                continue
            evictable, pod_ns, pod_name, _ = classify_drain_pod(pod)
            if not pod_name:
                continue
            pod_ref = f"{pod_ns}/{pod_name}"
            if not evictable:
                skipped.append(pod_ref)
                continue
            await self.client.request_json(
                "POST",
                f"/api/v1/namespaces/{pod_ns}/pods/{pod_name}/eviction",
                json_body={
                    "apiVersion": "policy/v1",
                    "kind": "Eviction",
                    "metadata": {"name": pod_name, "namespace": pod_ns},
                },
            )
            evicted.append(pod_ref)
        return {"cordoned": True, "evicted": evicted, "skipped": skipped}

    async def _check_argocd_warnings(
        self,
        kind: str,
        namespace: str,
        name: str,
    ) -> list[str]:
        api_prefix, plural = _RESOURCE_ENDPOINTS[kind]
        doc = await self.client.request_json(
            "GET",
            f"{api_prefix}/namespaces/{namespace}/{plural}/{name}",
        )
        managed, app_name = _detect_gitops_app(self._meta(doc))
        if not managed:
            return []
        app_label = app_name or "unknown"
        return [
            f"gitops_self_heal_warning: Managed by Argo CD ({app_label}); "
            "manual changes may be reverted by self-heal."
        ]

    @staticmethod
    def _validate_action_shape(
        action: KubeActionId,
        kind: str,
        replicas: int | None,
    ) -> RiskLevel:
        if action == "rollout_restart":
            if kind not in {"Deployment", "StatefulSet", "DaemonSet"}:
                raise KubeValidationError(
                    "rollout_restart requires Deployment, StatefulSet, or DaemonSet"
                )
            return RiskLevel.REVERSIBLE
        if action == "scale":
            if kind not in {"Deployment", "StatefulSet"} or replicas is None:
                raise KubeValidationError("scale requires Deployment/StatefulSet and replicas")
            return RiskLevel.SENSITIVE if replicas == 0 else RiskLevel.REVERSIBLE
        if action == "delete_pod":
            if kind != "Pod":
                raise KubeValidationError("delete_pod requires kind Pod")
            return RiskLevel.SENSITIVE
        if kind != "CronJob":
            raise KubeValidationError("trigger_cronjob requires kind CronJob")
        return RiskLevel.REVERSIBLE

    @staticmethod
    def _describe_action(action: KubeActionId, target: str, replicas: int | None) -> str:
        if action == "scale":
            return f"Scale {target} to {replicas} replicas"
        return f"{action} on {target}"

    def _ensure_configured_and_writable(self) -> None:
        if not self.is_configured:
            raise KubeNotConfiguredError("Kubernetes plugin is not configured")
        if self._settings.read_only:
            raise KubePolicyError("Kubernetes plugin is in read-only mode")

    def _require_recorder(self) -> AuditRecorderProtocol:
        recorder = require_audit_recorder(self._plugin, self._settings.read_only)
        assert recorder is not None
        return recorder

    async def _enforce_namespace_allowlist(
        self,
        *,
        recorder: AuditRecorderProtocol,
        actor: str,
        action_id: str,
        target: str,
        namespace: str,
    ) -> None:
        if namespace in self._settings.allowed_action_namespaces:
            return
        await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor=actor,
                action=action_id,
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=f"Namespace {namespace} is not in allowed_action_namespaces",
                metadata={"namespace": namespace, "target_id": self._target_id},
            )
        )
        raise KubePolicyError(f"Namespace {namespace} is not in allowed_action_namespaces")

    async def _enforce_node_allowlist(
        self,
        *,
        recorder: AuditRecorderProtocol,
        actor: str,
        action_id: str,
        target: str,
        node_name: str,
    ) -> None:
        if node_name in self._settings.allowed_maintenance_nodes:
            return
        await recorder.record(
            AuditRecordInput(
                plugin_id="kubernetes",
                actor=actor,
                action=action_id,
                target=target,
                risk=RiskLevel.SENSITIVE,
                outcome="denied",
                reason=f"Node {node_name} is not in allowed_maintenance_nodes",
                metadata={"node": node_name, "target_id": self._target_id},
            )
        )
        raise KubePolicyError(f"Node {node_name} is not in allowed_maintenance_nodes")

    def _prune_pending_actions(self) -> None:
        expired = [
            key
            for key, item in self._pending_actions.items()
            if item.expires_at <= self._intent_store._clock()
        ]
        for key in expired:
            del self._pending_actions[key]

    @staticmethod
    def _items(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        raw = doc.get("items")
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, Mapping)]

    @staticmethod
    def _meta(obj: Mapping[str, Any]) -> Mapping[str, Any]:
        return _submap(obj, "metadata")


class KubernetesInventoryCapability:
    """Read-only capability facade exposed as kubernetes.inventory."""

    def __init__(self, service: KubernetesService) -> None:
        self._service = service

    async def get_summary(self) -> KubeSummaryResponse:
        return await self._service.get_summary()

    async def list_workloads(
        self,
        *,
        namespace: str | None = None,
        kind: str | None = None,
    ) -> list[KubeWorkloadItem]:
        response = await self._service.list_workloads(namespace=namespace, kind=kind)
        return response.workloads

    async def list_pods(
        self,
        *,
        namespace: str | None = None,
        label_selector: str | None = None,
    ) -> list[KubePodItem]:
        if not self._service.is_configured:
            return []
        response = await self._service.list_pods(
            namespace=namespace,
            label_selector=label_selector,
        )
        return response.pods

    async def list_events(
        self,
        namespace: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[KubeEventItem]:
        if not self._service.is_configured:
            return []
        response = await self._service.list_events(
            namespace=namespace,
            event_type=event_type,
            limit=limit,
        )
        return response.events

    async def get_pod_diagnostics(
        self,
        namespace: str,
        pod: str,
    ) -> KubePodDiagnosticsResponse | None:
        if not self._service.is_configured:
            return None
        return await self._service.get_pod_diagnostics(namespace=namespace, pod=pod)

    async def get_network(self, *, namespace: str | None = None) -> KubeNetworkResponse | None:
        if not self._service.is_configured:
            return None
        return await self._service.get_network(namespace=namespace)


class KubernetesLogsCapability:
    """Read-only capability facade exposed as kubernetes.logs."""

    def __init__(self, service: KubernetesService) -> None:
        self._service = service

    async def get_pod_logs(
        self,
        *,
        namespace: str,
        pod: str,
        container: str | None = None,
        tail_lines: int = 200,
        previous: bool = False,
    ) -> KubePodLogsResponse:
        return await self._service.get_pod_logs(
            namespace=namespace,
            pod=pod,
            container=container,
            tail_lines=tail_lines,
            previous=previous,
        )


class KubernetesActionsCapability:
    """Guarded mutation capability facade exposed as kubernetes.actions."""

    def __init__(self, service: KubernetesService) -> None:
        self._service = service

    async def preview_action(
        self,
        *,
        actor: str,
        req: KubeActionPreviewRequest,
    ) -> KubeActionPreviewResponse:
        return await self._service.preview_action(actor=actor, req=req)

    async def execute_action(
        self,
        *,
        actor: str,
        token: str,
    ) -> KubeActionExecuteResponse:
        return await self._service.execute_action(actor=actor, token=token)
