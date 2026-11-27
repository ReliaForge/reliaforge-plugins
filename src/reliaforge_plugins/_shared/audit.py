"""Caller-owned audit contract and strict metadata-safe models."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from reliaforge_plugins._shared.intents import RiskLevel

AuditOutcome = Literal["succeeded", "failed", "denied", "started", "closed"]

_FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "client_secret",
        "kubeconfig",
        "password",
        "private_key",
        "secret",
        "shared_secret",
        "token",
    }
)


def _reject_secret_keys(node: object) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.strip().lower() in _FORBIDDEN_METADATA_KEYS:
                raise ValueError(f"forbidden secret metadata key: {key}")
            _reject_secret_keys(value)
    elif isinstance(node, list):
        for item in node:
            _reject_secret_keys(item)


class AuditRecordInput(BaseModel):
    """Secret-free audit record submitted by plugins to ops_audit.recorder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plugin_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]{1,63}$")
    actor: str = Field(min_length=1, max_length=128)
    action: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=256)
    risk: RiskLevel = RiskLevel.REVERSIBLE
    outcome: AuditOutcome
    reason: str | None = Field(default=None, max_length=500)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def validate_secret_free_metadata(
        cls,
        value: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        _reject_secret_keys(value)
        return value


class AuditEntryView(BaseModel):
    """Persisted audit record returned by ops_audit queries and record()."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64)
    timestamp: datetime
    plugin_id: str = Field(min_length=1, max_length=64)
    actor: str = Field(min_length=1, max_length=128)
    action: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=256)
    risk: RiskLevel
    outcome: AuditOutcome
    reason: str | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


@runtime_checkable
class AuditRecorderProtocol(Protocol):
    """Runtime interface satisfied by the ops_audit.recorder service."""

    async def record(self, entry: AuditRecordInput) -> AuditEntryView: ...

    async def query(
        self,
        *,
        plugin_id: str | None = None,
        actor: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEntryView]: ...
