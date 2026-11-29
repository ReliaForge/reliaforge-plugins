"""Pod crash/probe diagnostics and multi-pod workload log aggregation helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from reliaforge_plugins._shared.sse import format_sse_event

from .client import KubeError, KubernetesClient, KubeUpstreamError, KubeValidationError
from .models import (
    KubeAggregatedLogLine,
    KubeContainerDiagnostic,
    KubeContainerLastState,
    KubeEventItem,
    KubePodDiagnosticsResponse,
)

_UNHEALTHY_WAITING_REASONS = frozenset({"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"})
_PROBE_EVENT_REASONS = frozenset(
    {
        "Unhealthy",
        "BackOff",
        "OOMKilling",
        "Failed",
        "FailedMount",
        "FailedScheduling",
    }
)
_LOGGABLE_WORKLOAD_KINDS: dict[str, tuple[str, str]] = {
    "deployment": ("Deployment", "/apis/apps/v1/namespaces/{ns}/deployments/{name}"),
    "statefulset": ("StatefulSet", "/apis/apps/v1/namespaces/{ns}/statefulsets/{name}"),
    "daemonset": ("DaemonSet", "/apis/apps/v1/namespaces/{ns}/daemonsets/{name}"),
    "job": ("Job", "/apis/batch/v1/namespaces/{ns}/jobs/{name}"),
}


def _submap(obj: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    val = obj.get(key)
    return val if isinstance(val, Mapping) else {}


def _sublist(obj: Mapping[str, Any], key: str) -> list[Any]:
    val = obj.get(key)
    return val if isinstance(val, list) else []


def _parse_rfc3339(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _opt_str(value: object) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _opt_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


@dataclass
class _TerminatedSummaryAcc:
    latest_dt: datetime | None = None
    latest_raw: str | None = None
    latest_exit: int | None = None
    latest_reason: str | None = None

    def consider(self, terminated: Mapping[str, Any]) -> None:
        if not terminated:
            return
        finished_raw = terminated.get("finishedAt")
        finished_dt = _parse_rfc3339(finished_raw)
        if finished_dt is not None and (self.latest_dt is None or finished_dt > self.latest_dt):
            self.latest_dt = finished_dt
            self.latest_raw = str(finished_raw).strip()
            self.latest_exit = _opt_int(terminated.get("exitCode"))
            self.latest_reason = _opt_str(terminated.get("reason"))
        elif self.latest_dt is None and self.latest_exit is None and self.latest_reason is None:
            self.latest_raw = _opt_str(finished_raw)
            self.latest_exit = _opt_int(terminated.get("exitCode"))
            self.latest_reason = _opt_str(terminated.get("reason"))


def _extract_last_terminated_summary(
    statuses: list[Any],
) -> tuple[str | None, int | None, str | None, bool]:
    acc = _TerminatedSummaryAcc()
    has_last_terminated = False

    for st in statuses:
        if not isinstance(st, Mapping):
            continue
        last_terminated = _submap(_submap(st, "lastState"), "terminated")
        if last_terminated:
            has_last_terminated = True
            acc.consider(last_terminated)
        state_terminated = _submap(_submap(st, "state"), "terminated")
        if state_terminated:
            acc.consider(state_terminated)

    return acc.latest_raw, acc.latest_exit, acc.latest_reason, has_last_terminated


def _pick_waiting_reason(statuses: list[Any]) -> str | None:
    selected: str | None = None
    for st in statuses:
        if not isinstance(st, Mapping):
            continue
        candidate = _opt_str(_submap(_submap(st, "state"), "waiting").get("reason"))
        if candidate is None:
            continue
        if candidate in _UNHEALTHY_WAITING_REASONS:
            return candidate
        if selected is None:
            selected = candidate
    return selected


def extract_pod_summary_diagnostics(
    status_obj: Mapping[str, Any],
) -> tuple[int, int, str | None, str | None, int | None, str | None, bool]:
    """Return readiness, restarts, last termination details, waiting reason, and prev-log flag."""

    container_statuses = _sublist(status_obj, "containerStatuses")
    ready_count = 0
    restarts = 0
    for st in container_statuses:
        if isinstance(st, Mapping):
            ready_count += int(bool(st.get("ready", False)))
            restarts += int(st.get("restartCount", 0) or 0)

    all_statuses = [*container_statuses, *_sublist(status_obj, "initContainerStatuses")]
    last_at, last_exit, last_reason, has_terminated = _extract_last_terminated_summary(all_statuses)
    waiting_reason = _pick_waiting_reason(all_statuses)
    has_previous_logs = restarts > 0 or has_terminated
    return (
        ready_count,
        restarts,
        last_at,
        waiting_reason,
        last_exit,
        last_reason,
        has_previous_logs,
    )


def _build_terminated_state(terminated: Mapping[str, Any]) -> KubeContainerLastState | None:
    if not terminated:
        return None
    return KubeContainerLastState(
        reason=_opt_str(terminated.get("reason")),
        exit_code=_opt_int(terminated.get("exitCode")),
        signal=_opt_int(terminated.get("signal")),
        finished_at=_opt_str(terminated.get("finishedAt")),
        message=_opt_str(terminated.get("message")),
    )


def _extract_container_state(
    st: Mapping[str, Any],
) -> tuple[Literal["running", "waiting", "terminated", "unknown"], str | None, str | None]:
    state_obj = _submap(st, "state")
    if isinstance(state_obj.get("running"), Mapping):
        return "running", None, None
    waiting = state_obj.get("waiting")
    if isinstance(waiting, Mapping):
        return "waiting", _opt_str(waiting.get("reason")), _opt_str(waiting.get("message"))
    if isinstance(state_obj.get("terminated"), Mapping):
        return "terminated", None, None
    return "unknown", None, None


def _build_container_diagnostic(
    st: Mapping[str, Any],
    *,
    fallback_name: str,
) -> KubeContainerDiagnostic:
    name = _opt_str(st.get("name")) or fallback_name
    restarts = int(st.get("restartCount", 0) or 0)
    state, waiting_reason, waiting_message = _extract_container_state(st)
    terminated_state = _build_terminated_state(_submap(_submap(st, "state"), "terminated"))
    last_state_from_last = _build_terminated_state(_submap(_submap(st, "lastState"), "terminated"))
    return KubeContainerDiagnostic(
        name=name,
        ready=bool(st.get("ready", False)),
        restart_count=restarts,
        state=state,
        waiting_reason=waiting_reason,
        waiting_message=waiting_message,
        terminated_state=terminated_state,
        last_state=last_state_from_last or terminated_state,
        has_previous_logs=(restarts > 0 or last_state_from_last is not None),
    )


def _extract_spec_container_names(pod_doc: Mapping[str, Any], key: str) -> list[str]:
    spec = _submap(pod_doc, "spec")
    return [
        str(c["name"])
        for c in _sublist(spec, key)
        if isinstance(c, Mapping) and isinstance(c.get("name"), str)
    ]


def _collect_container_diagnostics(pod_doc: Mapping[str, Any]) -> list[KubeContainerDiagnostic]:
    status_obj = _submap(pod_doc, "status")
    spec_names = _extract_spec_container_names(pod_doc, "containers")
    init_names = _extract_spec_container_names(pod_doc, "initContainers")

    diagnostics: list[KubeContainerDiagnostic] = []
    seen: set[str] = set()
    for idx, raw_st in enumerate(_sublist(status_obj, "containerStatuses")):
        if not isinstance(raw_st, Mapping):
            continue
        fallback = spec_names[idx] if idx < len(spec_names) else f"container-{idx}"
        diag = _build_container_diagnostic(raw_st, fallback_name=fallback)
        diagnostics.append(diag)
        seen.add(diag.name)

    for name in spec_names:
        if name not in seen:
            diagnostics.append(
                KubeContainerDiagnostic(name=name, ready=False, restart_count=0, state="unknown")
            )
            seen.add(name)

    for idx, raw_st in enumerate(_sublist(status_obj, "initContainerStatuses")):
        if not isinstance(raw_st, Mapping):
            continue
        fallback = init_names[idx] if idx < len(init_names) else f"init-{idx}"
        diag = _build_container_diagnostic(raw_st, fallback_name=fallback)
        if diag.name not in seen:
            diagnostics.append(diag)
            seen.add(diag.name)
    return diagnostics


def is_probe_or_crash_event(event: KubeEventItem) -> bool:
    """Return True when an event reflects probe, OOM, or container startup failures."""

    if event.reason in _PROBE_EVENT_REASONS:
        return True
    return "probe" in event.message.lower()


def event_sort_key(event: KubeEventItem) -> tuple[float, str]:
    """Return a chronological sort key using RFC 3339 parsed timestamp and raw fallback."""

    dt = _parse_rfc3339(event.last_seen)
    return (dt.timestamp() if dt is not None else float("-inf"), event.last_seen)


def build_pod_diagnostics(
    *,
    namespace: str,
    pod: str,
    pod_doc: Mapping[str, Any],
    pod_events: list[KubeEventItem],
) -> KubePodDiagnosticsResponse:
    """Build KubePodDiagnosticsResponse from pod manifest and pod-scoped events."""

    spec = _submap(pod_doc, "spec")
    status_obj = _submap(pod_doc, "status")
    containers = _collect_container_diagnostics(pod_doc)
    restart_count = sum(c.restart_count for c in containers)
    has_prev = any(c.has_previous_logs for c in containers)
    recent = sorted(pod_events, key=event_sort_key, reverse=True)[:50]
    probe_events = [ev for ev in recent if is_probe_or_crash_event(ev)]
    return KubePodDiagnosticsResponse(
        namespace=namespace,
        pod=pod,
        phase=str(status_obj.get("phase") or "Unknown"),
        node_name=_opt_str(spec.get("nodeName")),
        restart_count=restart_count,
        has_previous_logs=has_prev,
        containers=containers,
        probe_events=probe_events,
        recent_events=recent,
    )


def resolve_loggable_workload_kind(kind: str) -> tuple[str, str]:
    """Validate and resolve a workload kind supporting pod log aggregation."""

    resolved = _LOGGABLE_WORKLOAD_KINDS.get(kind.strip().lower())
    if resolved is None:
        raise KubeValidationError(
            "workload logs support only Deployment, StatefulSet, DaemonSet, and Job"
        )
    return resolved


def extract_workload_match_labels(
    canonical_kind: str,
    workload_doc: Mapping[str, Any],
) -> dict[str, str]:
    """Extract spec.selector.matchLabels (with template label fallback) as string map."""

    spec = _submap(workload_doc, "spec")
    raw_labels = _submap(_submap(spec, "selector"), "matchLabels")
    if not raw_labels and canonical_kind == "Job":
        raw_labels = _submap(_submap(_submap(spec, "template"), "metadata"), "labels")
    return {
        str(k): str(v) for k, v in raw_labels.items() if isinstance(k, str) and k and v is not None
    }


def filter_pods_by_labels(
    pod_items: list[Mapping[str, Any]],
    match_labels: Mapping[str, str],
) -> list[Mapping[str, Any]]:
    """Filter pod dicts by match_labels when pods carry metadata.labels."""

    if not match_labels:
        return []
    has_any_labels = any(bool(_submap(_submap(pod, "metadata"), "labels")) for pod in pod_items)
    if not has_any_labels:
        return list(pod_items)
    matched: list[Mapping[str, Any]] = []
    for pod in pod_items:
        labels = _submap(_submap(pod, "metadata"), "labels")
        if all(str(labels.get(k, "")) == v for k, v in match_labels.items()):
            matched.append(pod)
    return matched


def short_pod_tag(pod_name: str) -> str:
    """Derive a compact, readable tag from a Kubernetes pod name."""

    if len(pod_name) <= 12:
        return pod_name
    if "-" in pod_name:
        suffix = pod_name.rsplit("-", 1)[1]
        if 4 <= len(suffix) <= 10:
            return suffix
    return pod_name[-10:]


def resolve_pod_target_container(
    pod_doc: Mapping[str, Any],
    requested_container: str | None,
) -> str:
    """Resolve the explicit container name or first container in pod spec."""

    if requested_container:
        return requested_container
    names = _extract_spec_container_names(pod_doc, "containers")
    return names[0] if names else ""


async def fetch_single_pod_log_lines(
    client: KubernetesClient,
    *,
    namespace: str,
    pod_name: str,
    container_name: str,
    tail_lines: int,
    previous: bool,
) -> list[KubeAggregatedLogLine]:
    """Fetch log lines for one pod, tolerating 400/404 when a pod lacks logs."""

    params: dict[str, Any] = {
        "tailLines": tail_lines,
        "previous": "true" if previous else "false",
    }
    if container_name:
        params["container"] = container_name
    try:
        text = await client.get_text(
            f"/api/v1/namespaces/{namespace}/pods/{pod_name}/log",
            params=params,
            headers={"Accept": "text/plain, */*"},
        )
    except KubeUpstreamError as exc:
        if exc.status_code == 404 or exc.upstream_status in {400, 404}:
            return []
        raise
    source = short_pod_tag(pod_name)
    return [
        KubeAggregatedLogLine(
            pod=pod_name,
            source=source,
            container=container_name,
            line=line,
        )
        for line in text.splitlines()
    ]


async def _pump_pod_log_stream(
    client: KubernetesClient,
    queue: asyncio.Queue[str | None],
    *,
    namespace: str,
    pod_name: str,
    container_name: str,
    tail_lines: int,
    previous: bool,
) -> None:
    params: dict[str, Any] = {
        "follow": "true",
        "tailLines": tail_lines,
        "previous": "true" if previous else "false",
    }
    if container_name:
        params["container"] = container_name
    source = short_pod_tag(pod_name)
    try:
        async with client.stream_lines(
            f"/api/v1/namespaces/{namespace}/pods/{pod_name}/log",
            params=params,
            headers={"Accept": "text/plain, */*"},
        ) as resp:
            async for line in resp.aiter_lines():
                payload = json.dumps(
                    {
                        "source": source,
                        "pod": pod_name,
                        "container": container_name,
                        "line": line,
                    }
                )
                await queue.put(format_sse_event(payload, event="log"))
    except asyncio.CancelledError:
        raise
    except (KubeError, httpx.HTTPError) as exc:
        reason = str(exc) if isinstance(exc, KubeError) else f"stream error ({type(exc).__name__})"
        err_payload = json.dumps({"pod": pod_name, "reason": reason})
        await queue.put(format_sse_event(err_payload, event="error"))


async def stream_multiplexed_pod_logs(
    client: KubernetesClient,
    *,
    namespace: str,
    pod_targets: list[tuple[str, str]],
    tail_lines: int,
    previous: bool,
) -> AsyncIterator[str]:
    """Multiplex concurrent pod log streams into SSE events, cancelling cleanly on exit."""

    if not pod_targets:
        yield format_sse_event("{}", event="end")
        return

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=256)
    tasks = [
        asyncio.create_task(
            _pump_pod_log_stream(
                client,
                queue,
                namespace=namespace,
                pod_name=pod_name,
                container_name=container_name,
                tail_lines=tail_lines,
                previous=previous,
            )
        )
        for pod_name, container_name in pod_targets
    ]

    async def _signal_eof() -> None:
        await asyncio.gather(*tasks, return_exceptions=True)
        await queue.put(None)

    eof_task = asyncio.create_task(_signal_eof())
    try:
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk
        yield format_sse_event("{}", event="end")
    finally:
        eof_task.cancel()
        for task in tasks:
            if not task.done():
                task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, eof_task, return_exceptions=True)
