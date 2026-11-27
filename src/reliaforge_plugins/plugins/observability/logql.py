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


def build_logql_query(
    *,
    namespace: str | None = None,
    app: str | None = None,
    pod: str | None = None,
    level: str | None = None,
    search: str | None = None,
) -> str:
    """Build a strictly literal LogQL query without regex injection."""

    matchers: list[str] = []
    for label, raw_value in (
        ("namespace", namespace),
        ("app", app),
        ("pod", pod),
        ("level", level),
    ):
        if raw_value is None:
            continue
        cleaned = raw_value.strip()
        if cleaned:
            matchers.append(f'{label}="{escape_logql_literal(cleaned)}"')

    selector = f"{{{','.join(matchers)}}}" if matchers else '{namespace!=""}'
    if search is None:
        return selector
    cleaned_search = search.strip()
    if not cleaned_search:
        return selector
    return f'{selector} |= "{escape_logql_literal(cleaned_search)}"'
