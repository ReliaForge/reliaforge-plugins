"""Validated runtime settings for the edge_health plugin."""

from __future__ import annotations

import json
from typing import Literal, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from reliaforge.plugins.settings import PluginSettings

_ItemT = TypeVar("_ItemT", bound="_IdentifiableConfig")


class _IdentifiableConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64)

    @field_validator("id")
    @classmethod
    def _clean_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("id must not be blank")
        return cleaned


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _require_non_blank(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank")
    return cleaned


def _validate_http_url(url: str | None) -> str | None:
    if url is None:
        return None
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("HTTP target url must use http or https with a valid host")
    return url


def _validate_resolver_addr(value: str | None) -> str | None:
    cleaned = _strip_optional(value)
    if cleaned is None:
        return None
    if cleaned.startswith("["):
        end_bracket = cleaned.find("]")
        if end_bracket <= 1:
            raise ValueError("resolver IPv6 address must be enclosed in brackets")
        rest = cleaned[end_bracket + 1 :]
        if rest and not _is_valid_port_suffix(rest):
            raise ValueError("resolver port must be between 1 and 65535")
        return cleaned
    if cleaned.count(":") == 1:
        host, port_str = cleaned.split(":", 1)
        if not host.strip() or not _is_valid_port_str(port_str):
            raise ValueError("resolver must be host or host:port with port 1..65535")
    return cleaned


def _is_valid_port_suffix(suffix: str) -> bool:
    return suffix.startswith(":") and _is_valid_port_str(suffix[1:])


def _is_valid_port_str(port_str: str) -> bool:
    if not port_str.isdigit():
        return False
    port = int(port_str)
    return 1 <= port <= 65535


class EdgeTargetConfig(_IdentifiableConfig):
    """Configuration for a single HTTP or TCP edge endpoint probe."""

    name: str = Field(min_length=1, max_length=128)
    kind: Literal["http", "tcp"]
    url: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    expected_status: int = Field(default=200, ge=100, le=599)
    timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    verify_tls: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        return _require_non_blank(value, "name")

    @field_validator("url", "host")
    @classmethod
    def _clean_optional_strings(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> EdgeTargetConfig:
        if self.kind == "http":
            if self.url is None:
                raise ValueError("HTTP target requires a valid url")
            _validate_http_url(self.url)
        else:
            if self.host is None or self.port is None:
                raise ValueError("TCP target requires both host and port")
        return self


class TlsDomainConfig(_IdentifiableConfig):
    """Configuration for TLS certificate handshake and expiry monitoring."""

    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=443, ge=1, le=65535)
    warn_days: int = Field(default=21, ge=1, le=365)
    critical_days: int = Field(default=7, ge=0, le=364)

    @field_validator("host")
    @classmethod
    def _clean_host(cls, value: str) -> str:
        return _require_non_blank(value, "host")

    @model_validator(mode="after")
    def _validate_thresholds(self) -> TlsDomainConfig:
        if self.critical_days >= self.warn_days:
            raise ValueError("critical_days must be less than warn_days")
        return self


class DnsCheckConfig(_IdentifiableConfig):
    """Configuration for system or custom-resolver DNS record verification."""

    hostname: str = Field(min_length=1, max_length=255)
    record_type: Literal["A", "AAAA", "CNAME"] = "A"
    resolver: str | None = None
    expected_values: list[str] = Field(default_factory=list)

    @field_validator("hostname")
    @classmethod
    def _clean_hostname(cls, value: str) -> str:
        return _require_non_blank(value, "hostname")

    @field_validator("resolver")
    @classmethod
    def _clean_resolver(cls, value: str | None) -> str | None:
        return _validate_resolver_addr(value)

    @field_validator("expected_values")
    @classmethod
    def _clean_expected(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            stripped = item.strip()
            if not stripped:
                raise ValueError("expected_values must not contain blank entries")
            cleaned.append(stripped)
        return cleaned


_TARGETS_ADAPTER: TypeAdapter[list[EdgeTargetConfig]] = TypeAdapter(list[EdgeTargetConfig])
_TLS_ADAPTER: TypeAdapter[list[TlsDomainConfig]] = TypeAdapter(list[TlsDomainConfig])
_DNS_ADAPTER: TypeAdapter[list[DnsCheckConfig]] = TypeAdapter(list[DnsCheckConfig])


def _parse_unique_json_list(raw_json: str, adapter: TypeAdapter[list[_ItemT]]) -> list[_ItemT]:
    text = raw_json.strip()
    if not text:
        return []
    try:
        parsed_raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("configuration field must be valid JSON") from exc
    if not isinstance(parsed_raw, list):
        raise ValueError("configuration field must be a JSON array")
    items = adapter.validate_python(parsed_raw)
    seen_ids: set[str] = set()
    for item in items:
        if item.id in seen_ids:
            raise ValueError(f"duplicate id in configuration: {item.id}")
        seen_ids.add(item.id)
    return items


class EdgeHealthSettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_EDGE_HEALTH_*."""

    targets_json: str = "[]"
    tls_domains_json: str = "[]"
    dns_checks_json: str = "[]"
    poll_interval_seconds: float = Field(default=60.0, gt=0, le=3600)
    max_concurrency: int = Field(default=8, ge=1, le=32)
    history_size: int = Field(default=24, ge=4, le=120)
    default_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    @field_validator("targets_json")
    @classmethod
    def _validate_targets_json(cls, value: str) -> str:
        _parse_unique_json_list(value, _TARGETS_ADAPTER)
        return value.strip() or "[]"

    @field_validator("tls_domains_json")
    @classmethod
    def _validate_tls_domains_json(cls, value: str) -> str:
        _parse_unique_json_list(value, _TLS_ADAPTER)
        return value.strip() or "[]"

    @field_validator("dns_checks_json")
    @classmethod
    def _validate_dns_checks_json(cls, value: str) -> str:
        _parse_unique_json_list(value, _DNS_ADAPTER)
        return value.strip() or "[]"

    def parsed_targets(self) -> list[EdgeTargetConfig]:
        """Return validated edge endpoint probe definitions."""

        return _parse_unique_json_list(self.targets_json, _TARGETS_ADAPTER)

    def parsed_tls_domains(self) -> list[TlsDomainConfig]:
        """Return validated TLS certificate monitor definitions."""

        return _parse_unique_json_list(self.tls_domains_json, _TLS_ADAPTER)

    def parsed_dns_checks(self) -> list[DnsCheckConfig]:
        """Return validated DNS verification definitions."""

        return _parse_unique_json_list(self.dns_checks_json, _DNS_ADAPTER)

    @property
    def is_configured(self) -> bool:
        """Return True when at least one probe target, TLS domain, or DNS check is set."""

        return bool(self.parsed_targets() or self.parsed_tls_domains() or self.parsed_dns_checks())
