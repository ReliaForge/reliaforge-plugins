"""Shared neutral Pydantic response envelopes for plugin APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from reliaforge_plugins._shared.intents import RiskLevel


class DeepLink(BaseModel):
    """Validated external console link pointing to an upstream UI."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=80)
    label_zh: str | None = Field(default=None, min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("deep link url must be an http or https URL")
        return value.strip()


class ActionPreviewResponse(BaseModel):
    """Two-step action preview payload with single-use intent token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent_token: str = Field(min_length=16, max_length=128)
    plugin_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=256)
    risk: RiskLevel
    summary: str = Field(min_length=1, max_length=500)
    warnings: tuple[str, ...] = ()
    requires_confirmation_text: str | None = Field(default=None, max_length=256)
    expires_at: datetime
    details: dict[str, JsonValue] = Field(default_factory=dict)


class ActionExecuteResponse(BaseModel):
    """Guarded action execution outcome envelope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["completed", "accepted", "succeeded"] = "completed"
    plugin_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=256)
    message: str = Field(min_length=1, max_length=500)
    audit_id: str | None = Field(default=None, max_length=128)
    external_ref: str | None = Field(default=None, max_length=256)
    details: dict[str, JsonValue] = Field(default_factory=dict)
