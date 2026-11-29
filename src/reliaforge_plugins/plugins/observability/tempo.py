"""Tempo TraceQL query builder, search parser, and OTLP trace waterfall parser."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

TraceStatusFilter = Literal["all", "error", "ok"]
TraceTimeRange = Literal["15m", "1h", "6h", "24h"]

_TIME_RANGE_SECONDS: dict[str, int] = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "6h": 6 * 60 * 60,
    "24h": 24 * 60 * 60,
}
_HEX_ID_16_OR_32_RE = re.compile(r"^[0-9a-fA-F]{16}$|^[0-9a-fA-F]{32}$")
_TRACE_ID_RE = re.compile(r"^[0-9a-fA-F]{16,32}$")
_SENSITIVE_KEY_MARKERS = (
    "authorization",
    "cookie",
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "api-key",
    "credential",
)
_MAX_SPAN_ATTRIBUTES = 64
_MAX_ATTR_VALUE_LEN = 256
_SCALAR_VALUE_KEYS = ("stringValue", "intValue", "doubleValue", "bytesValue")


class TraceServicesResponse(BaseModel):
    """Available Tempo service.name tag values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    services: list[str]


class TraceSummaryItem(BaseModel):
    """Normalized trace search result summary row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    trace_id: str
    root_service: str
    root_operation: str
    start_time: str
    duration_ms: float
    span_count: int
    error_count: int


class TraceSearchResponse(BaseModel):
    """Tempo TraceQL search response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    traces: list[TraceSummaryItem]


class TraceSpanItem(BaseModel):
    """Normalized trace span positioned for waterfall rendering."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    span_id: str
    parent_span_id: str | None
    depth: int
    service_name: str
    operation_name: str
    start_offset_ms: float
    duration_ms: float
    status: Literal["ok", "error", "unset"]
    status_message: str
    attributes: dict[str, str]
    k8s_namespace: str | None = None
    k8s_pod: str | None = None


class TraceDetailResponse(BaseModel):
    """Parsed trace waterfall detail payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    trace_id: str
    start_time: str
    duration_ms: float
    span_count: int
    error_count: int
    services: list[str]
    spans: list[TraceSpanItem]


@dataclass(frozen=True)
class _ParsedSpan:
    index: int
    span_id: str
    parent_span_id: str | None
    service_name: str
    operation_name: str
    start_ns: int
    end_ns: int
    status: Literal["ok", "error", "unset"]
    status_message: str
    attributes: dict[str, str]
    k8s_namespace: str | None
    k8s_pod: str | None


def parse_tempo_services(payload: Mapping[str, Any]) -> list[str]:
    """Parse Tempo v1 string or v2 typed tagValues into sorted unique service names."""

    raw_values = payload.get("tagValues")
    if not isinstance(raw_values, list):
        return []
    services: set[str] = set()
    for item in raw_values:
        if isinstance(item, str):
            cleaned = item.strip()
        elif isinstance(item, Mapping):
            raw_val = item.get("value")
            cleaned = str(raw_val).strip() if raw_val is not None else ""
        else:
            cleaned = ""
        if cleaned:
            services.add(cleaned)
    return sorted(services)


def _try_b64_hex(value: str, *, urlsafe: bool) -> str | None:
    if urlsafe and ("+" in value or "/" in value):
        return None
    try:
        decoded = (
            base64.b64decode(value, altchars=b"-_", validate=True)
            if urlsafe
            else base64.b64decode(value, validate=True)
        )
    except (binascii.Error, ValueError):
        return None
    if len(decoded) in {8, 16}:
        return decoded.hex()
    return None


def decode_otlp_id(raw: object) -> str:
    """Decode an OTLP traceId/spanId from hex or base64 (standard/urlsafe) to lowercase hex."""

    if raw is None:
        return ""
    cleaned = raw.strip() if isinstance(raw, str) else str(raw).strip()
    if not cleaned:
        return ""
    if _HEX_ID_16_OR_32_RE.fullmatch(cleaned) is not None:
        return cleaned.lower()
    decoded = _try_b64_hex(cleaned, urlsafe=False)
    if decoded is not None:
        return decoded
    decoded = _try_b64_hex(cleaned, urlsafe=True)
    if decoded is not None:
        return decoded
    return cleaned


def validate_trace_id(trace_id: str) -> str:
    """Validate and normalize a 16-to-32 character hexadecimal trace identifier."""

    cleaned = trace_id.strip()
    if _TRACE_ID_RE.fullmatch(cleaned) is None:
        raise ValueError("Invalid trace_id format")
    return cleaned.lower()


def _escape_traceql_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _build_traceql_query(
    service: str | None,
    status_filter: TraceStatusFilter,
) -> str | None:
    parts: list[str] = []
    if service is not None:
        cleaned_service = service.strip()
        if cleaned_service:
            parts.append(f'resource.service.name="{_escape_traceql_string(cleaned_service)}"')
    if status_filter == "error":
        parts.append("status=error")
    elif status_filter == "ok":
        parts.append("status!=error")
    if not parts:
        return None
    return "{ " + " && ".join(parts) + " }"


def build_tempo_search_params(
    *,
    service: str | None = None,
    status_filter: TraceStatusFilter = "all",
    min_duration_ms: int | None = None,
    max_duration_ms: int | None = None,
    time_range: TraceTimeRange = "1h",
    limit: int = 20,
    now_seconds: int | None = None,
) -> dict[str, str]:
    """Build bounded query parameters and escaped TraceQL filters for Tempo /api/search."""

    delta_seconds = _TIME_RANGE_SECONDS.get(time_range)
    if delta_seconds is None:
        raise ValueError(f"Unsupported trace time_range: {time_range}")
    end = int(datetime.now(UTC).timestamp()) if now_seconds is None else now_seconds
    start = end - delta_seconds
    clamped_limit = max(1, min(100, limit))
    params: dict[str, str] = {
        "start": str(start),
        "end": str(end),
        "limit": str(clamped_limit),
    }
    if min_duration_ms is not None and min_duration_ms >= 0:
        params["minDuration"] = f"{min_duration_ms}ms"
    if max_duration_ms is not None and max_duration_ms >= 0:
        params["maxDuration"] = f"{max_duration_ms}ms"
    query = _build_traceql_query(service, status_filter)
    if query is not None:
        params["q"] = query
    return params


def _parse_int_ns(raw: object) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    try:
        value = int(str(raw).strip())
    except ValueError:
        return 0
    return max(0, value)


def _format_unix_nano_iso(raw: object) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    try:
        ns = int(cleaned)
    except ValueError:
        return ""
    if ns < 0:
        return ""
    seconds, rem_ns = divmod(ns, 1_000_000_000)
    try:
        dt = datetime.fromtimestamp(seconds, tz=UTC).replace(microsecond=rem_ns // 1000)
    except (OSError, OverflowError, ValueError):
        return ""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_span_status(raw_status: object) -> tuple[Literal["ok", "error", "unset"], str]:
    if not isinstance(raw_status, Mapping):
        return ("unset", "")
    raw_code = raw_status.get("code")
    message = str(raw_status.get("message") or "")
    if not isinstance(raw_code, bool):
        code_text = str(raw_code).strip().upper() if raw_code is not None else ""
        if raw_code == 2 or code_text in {"2", "STATUS_CODE_ERROR", "ERROR"}:
            return ("error", message)
        if raw_code == 1 or code_text in {"1", "STATUS_CODE_OK", "OK"}:
            return ("ok", message)
    return ("unset", message)


def _is_error_search_span(span: Mapping[str, Any]) -> bool:
    raw_status = span.get("status")
    if isinstance(raw_status, str) and raw_status.strip().upper() in {
        "ERROR",
        "STATUS_CODE_ERROR",
        "2",
    }:
        return True
    if _parse_span_status(raw_status)[0] == "error":
        return True
    attrs = _extract_otlp_attributes(span.get("attributes"))
    if attrs.get("error", "").lower() == "true":
        return True
    status_attr = attrs.get("status.code") or attrs.get("otel.status_code") or ""
    return status_attr.upper() == "ERROR"


def _collect_span_sets(item: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_sets = item.get("spanSets")
    if isinstance(raw_sets, list):
        sets = [entry for entry in raw_sets if isinstance(entry, Mapping)]
        if sets:
            return sets
    raw_single = item.get("spanSet")
    if isinstance(raw_single, Mapping):
        return [raw_single]
    return []


def _accumulate_span_set(
    span_set: Mapping[str, Any],
    seen_ids: set[str],
) -> tuple[int, int, int]:
    raw_matched = span_set.get("matched")
    matched = (
        max(0, raw_matched)
        if isinstance(raw_matched, int) and not isinstance(raw_matched, bool)
        else 0
    )
    spans = span_set.get("spans")
    if not isinstance(spans, list):
        return (matched, 0, 0)
    rows = 0
    errors = 0
    for raw_span in spans:
        if not isinstance(raw_span, Mapping):
            continue
        span_id = decode_otlp_id(raw_span.get("spanID") or raw_span.get("spanId"))
        if span_id:
            if span_id in seen_ids:
                continue
            seen_ids.add(span_id)
        rows += 1
        if _is_error_search_span(raw_span):
            errors += 1
    return (matched, rows, errors)


def _extract_search_span_counts(item: Mapping[str, Any]) -> tuple[int, int]:
    span_sets = _collect_span_sets(item)
    if not span_sets:
        return (1, 0)
    matched_total = 0
    span_rows = 0
    error_count = 0
    seen_ids: set[str] = set()
    for span_set in span_sets:
        matched, rows, errors = _accumulate_span_set(span_set, seen_ids)
        matched_total += matched
        span_rows += rows
        error_count += errors
    span_count = max(matched_total, span_rows)
    if span_count <= 0:
        return (1, error_count)
    return (span_count, error_count)


def _parse_duration_ms(raw: object) -> float:
    if raw is None or isinstance(raw, bool):
        return 0.0
    try:
        value = float(str(raw))
    except ValueError:
        return 0.0
    return round(max(0.0, value), 3)


def parse_tempo_search(payload: Mapping[str, Any]) -> list[TraceSummaryItem]:
    """Parse Tempo /api/search response traces into normalized summary items."""

    raw_traces = payload.get("traces")
    if not isinstance(raw_traces, list):
        return []
    items: list[TraceSummaryItem] = []
    for raw_item in raw_traces:
        if not isinstance(raw_item, Mapping):
            continue
        trace_id = decode_otlp_id(raw_item.get("traceID") or raw_item.get("traceId"))
        if not trace_id:
            continue
        span_count, error_count = _extract_search_span_counts(raw_item)
        items.append(
            TraceSummaryItem(
                trace_id=trace_id,
                root_service=str(raw_item.get("rootServiceName") or ""),
                root_operation=str(raw_item.get("rootTraceName") or ""),
                start_time=_format_unix_nano_iso(raw_item.get("startTimeUnixNano")),
                duration_ms=_parse_duration_ms(raw_item.get("durationMs")),
                span_count=span_count,
                error_count=error_count,
            )
        )
    return items


def _extract_kvlist(raw_kvlist: object) -> dict[str, Any]:
    if not isinstance(raw_kvlist, Mapping):
        return {}
    values = raw_kvlist.get("values")
    if not isinstance(values, list):
        return {}
    result: dict[str, Any] = {}
    for entry in values:
        if not isinstance(entry, Mapping):
            continue
        key = str(entry.get("key") or "")
        if key:
            result[key] = _extract_any_value(entry.get("value"))
    return result


def _extract_array(raw_array: object) -> list[Any]:
    if not isinstance(raw_array, Mapping):
        return []
    values = raw_array.get("values")
    if not isinstance(values, list):
        return []
    return [_extract_any_value(item) for item in values]


def _extract_any_value(raw_value: object) -> Any:
    if not isinstance(raw_value, Mapping):
        return "" if raw_value is None else raw_value
    for key in _SCALAR_VALUE_KEYS:
        if key in raw_value and raw_value[key] is not None:
            return str(raw_value[key])
    if "boolValue" in raw_value and raw_value["boolValue"] is not None:
        return bool(raw_value["boolValue"])
    if "arrayValue" in raw_value:
        return _extract_array(raw_value["arrayValue"])
    if "kvlistValue" in raw_value:
        return _extract_kvlist(raw_value["kvlistValue"])
    return ""


def _format_attr_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return "" if value is None else str(value)


def _extract_otlp_attributes(raw_attrs: object) -> dict[str, str]:
    attrs: dict[str, str] = {}
    if isinstance(raw_attrs, Mapping):
        for raw_key, raw_val in raw_attrs.items():
            key = str(raw_key).strip()
            if key:
                attrs[key] = _format_attr_value(_extract_any_value(raw_val))
        return attrs
    if not isinstance(raw_attrs, list):
        return attrs
    for item in raw_attrs:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("key") or "").strip()
        if key:
            attrs[key] = _format_attr_value(_extract_any_value(item.get("value")))
    return attrs


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


def _sanitize_span_attributes(raw_attrs: dict[str, str]) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for key, value in raw_attrs.items():
        if len(sanitized) >= _MAX_SPAN_ATTRIBUTES and key not in sanitized:
            break
        if _is_sensitive_key(key):
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = value[:_MAX_ATTR_VALUE_LEN]
    return sanitized


def _extract_k8s_context(
    resource_attrs: dict[str, str],
    span_attrs: dict[str, str],
) -> tuple[str | None, str | None]:
    namespace = (
        span_attrs.get("k8s.namespace.name")
        or resource_attrs.get("k8s.namespace.name")
        or span_attrs.get("service.namespace")
        or resource_attrs.get("service.namespace")
        or ""
    ).strip()
    pod = (span_attrs.get("k8s.pod.name") or resource_attrs.get("k8s.pod.name") or "").strip()
    return (namespace or None, pod or None)


def _extract_batches(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_batches = payload.get("batches")
    if not isinstance(raw_batches, list) or not raw_batches:
        raw_batches = payload.get("resourceSpans")
    if not isinstance(raw_batches, list):
        return []
    return [batch for batch in raw_batches if isinstance(batch, Mapping)]


def _extract_scope_spans(batch: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_scopes = batch.get("scopeSpans")
    if not isinstance(raw_scopes, list) or not raw_scopes:
        raw_scopes = batch.get("instrumentationLibrarySpans")
    if not isinstance(raw_scopes, list):
        return []
    return [scope for scope in raw_scopes if isinstance(scope, Mapping)]


def _build_parsed_span(
    raw_span: Mapping[str, Any],
    *,
    index: int,
    resource_attrs: dict[str, str],
    service_name: str,
) -> _ParsedSpan:
    span_id = decode_otlp_id(raw_span.get("spanId") or raw_span.get("spanID"))
    if not span_id:
        span_id = f"span-{index}"
    parent_id = decode_otlp_id(raw_span.get("parentSpanId") or raw_span.get("parentSpanID"))
    span_attrs = _extract_otlp_attributes(raw_span.get("attributes"))
    k8s_ns, k8s_pod = _extract_k8s_context(resource_attrs, span_attrs)
    status, status_message = _parse_span_status(raw_span.get("status"))
    start_ns = _parse_int_ns(raw_span.get("startTimeUnixNano"))
    end_ns = _parse_int_ns(raw_span.get("endTimeUnixNano"))
    return _ParsedSpan(
        index=index,
        span_id=span_id,
        parent_span_id=parent_id or None,
        service_name=service_name,
        operation_name=str(raw_span.get("name") or ""),
        start_ns=start_ns,
        end_ns=max(start_ns, end_ns),
        status=status,
        status_message=status_message,
        attributes=_sanitize_span_attributes(span_attrs),
        k8s_namespace=k8s_ns,
        k8s_pod=k8s_pod,
    )


def _collect_parsed_spans(payload: Mapping[str, Any]) -> list[_ParsedSpan]:
    collected: list[_ParsedSpan] = []
    for batch in _extract_batches(payload):
        resource = batch.get("resource")
        resource_attrs = (
            _extract_otlp_attributes(resource.get("attributes"))
            if isinstance(resource, Mapping)
            else {}
        )
        service_name = resource_attrs.get("service.name", "").strip() or "unknown"
        for scope in _extract_scope_spans(batch):
            raw_spans = scope.get("spans")
            if not isinstance(raw_spans, list):
                continue
            for raw_span in raw_spans:
                if not isinstance(raw_span, Mapping):
                    continue
                collected.append(
                    _build_parsed_span(
                        raw_span,
                        index=len(collected),
                        resource_attrs=resource_attrs,
                        service_name=service_name,
                    )
                )
    return collected


def _build_span_tree(
    spans: list[_ParsedSpan],
) -> tuple[list[int], dict[int, list[int]]]:
    id_to_idx: dict[str, int] = {}
    for span in spans:
        if span.span_id not in id_to_idx:
            id_to_idx[span.span_id] = span.index
    roots: list[int] = []
    children: dict[int, list[int]] = {}
    for span in spans:
        parent_idx = id_to_idx.get(span.parent_span_id) if span.parent_span_id else None
        if parent_idx is None or parent_idx == span.index:
            roots.append(span.index)
        else:
            children.setdefault(parent_idx, []).append(span.index)

    def _sort_key(idx: int) -> tuple[int, int, int]:
        return (spans[idx].start_ns, spans[idx].end_ns, idx)

    roots.sort(key=_sort_key)
    for child_list in children.values():
        child_list.sort(key=_sort_key)
    return (roots, children)


def _traverse_dfs(
    seeds: list[int],
    children: dict[int, list[int]],
    visited: set[int],
    ordered: list[tuple[int, int]],
) -> None:
    stack: list[tuple[int, int]] = [(idx, 0) for idx in reversed(seeds)]
    while stack:
        current, depth = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        ordered.append((current, depth))
        for child in reversed(children.get(current, [])):
            if child not in visited:
                stack.append((child, depth + 1))


def _order_spans_dfs(spans: list[_ParsedSpan]) -> list[tuple[_ParsedSpan, int]]:
    roots, children = _build_span_tree(spans)
    visited: set[int] = set()
    ordered: list[tuple[int, int]] = []
    _traverse_dfs(roots, children, visited, ordered)
    if len(visited) < len(spans):
        remaining = sorted(
            (span.index for span in spans if span.index not in visited),
            key=lambda idx: (spans[idx].start_ns, spans[idx].end_ns, idx),
        )
        for idx in remaining:
            if idx not in visited:
                _traverse_dfs([idx], children, visited, ordered)
    return [(spans[idx], depth) for idx, depth in ordered]


def parse_tempo_trace(trace_id: str, payload: Mapping[str, Any]) -> TraceDetailResponse:
    """Parse Tempo OTLP JSON (batches or resourceSpans) into a depth-first waterfall."""

    normalized_trace_id = decode_otlp_id(trace_id)
    parsed_spans = _collect_parsed_spans(payload)
    if not parsed_spans:
        return TraceDetailResponse(
            trace_id=normalized_trace_id,
            start_time="",
            duration_ms=0.0,
            span_count=0,
            error_count=0,
            services=[],
            spans=[],
        )

    positive_starts = [span.start_ns for span in parsed_spans if span.start_ns > 0]
    trace_start_ns = min(positive_starts) if positive_starts else 0
    trace_end_ns = max(max(span.end_ns, span.start_ns) for span in parsed_spans)
    ordered = _order_spans_dfs(parsed_spans)

    span_items = [
        TraceSpanItem(
            span_id=span.span_id,
            parent_span_id=span.parent_span_id,
            depth=depth,
            service_name=span.service_name,
            operation_name=span.operation_name,
            start_offset_ms=round(max(0.0, (span.start_ns - trace_start_ns) / 1_000_000.0), 3),
            duration_ms=round(max(0.0, (span.end_ns - span.start_ns) / 1_000_000.0), 3),
            status=span.status,
            status_message=span.status_message,
            attributes=span.attributes,
            k8s_namespace=span.k8s_namespace,
            k8s_pod=span.k8s_pod,
        )
        for span, depth in ordered
    ]

    return TraceDetailResponse(
        trace_id=normalized_trace_id,
        start_time=_format_unix_nano_iso(trace_start_ns) if trace_start_ns > 0 else "",
        duration_ms=round(max(0.0, (trace_end_ns - trace_start_ns) / 1_000_000.0), 3),
        span_count=len(span_items),
        error_count=sum(1 for span in span_items if span.status == "error"),
        services=sorted({span.service_name for span in span_items}),
        spans=span_items,
    )
