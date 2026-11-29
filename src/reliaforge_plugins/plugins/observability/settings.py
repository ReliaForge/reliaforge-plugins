"""Validated runtime settings for the observability plugin."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import Field, field_validator
from reliaforge.plugins.settings import PluginSettings

_HUBBLE_SCHEMES = frozenset({"tcp", "grpc", "grpcs", "http", "https"})


def _normalize_optional_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must use http or https with a valid host")
    return cleaned.rstrip("/")


def _normalize_optional_hubble_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        return None
    has_scheme = "://" in cleaned
    candidate = cleaned if has_scheme else f"grpc://{cleaned}"
    parsed = urlsplit(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in _HUBBLE_SCHEMES:
        raise ValueError("Hubble Relay URL scheme must be tcp, grpc, grpcs, http, or https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Hubble Relay URL must not contain embedded credentials")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("Hubble Relay URL must not contain a path, query, or fragment")
    host = parsed.hostname
    if not host:
        raise ValueError("Hubble Relay URL must include a non-empty host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Hubble Relay URL port must be an integer between 1 and 65535") from exc
    if port is None or port < 1 or port > 65535:
        raise ValueError("Hubble Relay URL port must be between 1 and 65535")
    formatted_host = f"[{host}]" if ":" in host else host
    if has_scheme:
        return f"{scheme}://{formatted_host}:{port}"
    return f"{formatted_host}:{port}"


class ObservabilitySettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_OBSERVABILITY_*."""

    prometheus_url: str | None = None
    loki_url: str | None = None
    alertmanager_url: str | None = None
    grafana_url: str | None = None
    tempo_url: str | None = None
    hubble_relay_url: str | None = None
    verify_tls: bool = True
    ca_bundle_path: str | None = None
    read_only: bool = True
    max_log_limit: int = Field(default=500, ge=1, le=5000)
    query_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=3600)

    @field_validator(
        "prometheus_url",
        "loki_url",
        "alertmanager_url",
        "grafana_url",
        "tempo_url",
    )
    @classmethod
    def validate_urls(cls, value: str | None) -> str | None:
        return _normalize_optional_http_url(value)

    @field_validator("hubble_relay_url")
    @classmethod
    def validate_hubble_relay_url(cls, value: str | None) -> str | None:
        return _normalize_optional_hubble_url(value)

    @field_validator("ca_bundle_path")
    @classmethod
    def normalize_ca_bundle(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
