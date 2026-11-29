"""Validated runtime settings for the storage_backup plugin."""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Literal, Protocol, Self, TypeVar
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)
from reliaforge.plugins.settings import PluginSettings


class _HasId(Protocol):
    @property
    def id(self) -> str: ...


_ConfigT = TypeVar("_ConfigT", bound=_HasId)


def _require_non_blank(field_name: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank")
    return cleaned


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_optional_http_url(value: str | None) -> str | None:
    cleaned = _normalize_optional_text(value)
    if cleaned is None:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must use http or https with a valid host")
    return cleaned.rstrip("/")


def _validate_thresholds(warn_percent: float, critical_percent: float) -> None:
    if not (0 < warn_percent < critical_percent <= 100):
        raise ValueError("thresholds must satisfy 0 < warn_percent < critical_percent <= 100")


def _parse_config_list(
    raw_json: str,
    adapter: TypeAdapter[list[_ConfigT]],
    field_name: str,
) -> tuple[_ConfigT, ...]:
    raw = json.loads(raw_json)
    if not isinstance(raw, list):
        raise ValueError(f"{field_name} must decode to a JSON list")
    items = adapter.validate_python(raw)
    seen_ids: set[str] = set()
    for item in items:
        if item.id in seen_ids:
            raise ValueError(f"{field_name} contains duplicate id: {item.id}")
        seen_ids.add(item.id)
    return tuple(items)


class MountpointConfig(BaseModel):
    """Configured mountpoint target to inspect for silent unmounts and usage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    path: str
    kind: Literal["nfs", "smb", "zfs", "local"] = "nfs"
    sentinel_file: str | None = None
    require_non_empty: bool = True
    warn_percent: float = 80.0
    critical_percent: float = 90.0

    @field_validator("id", "name", "path")
    @classmethod
    def validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(info.field_name or "value", value)

    @field_validator("sentinel_file")
    @classmethod
    def normalize_sentinel_file(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @model_validator(mode="after")
    def validate_mount_thresholds(self) -> Self:
        _validate_thresholds(self.warn_percent, self.critical_percent)
        return self


class StoragePoolConfig(BaseModel):
    """Configured local or HTTP storage pool target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    backend: Literal["zfs", "btrfs", "mdadm", "local", "http"] = "local"
    path: str | None = None
    status_url: str | None = None
    warn_percent: float = 80.0
    critical_percent: float = 90.0

    @field_validator("id", "name")
    @classmethod
    def validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(info.field_name or "value", value)

    @field_validator("path")
    @classmethod
    def normalize_path(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @field_validator("status_url")
    @classmethod
    def validate_status_url(cls, value: str | None) -> str | None:
        return _normalize_optional_http_url(value)

    @model_validator(mode="after")
    def validate_pool_target(self) -> Self:
        _validate_thresholds(self.warn_percent, self.critical_percent)
        if self.backend == "http":
            if self.status_url is None:
                raise ValueError("status_url is required when backend is 'http'")
        elif self.path is None:
            raise ValueError("path is required for non-http storage pools")
        return self


class BackupTargetConfig(BaseModel):
    """Configured backup freshness SLA target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    kind: Literal["directory", "manifest", "http"]
    path: str | None = None
    url: str | None = None
    pattern: str = "*"
    max_age_hours: float = 24.0
    min_size_bytes: int = 0

    @field_validator("id", "name", "pattern")
    @classmethod
    def validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        field_name = info.field_name or "value"
        cleaned = _require_non_blank(field_name, value)
        if field_name == "pattern" and ".." in PurePosixPath(cleaned.replace("\\", "/")).parts:
            raise ValueError("pattern must not contain '..'")
        return cleaned

    @field_validator("path")
    @classmethod
    def normalize_path(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        return _normalize_optional_http_url(value)

    @field_validator("max_age_hours")
    @classmethod
    def validate_max_age_hours(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("max_age_hours must be greater than 0")
        return value

    @field_validator("min_size_bytes")
    @classmethod
    def validate_min_size_bytes(cls, value: int) -> int:
        if value < 0:
            raise ValueError("min_size_bytes must be non-negative")
        return value

    @model_validator(mode="after")
    def validate_backup_target(self) -> Self:
        if self.kind == "http":
            if self.url is None:
                raise ValueError("url is required when kind is 'http'")
        elif self.path is None:
            raise ValueError("path is required when kind is 'directory' or 'manifest'")
        return self


_MOUNTPOINTS_ADAPTER: TypeAdapter[list[MountpointConfig]] = TypeAdapter(list[MountpointConfig])
_POOLS_ADAPTER: TypeAdapter[list[StoragePoolConfig]] = TypeAdapter(list[StoragePoolConfig])
_BACKUPS_ADAPTER: TypeAdapter[list[BackupTargetConfig]] = TypeAdapter(list[BackupTargetConfig])


class StorageBackupSettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_STORAGE_BACKUP_*."""

    mountpoints_json: str = "[]"
    pools_json: str = "[]"
    backup_targets_json: str = "[]"
    poll_interval_seconds: float = Field(default=60.0, gt=0, le=3600)
    query_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    verify_tls: bool = True
    ca_bundle_path: str | None = None
    api_token: SecretStr | None = Field(default=None, repr=False)

    @field_validator("ca_bundle_path")
    @classmethod
    def normalize_ca_bundle(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @model_validator(mode="after")
    def validate_json_configs(self) -> Self:
        """Fail fast on invalid mountpoint, pool, or backup target definitions."""

        self.parsed_mountpoints()
        self.parsed_pools()
        self.parsed_backup_targets()
        return self

    def parsed_mountpoints(self) -> tuple[MountpointConfig, ...]:
        """Parse and validate mountpoints_json entries."""

        return _parse_config_list(self.mountpoints_json, _MOUNTPOINTS_ADAPTER, "mountpoints_json")

    def parsed_pools(self) -> tuple[StoragePoolConfig, ...]:
        """Parse and validate pools_json entries."""

        return _parse_config_list(self.pools_json, _POOLS_ADAPTER, "pools_json")

    def parsed_backup_targets(self) -> tuple[BackupTargetConfig, ...]:
        """Parse and validate backup_targets_json entries."""

        return _parse_config_list(
            self.backup_targets_json,
            _BACKUPS_ADAPTER,
            "backup_targets_json",
        )

    @property
    def is_configured(self) -> bool:
        """Return whether at least one mountpoint, pool, or backup target is configured."""

        return bool(
            self.parsed_mountpoints() or self.parsed_pools() or self.parsed_backup_targets()
        )
