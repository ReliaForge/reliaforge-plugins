"""Validated configuration settings for the proxmox plugin."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from reliaforge.plugins.settings import PluginSettings


class ProxmoxSettings(PluginSettings):
    """Runtime settings for Proxmox VE API access, actions, and LXC terminal."""

    api_url: str = ""
    token_id: str = ""
    token_secret: SecretStr | None = None
    console_web_url: str = ""
    verify_tls: bool = True
    ca_bundle_path: Path | None = None
    read_only: bool = True
    allowed_action_vmids: list[int] = Field(default_factory=list)
    enable_terminal: bool = False
    allowed_terminal_vmids: list[int] = Field(default_factory=list)
    max_terminal_sessions: int = Field(default=4, ge=1, le=32)
    terminal_idle_timeout_seconds: float = Field(default=900.0, gt=0, le=7200)
    request_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    poll_interval_seconds: float = Field(default=30.0, gt=0, le=600)
    max_concurrency: int = Field(default=8, ge=1, le=64)

    @field_validator("ca_bundle_path", mode="before")
    @classmethod
    def _coerce_empty_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("api_url", "console_web_url")
    @classmethod
    def _validate_optional_http_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return ""
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL must use http or https with a valid host")
        return cleaned.rstrip("/")

    @property
    def is_configured(self) -> bool:
        """Return whether API URL and PVE API token credentials are present."""

        return bool(
            self.api_url.strip()
            and self.token_id.strip()
            and self.token_secret is not None
            and self.token_secret.get_secret_value().strip()
        )

    def api_base_url(self) -> str:
        """Return the normalized Proxmox /api2/json base URL."""

        base = self.api_url.strip().rstrip("/")
        if base.endswith("/api2/json"):
            return base
        return f"{base}/api2/json"

    def effective_console_web_url(self) -> str | None:
        """Return the base web UI URL used to construct deep links."""

        explicit = self.console_web_url.strip().rstrip("/")
        if explicit:
            return explicit
        base = self.api_url.strip().rstrip("/")
        if not base:
            return None
        if base.endswith("/api2/json"):
            return base[: -len("/api2/json")]
        return base
