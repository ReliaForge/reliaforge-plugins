"""Per-instance single-use two-step confirmation intents."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

_JSON_NORMALIZER: TypeAdapter[Any] = TypeAdapter(Any)


class RiskLevel(StrEnum):
    """Risk classification for guarded operations."""

    SAFE = "safe"
    REVERSIBLE = "reversible"
    SENSITIVE = "sensitive"
    DESTRUCTIVE = "destructive"


class IntentError(ValueError):
    """Base error for intent issuance or consumption failures."""


class IntentRejectedError(IntentError):
    """Raised when an action violates risk or parameter policy."""


class IntentNotFoundError(IntentError):
    """Raised when an intent token does not exist or was already consumed."""


class IntentExpiredError(IntentError):
    """Raised when an intent token has exceeded its TTL."""


class IntentMismatchError(IntentError):
    """Raised when actor, plugin, action, target, or payload binding differs."""


class ActionIntent(BaseModel):
    """Issued confirmation record bound to actor, target, action, and payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=128)
    plugin_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=256)
    actor: str = Field(min_length=1, max_length=128)
    risk: RiskLevel
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: float
    expires_at: float
    expires_at_utc: datetime


def _normalize_payload(payload: Mapping[str, Any] | BaseModel | None) -> Any:
    if payload is None:
        return {}
    if isinstance(payload, BaseModel):
        return payload.model_dump(mode="json")
    return _JSON_NORMALIZER.dump_python(dict(payload), mode="json")


def canonical_payload_json(payload: Mapping[str, Any] | BaseModel | None) -> str:
    """Serialize an action payload into canonical sorted-key JSON."""

    normalized = _normalize_payload(payload)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_intent_digest(
    *,
    actor: str,
    plugin_id: str,
    action_id: str,
    target: str,
    payload: Mapping[str, Any] | BaseModel | None = None,
) -> str:
    """Compute a SHA-256 binding digest over actor, plugin, action, target, and payload."""

    binding = {
        "actor": actor,
        "plugin_id": plugin_id,
        "action_id": action_id,
        "target": target,
        "payload": json.loads(canonical_payload_json(payload)),
    }
    encoded = json.dumps(binding, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _require_non_blank(name: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise IntentRejectedError(f"{name} must not be blank")
    return cleaned


class IntentStore:
    """Process-local, per-plugin-instance TTL store for single-use confirmation intents."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 60.0,
        max_entries: int = 1024,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock or time.monotonic
        self._intents: dict[str, ActionIntent] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def __len__(self) -> int:
        return len(self._intents)

    def prune(self) -> int:
        """Remove expired intents and return the number evicted."""

        now = self._clock()
        expired = [token for token, intent in self._intents.items() if now >= intent.expires_at]
        for token in expired:
            del self._intents[token]
        return len(expired)

    def clear(self) -> None:
        """Discard all stored intents (e.g. during plugin shutdown)."""

        self._intents.clear()

    def issue(
        self,
        *,
        actor: str,
        plugin_id: str,
        action_id: str,
        target: str,
        risk: RiskLevel,
        payload: Mapping[str, Any] | BaseModel | None = None,
        allow_destructive: bool = False,
    ) -> ActionIntent:
        """Issue a single-use intent bound to actor, plugin, action, target, and payload."""

        if risk is RiskLevel.DESTRUCTIVE and not allow_destructive:
            raise IntentRejectedError("destructive actions are disabled")
        actor_clean = _require_non_blank("actor", actor)
        plugin_clean = _require_non_blank("plugin_id", plugin_id)
        action_clean = _require_non_blank("action_id", action_id)
        target_clean = _require_non_blank("target", target)

        self.prune()
        self._evict_if_full()

        now = self._clock()
        expires_at = now + self._ttl_seconds
        token = secrets.token_urlsafe(24)
        digest = compute_intent_digest(
            actor=actor_clean,
            plugin_id=plugin_clean,
            action_id=action_clean,
            target=target_clean,
            payload=payload,
        )
        intent = ActionIntent(
            token=token,
            plugin_id=plugin_clean,
            action_id=action_clean,
            target=target_clean,
            actor=actor_clean,
            risk=risk,
            payload_hash=digest,
            created_at=now,
            expires_at=expires_at,
            expires_at_utc=datetime.now(UTC) + timedelta(seconds=self._ttl_seconds),
        )
        self._intents[token] = intent
        return intent

    def consume(
        self,
        token: str,
        *,
        actor: str,
        plugin_id: str,
        action_id: str,
        target: str,
        payload: Mapping[str, Any] | BaseModel | None = None,
        allow_destructive: bool = False,
    ) -> ActionIntent:
        """Consume a token once after validating expiry, policy, and SHA-256 binding."""

        intent = self._intents.pop(token, None)
        self.prune()
        if intent is None:
            raise IntentNotFoundError("confirmation intent was not found or already used")
        if self._clock() >= intent.expires_at:
            raise IntentExpiredError("confirmation intent has expired")
        if intent.risk is RiskLevel.DESTRUCTIVE and not allow_destructive:
            raise IntentRejectedError("destructive actions are disabled")

        expected_digest = compute_intent_digest(
            actor=actor.strip(),
            plugin_id=plugin_id.strip(),
            action_id=action_id.strip(),
            target=target.strip(),
            payload=payload,
        )
        if not secrets.compare_digest(intent.payload_hash, expected_digest):
            raise IntentMismatchError("confirmation intent binding mismatch")
        return intent

    def _evict_if_full(self) -> None:
        while len(self._intents) >= self._max_entries:
            oldest_token = next(iter(self._intents))
            del self._intents[oldest_token]
