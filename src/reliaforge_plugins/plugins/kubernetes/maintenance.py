"""Node maintenance helpers (node details, drain classification) and PVC usage queries."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from .auth import KubeConfigError
from .client import KubeError, KubernetesClient
from .models import KubeNodeDetail


def _submap(obj: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    val = obj.get(key)
    return val if isinstance(val, Mapping) else {}


def _sublist(obj: Mapping[str, Any], key: str) -> list[Any]:
    val = obj.get(key)
    return val if isinstance(val, list) else []


def format_node_taints(spec: Mapping[str, Any]) -> list[str]:
    """Format Kubernetes node spec.taints as readable key[=value]:effect strings."""

    taints: list[str] = []
    for taint in _sublist(spec, "taints"):
        if not isinstance(taint, Mapping):
            continue
        key = str(taint.get("key") or "").strip()
        effect = str(taint.get("effect") or "").strip()
        if not key:
            continue
        value = taint.get("value")
        prefix = f"{key}={value}" if isinstance(value, str) and value else key
        taints.append(f"{prefix}:{effect}" if effect else prefix)
    return taints


def format_node_conditions(status_obj: Mapping[str, Any]) -> list[str]:
    """Format node status.conditions as Type=Status strings."""

    conditions: list[str] = []
    for cond in _sublist(status_obj, "conditions"):
        if not isinstance(cond, Mapping):
            continue
        ctype = str(cond.get("type") or "").strip()
        cstatus = str(cond.get("status") or "").strip()
        if ctype and cstatus:
            conditions.append(f"{ctype}={cstatus}")
    return conditions


def node_allowed_actions(
    *,
    read_only: bool,
    allowed_nodes: list[str],
    node_name: str,
    unschedulable: bool,
) -> list[str]:
    """Compute permitted maintenance actions for a node."""

    if read_only or node_name not in allowed_nodes:
        return []
    return ["uncordon", "drain"] if unschedulable else ["cordon", "drain"]


def build_node_detail(
    raw: Mapping[str, Any],
    *,
    ready: bool,
    roles: list[str],
    internal_ip: str | None,
    version: str,
    cpu_usage_cores: float | None,
    cpu_capacity_cores: float,
    mem_usage_bytes: int | None,
    mem_capacity_bytes: int,
    pod_count: int,
    read_only: bool,
    allowed_nodes: list[str],
) -> KubeNodeDetail:
    """Assemble KubeNodeDetail from raw node manifest and computed metrics."""

    meta = _submap(raw, "metadata")
    spec = _submap(raw, "spec")
    status_obj = _submap(raw, "status")
    name = str(meta.get("name") or "")
    unschedulable = bool(spec.get("unschedulable", False))
    return KubeNodeDetail(
        name=name,
        ready=ready,
        unschedulable=unschedulable,
        version=version,
        roles=roles,
        internal_ip=internal_ip,
        cpu_usage_cores=cpu_usage_cores,
        cpu_capacity_cores=cpu_capacity_cores,
        mem_usage_bytes=mem_usage_bytes,
        mem_capacity_bytes=mem_capacity_bytes,
        pod_count=pod_count,
        taints=format_node_taints(spec),
        conditions=format_node_conditions(status_obj),
        allowed_actions=node_allowed_actions(
            read_only=read_only,
            allowed_nodes=allowed_nodes,
            node_name=name,
            unschedulable=unschedulable,
        ),
    )


def classify_drain_pod(pod: Mapping[str, Any]) -> tuple[bool, str, str, str]:
    """Classify a pod during drain as (evictable, namespace, name, reason_if_skipped)."""

    meta = _submap(pod, "metadata")
    ns = str(meta.get("namespace") or "default")
    name = str(meta.get("name") or "")
    annotations = _submap(meta, "annotations")
    if "kubernetes.io/config.mirror" in annotations:
        return False, ns, name, "mirror_pod"
    for owner in _sublist(meta, "ownerReferences"):
        if isinstance(owner, Mapping) and owner.get("kind") == "DaemonSet":
            return False, ns, name, "daemonset_pod"
    phase = str(_submap(pod, "status").get("phase") or "")
    if phase in {"Succeeded", "Failed"}:
        return False, ns, name, f"phase_{phase.lower()}"
    return True, ns, name, ""


def _parse_int_field(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def classify_pvc_shared_fs(
    *,
    requested_bytes: int | None,
    cap_bytes: int | None,
    storage_class: str | None,
) -> tuple[bool, int | None]:
    """Return (shared_fs, fs_capacity_bytes) when kubelet stats reflect a shared host/NFS pool."""

    if cap_bytes is None or cap_bytes <= 0:
        return False, None
    oversized = (
        requested_bytes is not None and requested_bytes > 0 and cap_bytes > 1.25 * requested_bytes
    )
    if oversized or storage_class == "local-path":
        return True, cap_bytes
    return False, None


def _extract_pvc_volumes_from_summary(
    summary_doc: Mapping[str, Any],
    usage_map: dict[tuple[str, str], tuple[int | None, int | None]],
) -> None:
    for pod in _sublist(summary_doc, "pods"):
        if not isinstance(pod, Mapping):
            continue
        pod_ref = _submap(pod, "podRef")
        pod_ns = str(pod_ref.get("namespace") or "default")
        volumes = _sublist(pod, "volume") or _sublist(pod, "volumes")
        for vol in volumes:
            if not isinstance(vol, Mapping):
                continue
            pvc_ref = _submap(vol, "pvcRef")
            pvc_name = str(pvc_ref.get("name") or "").strip()
            if not pvc_name:
                continue
            pvc_ns = str(pvc_ref.get("namespace") or pod_ns).strip() or pod_ns
            cap_bytes = _parse_int_field(vol.get("capacityBytes"))
            used_bytes = _parse_int_field(vol.get("usedBytes"))
            if cap_bytes is None and used_bytes is None:
                continue
            existing = usage_map.get((pvc_ns, pvc_name))
            if existing is not None and existing[0] is not None and existing[1] is not None:
                if cap_bytes is None or used_bytes is None:
                    continue
            usage_map[(pvc_ns, pvc_name)] = (cap_bytes, used_bytes)


async def fetch_pvc_usage_map(
    client: KubernetesClient,
) -> dict[tuple[str, str], tuple[int | None, int | None]]:
    """Best-effort query of kubelet /stats/summary across cluster nodes for PVC usage."""

    try:
        nodes_doc = await client.request_json("GET", "/api/v1/nodes")
    except (KubeError, KubeConfigError):
        return {}
    node_names = [
        str(_submap(node, "metadata").get("name") or "").strip()
        for node in _sublist(nodes_doc, "items")
        if isinstance(node, Mapping)
    ]
    node_names = [name for name in node_names if name]
    if not node_names:
        return {}

    async def _fetch_node_stats(node_name: str) -> Mapping[str, Any] | None:
        try:
            return await client.request_json(
                "GET",
                f"/api/v1/nodes/{node_name}/proxy/stats/summary",
            )
        except (KubeError, KubeConfigError):
            return None

    docs = await asyncio.gather(*(_fetch_node_stats(name) for name in node_names))
    usage_map: dict[tuple[str, str], tuple[int | None, int | None]] = {}
    for doc in docs:
        if doc is not None:
            _extract_pvc_volumes_from_summary(doc, usage_map)
    return usage_map
