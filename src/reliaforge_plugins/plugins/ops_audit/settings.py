"""Validated settings for the ops_audit plugin."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from reliaforge.plugins.settings import PluginSettings

WebhookFormat = Literal["json", "slack", "feishu", "discord", "telegram"]


def normalize_webhook_url(value: object) -> SecretStr | None:
    """Validate and coerce an optional http/https webhook URL into a SecretStr."""

    if value is None:
        return None
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if not isinstance(raw, str):
        raise ValueError("webhook_url must be a string")
    cleaned = raw.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("webhook_url must use http or https with a valid host")
    return SecretStr(cleaned)


class OpsAuditSettings(PluginSettings):
    """Configuration for SQLite audit persistence, retention, and webhook notifications."""

    db_path: Path | None = None
    max_entries: int = Field(default=10000, ge=10, le=1_000_000)
    webhook_url: SecretStr | None = Field(default=None, repr=False)
    webhook_format: WebhookFormat = "json"
    webhook_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    webhook_telegram_chat_id: str | None = None
    webhook_verify_tls: bool = True

    @field_validator("db_path", "webhook_telegram_chat_id", mode="before")
    @classmethod
    def _coerce_empty_optional(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("webhook_url", mode="before")
    @classmethod
    def _validate_webhook_url(cls, value: object) -> SecretStr | None:
        return normalize_webhook_url(value)

    @property
    def webhook_enabled(self) -> bool:
        """Return whether an outbound webhook endpoint is configured."""

        return self.webhook_url is not None and bool(self.webhook_url.get_secret_value().strip())
