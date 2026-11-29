"""Safe parameterized Loki LogQL builder (prevents label/regex injection)."""

from __future__ import annotations

import re
from datetime import timedelta

ALLOWED_LOG_RANGES: dict[str, timedelta] = {
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}

LABEL_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def escape_logql_literal(value: str) -> str:
    """Escape backslashes, quotes, and control chars inside LogQL double-quoted strings."""

    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


_DETECTED_LEVEL_FILTERS: dict[str, str] = {
    "errors_warnings": '| detected_level=~"(?i)(error|err|fatal|critical|warn|warning)"',
    "error": '| detected_level=~"(?i)(error|err|fatal|critical)"',
    "warn": '| detected_level=~"(?i)(warn|warning)"',
    "info": '| detected_level=~"(?i)info"',
    "debug": '| detected_level=~"(?i)debug"',
}
_NOISE_EXCLUSION_PIPELINE = '!= "kube-probe" != "/loki/api/v1/push" !~ "\\\\s(200|204)\\\\s"'


def _append_level_matcher_or_filter(
    matchers: list[str],
    pipeline_stages: list[str],
    level: str | None,
    *,
    level_in_stream_labels: bool,
) -> None:
    if level is None:
        return
    cleaned = level.strip()
    if not cleaned:
        return
    lower = cleaned.lower()
    if level_in_stream_labels:
        if lower == "errors_warnings":
            matchers.append('level=~"(?i)(error|err|fatal|critical|warn|warning)"')
        else:
            matchers.append(f'level="{escape_logql_literal(cleaned)}"')
        return
    preset = _DETECTED_LEVEL_FILTERS.get(lower)
    if preset is not None:
        pipeline_stages.append(preset)
    else:
        pipeline_stages.append(f'| detected_level="{escape_logql_literal(cleaned)}"')


def build_logql_query(
    *,
    namespace: str | None = None,
    app: str | None = None,
    pod: str | None = None,
    level: str | None = None,
    search: str | None = None,
    level_in_stream_labels: bool = False,
    exclude_noise: bool = False,
) -> str:
    """Build a strictly parameterized LogQL query supporting Loki 3.x detected_level."""

    matchers: list[str] = []
    for label, raw_value in (
        ("namespace", namespace),
        ("app", app),
        ("pod", pod),
    ):
        if raw_value is None:
            continue
        cleaned = raw_value.strip()
        if cleaned:
            matchers.append(f'{label}="{escape_logql_literal(cleaned)}"')

    metadata_stages: list[str] = []
    _append_level_matcher_or_filter(
        matchers,
        metadata_stages,
        level,
        level_in_stream_labels=level_in_stream_labels,
    )

    selector = f"{{{','.join(matchers)}}}" if matchers else '{namespace!=""}'
    line_stages: list[str] = []
    cleaned_search = search.strip() if search is not None else ""
    if cleaned_search:
        line_stages.append(f'|= "{escape_logql_literal(cleaned_search)}"')
    if exclude_noise:
        line_stages.append(_NOISE_EXCLUSION_PIPELINE)

    stages = [*line_stages, *metadata_stages]
    if not stages:
        return selector
    return f"{selector} {' '.join(stages)}"
