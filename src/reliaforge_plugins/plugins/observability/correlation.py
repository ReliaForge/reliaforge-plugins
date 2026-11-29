"""Pure normalization and matching helpers for cross-plugin alert correlation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from .models import (
    CorrelatedArgoContext,
    CorrelatedKubeContext,
    CorrelatedKubeEvent,
    CorrelatedProxmoxContext,
    CorrelatedProxmoxGuest,
)


def to_mapping(obj: object) -> dict[str, Any]:
    """Normalize a BaseModel or Mapping into a plain dict."""

    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, Mapping):
        return dict(obj)
    return {}


def to_list(obj: object, *, wrapper_key: str) -> list[Any]:
    """Extract a list from a BaseModel/Mapping envelope or direct list."""

    if isinstance(obj, BaseModel):
        obj = obj.model_dump()
    if isinstance(obj, Mapping):
        wrapped = obj.get(wrapper_key)
        return list(wrapped) if isinstance(wrapped, list) else []
    return list(obj) if isinstance(obj, list) else []


def optional_ratio(numerator: object, denominator: object) -> float | None:
    """Safely compute a bounded 4-decimal ratio."""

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


def clean_optional_str(value: str | None) -> str | None:
    """Strip optional string parameters and map blanks to None."""

    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _pod_priority(pod: Mapping[str, Any]) -> tuple[int, int, str]:
    waiting = str(pod.get("waiting_reason") or "").strip()
    phase = str(pod.get("phase") or "")
    restarts = int(pod.get("restarts") or 0)
    unhealthy_rank = 0 if (waiting or phase in {"Failed", "Pending", "Unknown"}) else 1
    if unhealthy_rank == 1 and restarts > 0:
        unhealthy_rank = 0
    return (unhealthy_rank, -restarts, str(pod.get("name") or ""))


def _match_prefix_pod(
    scoped: list[dict[str, Any]],
    prefix: str | None,
) -> dict[str, Any] | None:
    if not prefix:
        return None
    candidates = [
        item
        for item in scoped
        if str(item.get("name") or "") == prefix
        or str(item.get("name") or "").startswith(f"{prefix}-")
    ]
    return min(candidates, key=_pod_priority) if candidates else None


def select_matching_pod(
    pods: list[dict[str, Any]],
    *,
    namespace: str | None,
    pod: str | None,
    app: str | None,
    node: str | None,
    job_name: str | None = None,
) -> dict[str, Any] | None:
    """Select the highest-relevance Pod matching the alert labels."""

    scoped = [p for p in pods if not namespace or str(p.get("namespace") or "") == namespace]
    if pod:
        for item in scoped:
            if str(item.get("name") or "") == pod:
                return item

    job_match = _match_prefix_pod(scoped, job_name)
    if job_match is not None:
        return job_match

    app_match = _match_prefix_pod(scoped, app)
    if app_match is not None:
        return app_match

    if namespace and scoped:
        return min(scoped, key=_pod_priority)

    if node:
        candidates = [item for item in pods if str(item.get("node_name") or "") == node]
        return min(candidates, key=_pod_priority) if candidates else None
    return None


def _event_matches_pod(event: Mapping[str, Any], pod_name: str) -> bool:
    involved = str(event.get("involved_object") or "")
    if not involved:
        return True
    return involved == pod_name or involved.endswith(f"/{pod_name}")


def _to_kube_event(raw: Mapping[str, Any]) -> CorrelatedKubeEvent:
    return CorrelatedKubeEvent(
        type=str(raw.get("type") or "Warning"),
        reason=str(raw.get("reason") or ""),
        message=str(raw.get("message") or ""),
        involved_object=str(raw.get("involved_object") or ""),
        count=int(raw.get("count") or 1),
        last_seen=str(raw.get("last_seen") or ""),
    )


def merge_kube_events(
    raw_events: list[dict[str, Any]],
    diag_map: Mapping[str, Any],
    *,
    pod_name: str,
) -> list[CorrelatedKubeEvent]:
    """Collect deduplicated warning/probe events relevant to the matched Pod."""

    collected: list[CorrelatedKubeEvent] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(item: Mapping[str, Any], *, require_warning: bool) -> None:
        ev_type = str(item.get("type") or "Normal")
        if require_warning and ev_type.lower() != "warning":
            return
        if not _event_matches_pod(item, pod_name):
            return
        model = _to_kube_event(item)
        key = (model.reason, model.involved_object, model.message)
        if key not in seen:
            seen.add(key)
            collected.append(model)

    for raw in to_list(diag_map.get("probe_events"), wrapper_key="events"):
        _add(to_mapping(raw), require_warning=False)
    for raw in to_list(diag_map.get("recent_events"), wrapper_key="events"):
        _add(to_mapping(raw), require_warning=True)
    for raw in raw_events:
        _add(raw, require_warning=True)
    return collected[:8]


def build_kube_context(
    matched_pod: Mapping[str, Any],
    diag_map: Mapping[str, Any],
    events: list[CorrelatedKubeEvent],
) -> CorrelatedKubeContext:
    """Build a CorrelatedKubeContext from pod inventory and optional diagnostics."""

    waiting_reason = matched_pod.get("waiting_reason")
    last_terminated_at = matched_pod.get("last_terminated_at")
    for container_raw in to_list(diag_map.get("containers"), wrapper_key="containers"):
        container = to_mapping(container_raw)
        if not waiting_reason and container.get("waiting_reason"):
            waiting_reason = container.get("waiting_reason")
        last_state = to_mapping(container.get("last_state"))
        if not last_terminated_at and last_state.get("finished_at"):
            last_terminated_at = last_state.get("finished_at")

    return CorrelatedKubeContext(
        namespace=str(matched_pod.get("namespace") or "default"),
        pod=str(matched_pod.get("name") or ""),
        phase=str(matched_pod.get("phase") or "Unknown"),
        ready=str(matched_pod.get("ready") or "0/0"),
        restarts=int(matched_pod.get("restarts") or 0),
        waiting_reason=str(waiting_reason) if waiting_reason else None,
        last_terminated_at=str(last_terminated_at) if last_terminated_at else None,
        node_name=str(matched_pod.get("node_name")) if matched_pod.get("node_name") else None,
        warning_events=events,
        route="/p/kubernetes",
    )


def _argo_priority(app: Mapping[str, Any]) -> tuple[int, str]:
    sync_status = str(app.get("sync_status") or "")
    health_status = str(app.get("health_status") or "")
    attention = 0 if (sync_status != "Synced" or health_status != "Healthy") else 1
    return (attention, str(app.get("name") or ""))


def select_matching_argo_app(
    apps: list[dict[str, Any]],
    *,
    app: str | None,
    pod: str | None,
    namespace: str | None,
) -> CorrelatedArgoContext | None:
    """Match an Argo CD application by app name, pod prefix, or destination namespace."""

    matched: dict[str, Any] | None = None
    if app:
        app_lower = app.lower()
        exact = [a for a in apps if str(a.get("name") or "").lower() == app_lower]
        matched = exact[0] if exact else None
    if matched is None and pod:
        scoped = [a for a in apps if not namespace or str(a.get("namespace") or "") == namespace]
        pod_matches = [
            a
            for a in scoped
            if (name := str(a.get("name") or "")) and (pod == name or pod.startswith(f"{name}-"))
        ]
        matched = min(pod_matches, key=_argo_priority) if pod_matches else None
    if matched is None and namespace:
        ns_matches = [a for a in apps if str(a.get("namespace") or "") == namespace]
        matched = min(ns_matches, key=_argo_priority) if ns_matches else None
    if matched is None:
        return None
    return CorrelatedArgoContext(
        name=str(matched.get("name") or ""),
        project=str(matched.get("project") or ""),
        namespace=str(matched.get("namespace") or ""),
        sync_status=str(matched.get("sync_status") or "Unknown"),
        health_status=str(matched.get("health_status") or "Unknown"),
        revision=str(matched.get("revision") or ""),
        self_heal=bool(matched.get("self_heal", False)),
        out_of_sync_count=int(matched.get("out_of_sync_count") or 0),
        route="/p/gitops_argocd",
    )


def _match_proxmox_guest(
    guests: list[dict[str, Any]],
    *,
    vmid: int | None,
    node: str | None,
    pod: str | None,
    app: str | None,
) -> dict[str, Any] | None:
    if vmid is not None:
        for guest in guests:
            if int(guest.get("vmid") or -1) == vmid:
                return guest
        return None
    name_candidates = [
        cand.split(":")[0] for cand in (node, pod, app) if cand is not None and cand.strip()
    ]
    for candidate in name_candidates:
        for guest in guests:
            if str(guest.get("name") or "") == candidate:
                return guest
    return None


def _extract_ratio(
    mapping: Mapping[str, Any],
    ratio_key: str,
    used_key: str,
    total_key: str,
) -> float | None:
    raw = mapping.get(ratio_key)
    if isinstance(raw, (int, float)):
        return round(float(raw), 4)
    return optional_ratio(mapping.get(used_key), mapping.get(total_key))


def select_matching_proxmox_context(
    nodes: list[dict[str, Any]],
    guests: list[dict[str, Any]],
    *,
    node: str | None,
    vmid: int | None,
    pod: str | None,
    app: str | None,
) -> CorrelatedProxmoxContext | None:
    """Match a Proxmox host node or VM/LXC guest for alert triage."""

    matched_guest = _match_proxmox_guest(guests, vmid=vmid, node=node, pod=pod, app=app)
    host_hint = (
        str(matched_guest.get("node") or "")
        if matched_guest is not None
        else (node.split(":")[0] if node else "")
    )
    matched_node = next(
        (item for item in nodes if host_hint and str(item.get("node") or "") == host_hint),
        None,
    )
    if matched_node is None and matched_guest is None:
        return None

    host_name = str((matched_node or {}).get("node") or host_hint)
    if not host_name:
        return None
    host_status = str((matched_node or {}).get("status") or "unknown")
    host_cpu = round(float((matched_node or {}).get("cpu_ratio") or 0.0), 4)
    host_mem = (
        _extract_ratio(matched_node or {}, "mem_ratio", "mem_used_bytes", "mem_total_bytes") or 0.0
    )

    guest_model: CorrelatedProxmoxGuest | None = None
    if matched_guest is not None:
        guest_cpu_raw = matched_guest.get("cpu_ratio")
        guest_cpu = (
            round(float(guest_cpu_raw), 4) if isinstance(guest_cpu_raw, (int, float)) else None
        )
        guest_mem = _extract_ratio(
            matched_guest,
            "mem_ratio",
            "mem_used_bytes",
            "mem_total_bytes",
        )
        guest_model = CorrelatedProxmoxGuest(
            vmid=int(matched_guest.get("vmid") or 0),
            kind=str(matched_guest.get("kind") or "qemu"),
            name=str(matched_guest.get("name") or ""),
            status=str(matched_guest.get("status") or "unknown"),
            node=str(matched_guest.get("node") or host_name),
            cpu_ratio=guest_cpu,
            mem_ratio=guest_mem,
        )

    return CorrelatedProxmoxContext(
        host=host_name,
        status=host_status,
        cpu_ratio=host_cpu,
        mem_ratio=host_mem,
        guest=guest_model,
        route="/p/proxmox",
    )
