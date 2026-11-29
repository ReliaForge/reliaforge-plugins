"""Prometheus Top-N consumers, read-only PromQL exploration, targets, and rules parsers."""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import SplitResult, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, field_validator

from .models import MetricSeriesPoint

PromJsonRequester = Callable[[str, dict[str, str] | None], Awaitable[dict[str, Any]]]

PromqlExploreMode = Literal["range", "instant"]
PromqlExploreRange = Literal["15m", "1h", "6h", "24h"]

_MIN_TOP_LIMIT = 1
_MAX_TOP_LIMIT = 25
_MAX_QUERY_LENGTH = 1000
_MAX_EXPLORE_SERIES = 20
_MAX_POINTS_PER_SERIES = 120
_MIB_BYTES = 1024.0 * 1024.0
_GIB_BYTES = 1024.0 * 1024.0 * 1024.0

_EXPLORE_RANGES: dict[PromqlExploreRange, tuple[timedelta, str]] = {
    "15m": (timedelta(minutes=15), "15"),
    "1h": (timedelta(hours=1), "60"),
    "6h": (timedelta(hours=6), "300"),
    "24h": (timedelta(hours=24), "900"),
}

_TARGET_STATE_ORDER: dict[Literal["up", "down", "unknown"], int] = {
    "down": 0,
    "unknown": 1,
    "up": 2,
}

_RULE_STATE_ORDER: dict[Literal["firing", "pending", "inactive", "recording"], int] = {
    "firing": 0,
    "pending": 1,
    "inactive": 2,
    "recording": 3,
}
_META_RULE_NAMES = frozenset({"Watchdog", "InfoInhibitor"})
_PROMQL_KEYWORDS = frozenset(
    {
        "sum",
        "avg",
        "min",
        "max",
        "count",
        "count_values",
        "stddev",
        "stdvar",
        "topk",
        "bottomk",
        "quantile",
        "by",
        "without",
        "on",
        "ignoring",
        "group_left",
        "group_right",
        "bool",
        "and",
        "or",
        "unless",
        "rate",
        "irate",
        "increase",
        "delta",
        "idelta",
        "changes",
        "resets",
        "histogram_quantile",
        "clamp_min",
        "clamp_max",
        "abs",
        "round",
        "ceil",
        "floor",
        "absent",
        "absent_over_time",
        "vector",
        "scalar",
        "sort",
        "sort_desc",
        "avg_over_time",
        "sum_over_time",
        "min_over_time",
        "max_over_time",
        "count_over_time",
        "quantile_over_time",
        "label_replace",
        "label_join",
        "time",
        "timestamp",
        "offset",
        "inf",
        "nan",
    }
)
_PROMQL_HINT_PATTERNS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("node_cpu_seconds_total",), "Node CPU"),
    (("node_memory_Mem",), "Node Memory"),
    (("container_cpu_cfs_throttled",), "CPU Throttling"),
    (("container_memory_working_set_bytes",), "Memory Working Set"),
    (
        ("node_disk_read_time_seconds_total", "node_disk_write_time_seconds_total"),
        "Disk I/O Latency",
    ),
    (
        ("node_network_receive_errs_total", "node_network_receive_drop_total"),
        "Network Drops & Errors",
    ),
    (("kube_pod_container_status_restarts_total",), "Pod Restarts"),
    (
        (
            "http_requests_total",
            "traefik_service_requests_total",
            "nginx_ingress_controller_requests",
            "envoy_http_downstream_rq_total",
        ),
        "HTTP Request Rate",
    ),
)
_QUOTED_LITERAL_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\'')
_BRACKETED_RE = re.compile(r"\[[^\]]*\]|\{[^}]*\}")
_METRIC_IDENT_RE = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*")


class TopConsumerItem(BaseModel):
    """Single ranked resource consumer entry in a Prometheus leaderboard."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rank: int
    namespace: str
    target: str
    value: float
    display_value: str
    bar_ratio: float

    @field_validator("bar_ratio")
    @classmethod
    def clamp_bar_ratio(cls, value: float) -> float:
        """Clamp bar ratio strictly into [0.0, 1.0]."""

        if not math.isfinite(value):
            raise ValueError("bar_ratio must be finite")
        return min(1.0, max(0.0, float(value)))


class TopConsumersResponse(BaseModel):
    """Top-N pod and filesystem consumers from concurrent Prometheus queries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    limit: int
    memory_pods: list[TopConsumerItem]
    cpu_pods: list[TopConsumerItem]
    pod_restarts_24h: list[TopConsumerItem]
    filesystem_usage: list[TopConsumerItem]


class PromqlExploreSeries(BaseModel):
    """Normalized Prometheus series for range sparklines or instant vector tables."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    labels: dict[str, str]
    points: list[MetricSeriesPoint]
    instant_value: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    last_value: float | None = None


class PromqlExploreResponse(BaseModel):
    """Read-only ad-hoc PromQL query result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    query: str
    mode: PromqlExploreMode
    range: str
    result_type: str
    duration_ms: float
    truncated: bool
    series: list[PromqlExploreSeries]


class ScrapeTargetItem(BaseModel):
    """Normalized Prometheus active scrape target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job: str
    instance: str
    endpoint: str
    state: Literal["up", "down", "unknown"]
    last_scrape_duration_ms: float
    last_error: str


class ScrapeTargetsResponse(BaseModel):
    """Prometheus active scrape target inventory summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    total: int
    up: int
    down: int
    targets: list[ScrapeTargetItem]


class PrometheusRuleItem(BaseModel):
    """Normalized Prometheus alerting or recording rule."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    group: str
    name: str
    kind: Literal["alerting", "recording"]
    state: Literal["firing", "pending", "inactive", "recording"]
    severity: str
    duration_seconds: int
    active_count: int
    expr: str
    summary: str
    health: str
    evaluation_ms: float
    is_meta: bool = False


class PrometheusRulesResponse(BaseModel):
    """Prometheus alerting and recording rule defense matrix."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    groups_count: int
    firing_count: int
    meta_firing_count: int = 0
    pending_count: int
    healthy_count: int
    recording_count: int
    rules: list[PrometheusRuleItem]


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_str_dict(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _parse_finite_float(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        numeric = float(raw)
    except ValueError:
        return None
    return numeric if math.isfinite(numeric) else None


def _parse_nonneg_ms(raw: object) -> float:
    seconds = _parse_finite_float(raw)
    if seconds is None or seconds < 0.0:
        return 0.0
    return round(seconds * 1000.0, 2)


def _parse_nonneg_int(raw: object) -> int:
    numeric = _parse_finite_float(raw)
    if numeric is None or numeric < 0.0:
        return 0
    return int(numeric)


def _extract_clean_netloc(parsed: SplitResult) -> str:
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return parsed.netloc.rsplit("@", 1)[-1]
    if not host:
        return ""
    host_part = f"[{host}]" if ":" in host else host
    return f"{host_part}:{port}" if port is not None else host_part


def sanitize_endpoint_url(raw_url: str) -> str:
    """Strip credentials, query string, and fragment from a scrape endpoint URL."""

    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return ""
    if not parsed.scheme or not parsed.netloc:
        return ""
    clean_netloc = _extract_clean_netloc(parsed)
    if not clean_netloc:
        return ""
    return urlunsplit((parsed.scheme, clean_netloc, parsed.path, "", ""))


def _clamp_top_limit(limit: int) -> int:
    return max(_MIN_TOP_LIMIT, min(_MAX_TOP_LIMIT, limit))


def _pod_labels(metric: dict[str, str]) -> tuple[str, str]:
    return (metric.get("namespace", ""), metric.get("pod", ""))


def _filesystem_labels(metric: dict[str, str]) -> tuple[str, str]:
    namespace = metric.get("nodename") or metric.get("instance") or "node"
    target = metric.get("mountpoint") or metric.get("device") or "/"
    return (namespace, target)


def _format_memory_display(value: float) -> str:
    mib = value / _MIB_BYTES
    if mib >= 1024.0:
        return f"{value / _GIB_BYTES:.2f} GiB"
    return f"{mib:.1f} MiB"


def _format_cpu_display(value: float) -> str:
    if value < 1.0:
        return f"{value * 1000.0:.0f}m"
    return f"{value:.2f} cores"


def _format_restarts_display(value: float) -> str:
    return f"{round(value)}"


def _format_filesystem_display(value: float) -> str:
    return f"{value:.1f}%"


def _extract_nonneg_vector_rows(
    payload: dict[str, Any],
    extract_labels: Callable[[dict[str, str]], tuple[str, str]],
) -> list[tuple[float, str, str]]:
    data = _as_dict(payload.get("data"))
    results = data.get("result")
    if not isinstance(results, list):
        return []
    rows: list[tuple[float, str, str]] = []
    for raw_item in results:
        item = _as_dict(raw_item)
        pair = item.get("value")
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        numeric = _parse_finite_float(pair[1])
        if numeric is None or numeric < 0.0:
            continue
        namespace, target = extract_labels(_as_str_dict(item.get("metric")))
        rows.append((numeric, namespace, target))
    return rows


def _build_top_leaderboard(
    payload: dict[str, Any],
    *,
    limit: int,
    extract_labels: Callable[[dict[str, str]], tuple[str, str]],
    format_display: Callable[[float], str],
    percent_ratio: bool = False,
) -> list[TopConsumerItem]:
    rows = _extract_nonneg_vector_rows(payload, extract_labels)
    rows.sort(key=lambda row: (-row[0], row[1], row[2]))
    top_rows = rows[:limit]
    if not top_rows:
        return []
    max_value = top_rows[0][0]
    items: list[TopConsumerItem] = []
    for rank, (value, namespace, target) in enumerate(top_rows, start=1):
        if percent_ratio:
            raw_ratio = value / 100.0
        else:
            raw_ratio = value / max_value if max_value > 0.0 else 0.0
        items.append(
            TopConsumerItem(
                rank=rank,
                namespace=namespace,
                target=target,
                value=value,
                display_value=format_display(value),
                bar_ratio=min(1.0, max(0.0, raw_ratio)),
            )
        )
    return items


async def fetch_top_consumers(
    request_json: PromJsonRequester,
    *,
    limit: int = 8,
) -> TopConsumersResponse:
    """Query top memory, CPU, restart, and filesystem consumers concurrently."""

    effective_limit = _clamp_top_limit(limit)
    mem_query = (
        f"topk({effective_limit}, sum by (namespace, pod) "
        '(container_memory_working_set_bytes{container!="",container!="POD",pod!=""}))'
    )
    cpu_query = (
        f"topk({effective_limit}, sum by (namespace, pod) "
        '(rate(container_cpu_usage_seconds_total{container!="",container!="POD",pod!=""}[5m])))'
    )
    restarts_query = (
        f"topk({effective_limit}, sum by (namespace, pod) "
        "(increase(kube_pod_container_status_restarts_total[24h])) > 0)"
    )
    fs_filter = (
        'fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs|autofs",mountpoint!~"/var/lib/kubelet.*"'
    )
    fs_query = (
        f"topk({effective_limit}, 100 * (1 - "
        f"(node_filesystem_avail_bytes{{{fs_filter}}} / "
        f"node_filesystem_size_bytes{{{fs_filter}}})))"
    )
    mem_payload, cpu_payload, restarts_payload, fs_payload = await asyncio.gather(
        request_json("/api/v1/query", {"query": mem_query}),
        request_json("/api/v1/query", {"query": cpu_query}),
        request_json("/api/v1/query", {"query": restarts_query}),
        request_json("/api/v1/query", {"query": fs_query}),
    )
    return TopConsumersResponse(
        configured=True,
        limit=effective_limit,
        memory_pods=_build_top_leaderboard(
            mem_payload,
            limit=effective_limit,
            extract_labels=_pod_labels,
            format_display=_format_memory_display,
        ),
        cpu_pods=_build_top_leaderboard(
            cpu_payload,
            limit=effective_limit,
            extract_labels=_pod_labels,
            format_display=_format_cpu_display,
        ),
        pod_restarts_24h=_build_top_leaderboard(
            restarts_payload,
            limit=effective_limit,
            extract_labels=_pod_labels,
            format_display=_format_restarts_display,
        ),
        filesystem_usage=_build_top_leaderboard(
            fs_payload,
            limit=effective_limit,
            extract_labels=_filesystem_labels,
            format_display=_format_filesystem_display,
            percent_ratio=True,
        ),
    )


def _validate_explore_inputs(
    query: str,
    mode: PromqlExploreMode,
    time_range: PromqlExploreRange,
) -> str:
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("PromQL query must not be empty")
    if len(cleaned) > _MAX_QUERY_LENGTH:
        raise ValueError("PromQL query exceeds 1000 characters")
    if mode not in {"range", "instant"}:
        raise ValueError(f"Unsupported PromQL explore mode: {mode}")
    if time_range not in _EXPLORE_RANGES:
        raise ValueError(f"Unsupported PromQL explore range: {time_range}")
    return cleaned


def derive_promql_series_hint(query: str) -> str:
    """Derive a clean human-readable series label for unlabeled PromQL results."""

    cleaned = query.strip()
    if not cleaned:
        return "PromQL Result"
    for markers, friendly in _PROMQL_HINT_PATTERNS:
        if any(marker in cleaned for marker in markers):
            return friendly
    stripped = _BRACKETED_RE.sub(" ", _QUOTED_LITERAL_RE.sub(" ", cleaned))
    for token in _METRIC_IDENT_RE.findall(stripped):
        text_token = str(token)
        if text_token.lower() not in _PROMQL_KEYWORDS:
            return text_token
    return "PromQL Result"


def _format_series_name(labels: Mapping[str, str], *, query_hint: str | None = None) -> str:
    metric_name = labels.get("__name__", "")
    other_items = sorted((k, v) for k, v in labels.items() if k != "__name__")
    if not metric_name and not other_items:
        if query_hint and query_hint.strip():
            return query_hint.strip()
        return "series"
    if not other_items:
        return metric_name
    formatted_labels = ",".join(f'{k}="{v}"' for k, v in other_items)
    return f"{metric_name}{{{formatted_labels}}}"


def _parse_point_pair(pair: object) -> MetricSeriesPoint | None:
    if not isinstance(pair, (list, tuple)) or len(pair) < 2:
        return None
    ts_val = _parse_finite_float(pair[0])
    sample_val = _parse_finite_float(pair[1])
    if ts_val is None or sample_val is None:
        return None
    return MetricSeriesPoint(time=int(ts_val), value=sample_val)


def _downsample_points(
    points: list[MetricSeriesPoint],
) -> tuple[list[MetricSeriesPoint], bool]:
    if len(points) <= _MAX_POINTS_PER_SERIES:
        return points, False
    step = (len(points) - 1) / (_MAX_POINTS_PER_SERIES - 1)
    sampled = [points[round(idx * step)] for idx in range(_MAX_POINTS_PER_SERIES)]
    sampled[0] = points[0]
    sampled[-1] = points[-1]
    return sampled, True


def _series_stats(
    points: list[MetricSeriesPoint],
) -> tuple[float | None, float | None, float | None]:
    if not points:
        return (None, None, None)
    values = [point.value for point in points]
    return (min(values), max(values), points[-1].value)


def _parse_matrix_results(
    raw_results: object,
    *,
    include_instant: bool,
    query_hint: str | None = None,
) -> tuple[list[PromqlExploreSeries], bool]:
    if not isinstance(raw_results, list):
        return ([], False)
    truncated = len(raw_results) > _MAX_EXPLORE_SERIES
    series_list: list[PromqlExploreSeries] = []
    for raw_item in raw_results[:_MAX_EXPLORE_SERIES]:
        item = _as_dict(raw_item)
        labels = _as_str_dict(item.get("metric"))
        raw_values = item.get("values")
        parsed_points: list[MetricSeriesPoint] = []
        if isinstance(raw_values, list):
            for pair in raw_values:
                point = _parse_point_pair(pair)
                if point is not None:
                    parsed_points.append(point)
        capped_points, points_truncated = _downsample_points(parsed_points)
        truncated = truncated or points_truncated
        min_val, max_val, last_val = _series_stats(capped_points)
        series_list.append(
            PromqlExploreSeries(
                name=_format_series_name(labels, query_hint=query_hint),
                labels=labels,
                points=capped_points,
                instant_value=last_val if include_instant else None,
                min_value=min_val,
                max_value=max_val,
                last_value=last_val,
            )
        )
    return (series_list, truncated)


def _parse_vector_results(
    raw_results: object,
    *,
    query_hint: str | None = None,
) -> tuple[list[PromqlExploreSeries], bool]:
    if not isinstance(raw_results, list):
        return ([], False)
    truncated = len(raw_results) > _MAX_EXPLORE_SERIES
    series_list: list[PromqlExploreSeries] = []
    for raw_item in raw_results[:_MAX_EXPLORE_SERIES]:
        item = _as_dict(raw_item)
        labels = _as_str_dict(item.get("metric"))
        pair = item.get("value")
        val = (
            _parse_finite_float(pair[1])
            if isinstance(pair, (list, tuple)) and len(pair) >= 2
            else None
        )
        series_list.append(
            PromqlExploreSeries(
                name=_format_series_name(labels, query_hint=query_hint),
                labels=labels,
                points=[],
                instant_value=val,
                min_value=val,
                max_value=val,
                last_value=val,
            )
        )
    return (series_list, truncated)


def _parse_scalar_result(raw_result: object) -> list[PromqlExploreSeries]:
    if not isinstance(raw_result, (list, tuple)) or len(raw_result) < 2:
        return []
    val = _parse_finite_float(raw_result[1])
    return [
        PromqlExploreSeries(
            name="scalar",
            labels={},
            points=[],
            instant_value=val,
            min_value=val,
            max_value=val,
            last_value=val,
        )
    ]


def _build_explore_series(
    payload: dict[str, Any],
    *,
    mode: PromqlExploreMode,
    query_hint: str | None = None,
) -> tuple[str, list[PromqlExploreSeries], bool]:
    data = _as_dict(payload.get("data"))
    default_type = "vector" if mode == "instant" else "matrix"
    result_type = str(data.get("resultType") or default_type)
    raw_result = data.get("result")
    if result_type == "matrix":
        series, truncated = _parse_matrix_results(
            raw_result,
            include_instant=(mode == "instant"),
            query_hint=query_hint,
        )
        return (result_type, series, truncated)
    if result_type == "scalar":
        return (result_type, _parse_scalar_result(raw_result), False)
    if result_type == "vector":
        series, truncated = _parse_vector_results(raw_result, query_hint=query_hint)
        return (result_type, series, truncated)
    return (result_type, [], False)


async def execute_promql_explore(
    request_json: PromJsonRequester,
    *,
    query: str,
    mode: PromqlExploreMode = "range",
    time_range: PromqlExploreRange = "1h",
    query_hint: str | None = None,
) -> PromqlExploreResponse:
    """Execute a read-only PromQL instant or range query and normalize results."""

    cleaned = _validate_explore_inputs(query, mode, time_range)
    t0 = time.perf_counter()
    if mode == "instant":
        payload = await request_json("/api/v1/query", {"query": cleaned})
    else:
        delta, step = _EXPLORE_RANGES[time_range]
        end_dt = datetime.now(UTC)
        start_dt = end_dt - delta
        payload = await request_json(
            "/api/v1/query_range",
            {
                "query": cleaned,
                "start": str(int(start_dt.timestamp())),
                "end": str(int(end_dt.timestamp())),
                "step": step,
            },
        )
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    result_type, series, truncated = _build_explore_series(
        payload,
        mode=mode,
        query_hint=query_hint,
    )
    return PromqlExploreResponse(
        configured=True,
        query=cleaned,
        mode=mode,
        range=time_range,
        result_type=result_type,
        duration_ms=duration_ms,
        truncated=truncated,
        series=series,
    )


def _parse_scrape_target(raw: object) -> ScrapeTargetItem | None:
    if not isinstance(raw, Mapping):
        return None
    labels = _as_str_dict(raw.get("labels"))
    raw_health = str(raw.get("health") or "").strip().lower()
    state: Literal["up", "down", "unknown"]
    if raw_health == "up":
        state = "up"
    elif raw_health == "down":
        state = "down"
    else:
        state = "unknown"
    return ScrapeTargetItem(
        job=labels.get("job") or str(raw.get("scrapePool") or ""),
        instance=labels.get("instance") or "",
        endpoint=sanitize_endpoint_url(str(raw.get("scrapeUrl") or "")),
        state=state,
        last_scrape_duration_ms=_parse_nonneg_ms(raw.get("lastScrapeDuration")),
        last_error=str(raw.get("lastError") or ""),
    )


async def fetch_scrape_targets(request_json: PromJsonRequester) -> ScrapeTargetsResponse:
    """Fetch and normalize active Prometheus scrape targets."""

    payload = await request_json("/api/v1/targets", {"state": "active"})
    data = _as_dict(payload.get("data"))
    raw_targets = data.get("activeTargets")
    targets: list[ScrapeTargetItem] = []
    if isinstance(raw_targets, list):
        for raw_target in raw_targets:
            parsed = _parse_scrape_target(raw_target)
            if parsed is not None:
                targets.append(parsed)
    targets.sort(key=lambda item: (_TARGET_STATE_ORDER[item.state], item.job, item.instance))
    up_count = sum(1 for item in targets if item.state == "up")
    down_count = sum(1 for item in targets if item.state == "down")
    return ScrapeTargetsResponse(
        configured=True,
        total=len(targets),
        up=up_count,
        down=down_count,
        targets=targets,
    )


def _parse_alerting_rule(group_name: str, rule: Mapping[str, Any]) -> PrometheusRuleItem:
    labels = _as_str_dict(rule.get("labels"))
    annotations = _as_str_dict(rule.get("annotations"))
    raw_state = str(rule.get("state") or "inactive").strip().lower()
    state: Literal["firing", "pending", "inactive"]
    if raw_state == "firing":
        state = "firing"
    elif raw_state == "pending":
        state = "pending"
    else:
        state = "inactive"
    alerts = rule.get("alerts")
    active_count = len(alerts) if isinstance(alerts, list) else 0
    rule_name = str(rule.get("name") or "")
    severity = labels.get("severity") or "none"
    is_meta = rule_name in _META_RULE_NAMES or severity.strip().lower() == "none"
    return PrometheusRuleItem(
        group=group_name,
        name=rule_name,
        kind="alerting",
        state=state,
        severity=severity,
        duration_seconds=_parse_nonneg_int(rule.get("duration")),
        active_count=active_count,
        expr=str(rule.get("query") or ""),
        summary=annotations.get("summary") or annotations.get("description") or "",
        health=str(rule.get("health") or "unknown"),
        evaluation_ms=_parse_nonneg_ms(rule.get("evaluationTime")),
        is_meta=is_meta,
    )


def _parse_recording_rule(group_name: str, rule: Mapping[str, Any]) -> PrometheusRuleItem:
    return PrometheusRuleItem(
        group=group_name,
        name=str(rule.get("name") or ""),
        kind="recording",
        state="recording",
        severity="",
        duration_seconds=0,
        active_count=0,
        expr=str(rule.get("query") or ""),
        summary="",
        health=str(rule.get("health") or "unknown"),
        evaluation_ms=_parse_nonneg_ms(rule.get("evaluationTime")),
    )


def _parse_rules_groups(raw_groups: object) -> tuple[int, list[PrometheusRuleItem]]:
    if not isinstance(raw_groups, list):
        return (0, [])
    groups_count = 0
    items: list[PrometheusRuleItem] = []
    for raw_group in raw_groups:
        if not isinstance(raw_group, Mapping):
            continue
        groups_count += 1
        group_name = str(raw_group.get("name") or "")
        raw_rules = raw_group.get("rules")
        if not isinstance(raw_rules, list):
            continue
        for raw_rule in raw_rules:
            if not isinstance(raw_rule, Mapping):
                continue
            rule_type = str(raw_rule.get("type") or "").strip().lower()
            if rule_type == "alerting":
                items.append(_parse_alerting_rule(group_name, raw_rule))
            elif rule_type == "recording":
                items.append(_parse_recording_rule(group_name, raw_rule))
    return (groups_count, items)


async def fetch_prometheus_rules(request_json: PromJsonRequester) -> PrometheusRulesResponse:
    """Fetch and summarize Prometheus alerting and recording rule groups."""

    payload = await request_json("/api/v1/rules", None)
    data = _as_dict(payload.get("data"))
    groups_count, rules = _parse_rules_groups(data.get("groups"))
    rules.sort(
        key=lambda item: (
            0 if item.kind == "alerting" else 1,
            1 if item.is_meta else 0,
            _RULE_STATE_ORDER[item.state],
            item.group,
            item.name,
        )
    )
    firing_count = sum(1 for item in rules if item.state == "firing" and not item.is_meta)
    meta_firing_count = sum(1 for item in rules if item.state == "firing" and item.is_meta)
    pending_count = sum(1 for item in rules if item.state == "pending")
    healthy_count = sum(1 for item in rules if item.kind == "alerting" and item.state == "inactive")
    recording_count = sum(1 for item in rules if item.kind == "recording")
    return PrometheusRulesResponse(
        configured=True,
        groups_count=groups_count,
        firing_count=firing_count,
        meta_firing_count=meta_firing_count,
        pending_count=pending_count,
        healthy_count=healthy_count,
        recording_count=recording_count,
        rules=rules,
    )
