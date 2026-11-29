"""Validated runtime settings for the docker_compose plugin."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from reliaforge.plugins.settings import PluginSettings


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _validate_api_url(value: str | None) -> str | None:
    cleaned = _normalize_optional_str(value)
    if cleaned is None:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme == "unix":
        if parsed.netloc or not parsed.path.strip():
            raise ValueError("unix api_url must provide a non-empty socket path (unix:///path)")
        return f"unix://{parsed.path.strip()}"
    if parsed.scheme in {"http", "https"}:
        if not parsed.netloc:
            raise ValueError("http(s) api_url must include a valid host")
        return cleaned.rstrip("/")
    raise ValueError("api_url scheme must be unix, http, or https")


def _validate_exact_allowlist(values: list[str], field_name: str) -> list[str]:
    normalized: list[str] = []
    for raw in values:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError(f"{field_name} must not contain blank entries")
        if "*" in cleaned:
            raise ValueError(f"wildcards are not allowed in {field_name}")
        normalized.append(cleaned)
    return normalized


class DockerComposeSettings(PluginSettings):
    """Configuration scoped under RELIAFORGE_DOCKER_COMPOSE_*."""

    api_url: str | None = None
    api_version: str = Field(default="v1.45", pattern=r"^v\d+\.\d+$")
    api_token: SecretStr | None = Field(default=None, repr=False)
    verify_tls: bool = True
    ca_bundle_path: str | None = None
    read_only: bool = True
    allowed_projects: list[str] = Field(default_factory=list)
    allowed_containers: list[str] = Field(default_factory=list)
    compose_projects_dir: str | None = None
    enable_exec: bool = False
    allowed_exec_containers: list[str] = Field(default_factory=list)
    max_exec_sessions: int = Field(default=4, ge=1, le=32)
    exec_idle_timeout_seconds: float = Field(default=600.0, gt=0, le=3600)
    query_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=3600)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str | None) -> str | None:
        return _validate_api_url(value)

    @field_validator("api_token", mode="before")
    @classmethod
    def coerce_empty_token(cls, value: object) -> object:
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else None
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ca_bundle_path", "compose_projects_dir")
    @classmethod
    def normalize_optional_paths(cls, value: str | None) -> str | None:
        return _normalize_optional_str(value)

    @field_validator("allowed_projects")
    @classmethod
    def validate_allowed_projects(cls, values: list[str]) -> list[str]:
        return _validate_exact_allowlist(values, "allowed_projects")

    @field_validator("allowed_containers")
    @classmethod
    def validate_allowed_containers(cls, values: list[str]) -> list[str]:
        return _validate_exact_allowlist(values, "allowed_containers")

    @field_validator("allowed_exec_containers")
    @classmethod
    def validate_allowed_exec_containers(cls, values: list[str]) -> list[str]:
        return _validate_exact_allowlist(values, "allowed_exec_containers")

    @property
    def is_configured(self) -> bool:
        """Return whether a Docker Engine API endpoint is configured."""

        return self.api_url is not None

    @property
    def is_unix_socket(self) -> bool:
        """Return whether api_url points to a local Unix domain socket."""

        return self.api_url is not None and urlsplit(self.api_url).scheme == "unix"

    @property
    def unix_socket_path(self) -> str | None:
        """Return the Unix domain socket path when api_url uses unix://."""

        if not self.is_unix_socket or self.api_url is None:
            return None
        return urlsplit(self.api_url).path
