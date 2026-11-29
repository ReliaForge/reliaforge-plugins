"""Loki log enrichment: level extraction, trace_id detection, and volume bucketing."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

_LEVEL_ALIASES: dict[str, str] = {
    "error": "error",
    "err": "error",
    "fatal": "error",
    "critical": "error",
    "crit": "error",
    "panic": "error",
    "emerg": "error",
    "warn": "warn",
    "warning": "warn",
    "info": "info",
    "notice": "info",
    "debug": "debug",
    "trace": "debug",
}
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_LABEL_LEVEL_KEYS = ("level", "detected_level", "severity")
_JSON_LEVEL_KEYS = ("level", "severity", "lvl")
_LOGFMT_LEVEL_RE = re.compile(
    r"(?:^|[\s,])(?:level|lvl|severity)=['\"]?([A-Za-z]+)['\"]?(?=$|[\s,])",
    re.IGNORECASE,
)
_UPPER_TEXT_LEVEL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(ERROR|FATAL|CRITICAL|CRIT|WARN|WARNING|INFO|DEBUG)(?![A-Za-z0-9_])"
)
_FALLBACK_TEXT_LEVEL_RE = re.compile(
    r"(?:^\s*(error|fatal|critical|crit|warn|warning|info|debug)(?=\s*:|\s|$)"
    r"|\[\s*(error|fatal|critical|crit|warn|warning|info|debug)\s*\])",
    re.IGNORECASE,
)
_TRACE_ID_LABEL_KEYS = ("trace_id", "traceId", "traceID", "traceid")
_TRACE_ID_HEX_RE = re.compile(r"^[0-9a-fA-F]{16,32}$")
_LINE_TRACE_ID_RE = re.compile(r"""(?i)\btrace[_-]?id["'=: \t]+([0-9a-fA-F]{16,32})\b""")


class LogVolumeBucket(BaseModel):
    """Single histogram bucket summarizing log counts by severity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: int
    end_timestamp: int | None = None
    total: int
    error: int
    warn: int
    info: int


def normalize_log_level(raw: str | None) -> str | None:
    """Normalize log severity strings to error, warn, info, debug, or None."""

    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    return _LEVEL_ALIASES.get(cleaned)


def _strip_ansi(line: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", line)


def _parse_json_mapping(stripped_line: str) -> dict[str, Any] | None:
    candidate = stripped_line.lstrip()
    if not candidate.startswith("{"):
        return None
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_level_from_labels(labels: Mapping[str, str]) -> str | None:
    for key in _LABEL_LEVEL_KEYS:
        normalized = normalize_log_level(labels.get(key))
        if normalized is not None:
            return normalized
    return None


def _extract_level_from_json(parsed: Mapping[str, Any]) -> str | None:
    for key in _JSON_LEVEL_KEYS:
        raw_value = parsed.get(key)
        if isinstance(raw_value, str):
            normalized = normalize_log_level(raw_value)
            if normalized is not None:
                return normalized
    return None


def _extract_level_from_line(stripped_line: str) -> str | None:
    parsed_json = _parse_json_mapping(stripped_line)
    if parsed_json is not None:
        json_level = _extract_level_from_json(parsed_json)
        if json_level is not None:
            return json_level
    logfmt_match = _LOGFMT_LEVEL_RE.search(stripped_line)
    if logfmt_match is not None:
        logfmt_level = normalize_log_level(logfmt_match.group(1))
        if logfmt_level is not None:
            return logfmt_level
    upper_match = _UPPER_TEXT_LEVEL_RE.search(stripped_line)
    if upper_match is not None:
        return normalize_log_level(upper_match.group(1))
    fallback_match = _FALLBACK_TEXT_LEVEL_RE.search(stripped_line)
    if fallback_match is not None:
        token = fallback_match.group(1) or fallback_match.group(2)
        return normalize_log_level(token)
    return None


def extract_log_level(labels: Mapping[str, str], line: str) -> str | None:
    """Extract normalized log severity from stream labels or ANSI-stripped log line."""

    from_labels = _extract_level_from_labels(labels)
    if from_labels is not None:
        return from_labels
    return _extract_level_from_line(_strip_ansi(line))


def _valid_trace_id_hex(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if _TRACE_ID_HEX_RE.fullmatch(cleaned) is None:
        return None
    return cleaned.lower()


def extract_trace_id(labels: Mapping[str, str], line: str) -> str | None:
    """Extract lowercase 16-32 char hex trace_id from labels, JSON fields, or log text."""

    for key in _TRACE_ID_LABEL_KEYS:
        matched = _valid_trace_id_hex(labels.get(key))
        if matched is not None:
            return matched
    stripped = _strip_ansi(line)
    parsed_json = _parse_json_mapping(stripped)
    if parsed_json is not None:
        for key in _TRACE_ID_LABEL_KEYS:
            matched = _valid_trace_id_hex(parsed_json.get(key))
            if matched is not None:
                return matched
    regex_match = _LINE_TRACE_ID_RE.search(stripped)
    if regex_match is not None:
        return regex_match.group(1).lower()
    return None


def build_loki_volume_query(logql_query: str, *, step_seconds: int) -> str:
    """Wrap a LogQL selector/pipeline query into a detected_level count_over_time query."""

    safe_step = max(1, step_seconds)
    return f"sum by (detected_level) (count_over_time({logql_query.strip()}[{safe_step}s]))"


def _bucket_index(
    ts_seconds: float,
    *,
    start_ts: int,
    end_ts: int,
    bucket_count: int,
) -> int:
    if end_ts <= start_ts or bucket_count <= 1:
        return 0
    span = end_ts - start_ts
    raw_idx = int(((ts_seconds - start_ts) / span) * bucket_count)
    return max(0, min(bucket_count - 1, raw_idx))


def _new_bucket_grid(start_ts: int, end_ts: int, bucket_count: int) -> list[list[int]]:
    count = max(1, bucket_count)
    span = max(0, end_ts - start_ts)
    return [[start_ts + int((idx * span) / count), 0, 0, 0] for idx in range(count)]


def _add_bucket_count(
    grid: list[list[int]],
    index: int,
    normalized_level: str | None,
    count: int,
) -> None:
    if count <= 0:
        return
    bucket = grid[index]
    if normalized_level == "error":
        bucket[1] += count
    elif normalized_level == "warn":
        bucket[2] += count
    else:
        bucket[3] += count


def _compute_bucket_ends(
    grid: list[list[int]],
    *,
    start_ts: int,
    end_ts: int,
    step_seconds: int | None,
    include_end_timestamp: bool,
) -> list[int] | None:
    if not include_end_timestamp and step_seconds is None:
        return None
    if step_seconds is not None and step_seconds > 0:
        return [row[0] + step_seconds for row in grid]
    count = max(1, len(grid))
    span = max(0, end_ts - start_ts)
    if span == 0:
        return [row[0] + 1 for row in grid]
    return [
        max(row[0] + 1, start_ts + int(((idx + 1) * span) / count)) for idx, row in enumerate(grid)
    ]


def _to_volume_buckets(
    grid: list[list[int]],
    *,
    bucket_ends: Sequence[int] | None = None,
) -> list[LogVolumeBucket]:
    return [
        LogVolumeBucket(
            timestamp=ts,
            end_timestamp=bucket_ends[idx] if bucket_ends is not None else None,
            total=err_count + warn_count + info_count,
            error=err_count,
            warn=warn_count,
            info=info_count,
        )
        for idx, (ts, err_count, warn_count, info_count) in enumerate(grid)
    ]


def _parse_matrix_count(raw_val: object) -> int:
    if raw_val is None or isinstance(raw_val, bool):
        return 0
    try:
        numeric = float(str(raw_val))
    except ValueError:
        return 0
    if not math.isfinite(numeric) or numeric <= 0:
        return 0
    return round(numeric)


def _parse_matrix_ts(raw_ts: object) -> float | None:
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    try:
        ts_val = float(str(raw_ts))
    except ValueError:
        return None
    return ts_val if math.isfinite(ts_val) else None


def _accumulate_matrix_series(
    grid: list[list[int]],
    series: object,
    *,
    start_ts: int,
    end_ts: int,
    bucket_count: int,
) -> None:
    if not isinstance(series, Mapping):
        return
    metric = series.get("metric")
    level_raw = (
        metric.get("detected_level") or metric.get("level") if isinstance(metric, Mapping) else None
    )
    level = normalize_log_level(str(level_raw) if level_raw is not None else None)
    values = series.get("values")
    if not isinstance(values, list):
        return
    for pair in values:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        ts_sec = _parse_matrix_ts(pair[0])
        point_count = _parse_matrix_count(pair[1])
        if ts_sec is None or point_count <= 0:
            continue
        idx = _bucket_index(ts_sec, start_ts=start_ts, end_ts=end_ts, bucket_count=bucket_count)
        _add_bucket_count(grid, idx, level, point_count)


def parse_loki_volume_matrix(
    payload: Mapping[str, Any],
    *,
    start_ts: int,
    end_ts: int,
    bucket_count: int = 24,
    step_seconds: int | None = None,
    include_end_timestamp: bool = False,
) -> list[LogVolumeBucket] | None:
    """Parse a Loki matrix query_range response into equal time-window histogram buckets."""

    data = payload.get("data")
    if not isinstance(data, Mapping) or data.get("resultType") != "matrix":
        return None
    count = max(1, bucket_count)
    grid = _new_bucket_grid(start_ts, end_ts, count)
    series_list = data.get("result")
    if isinstance(series_list, list):
        for series in series_list:
            _accumulate_matrix_series(
                grid,
                series,
                start_ts=start_ts,
                end_ts=end_ts,
                bucket_count=count,
            )
    bucket_ends = _compute_bucket_ends(
        grid,
        start_ts=start_ts,
        end_ts=end_ts,
        step_seconds=step_seconds,
        include_end_timestamp=include_end_timestamp,
    )
    return _to_volume_buckets(grid, bucket_ends=bucket_ends)


def bucket_log_entries(
    entries_with_ts_ns: Sequence[tuple[int, str | None]],
    *,
    start_ts: int,
    end_ts: int,
    bucket_count: int = 24,
    step_seconds: int | None = None,
    include_end_timestamp: bool = False,
) -> list[LogVolumeBucket]:
    """Deterministically bucket (ts_ns, level) entries across [start_ts, end_ts]."""

    count = max(1, bucket_count)
    grid = _new_bucket_grid(start_ts, end_ts, count)
    for ts_ns, raw_level in entries_with_ts_ns:
        ts_sec = ts_ns / 1_000_000_000.0
        idx = _bucket_index(ts_sec, start_ts=start_ts, end_ts=end_ts, bucket_count=count)
        _add_bucket_count(grid, idx, normalize_log_level(raw_level), 1)
    bucket_ends = _compute_bucket_ends(
        grid,
        start_ts=start_ts,
        end_ts=end_ts,
        step_seconds=step_seconds,
        include_end_timestamp=include_end_timestamp,
    )
    return _to_volume_buckets(grid, bucket_ends=bucket_ends)
