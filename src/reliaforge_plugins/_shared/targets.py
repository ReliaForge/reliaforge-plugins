"""Multi-instance target registry and JSON target configuration parser."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

TargetStatus = Literal["healthy", "degraded", "offline"]

_TARGET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_TARGET_ID_RE = re.compile(_TARGET_ID_PATTERN)

_T = TypeVar("_T")
_ModelT = TypeVar("_ModelT", bound=BaseModel)


class TargetNotFoundError(LookupError):
    """Raised when a requested target identifier is unknown or no targets exist."""


class TargetInfo(BaseModel):
    """Validated metadata describing a single configured target instance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64, pattern=_TARGET_ID_PATTERN)
    label: str = Field(min_length=1, max_length=120)
    status: TargetStatus = "healthy"
    meta: str | None = None
    is_default: bool = False


@dataclass
class _TargetEntry(Generic[_T]):
    value: _T
    info: TargetInfo


class TargetRegistry(Generic[_T]):
    """Instance-scoped registry mapping validated target IDs to target clients/services."""

    def __init__(self) -> None:
        self._entries: dict[str, _TargetEntry[_T]] = {}
        self._default_id: str | None = None

    @property
    def default_id(self) -> str | None:
        """Return the active default target ID, or None if the registry is empty."""

        return self._default_id

    def ids(self) -> list[str]:
        """Return registered target IDs in insertion order."""

        return list(self._entries)

    def items(self) -> list[tuple[str, _T]]:
        """Return ``(target_id, value)`` pairs in insertion order."""

        return [(target_id, entry.value) for target_id, entry in self._entries.items()]

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, target_id: object) -> bool:
        if not isinstance(target_id, str):
            return False
        return target_id.strip() in self._entries

    def register(
        self,
        target_id: str,
        value: _T,
        *,
        label: str | None = None,
        is_default: bool = False,
        status: TargetStatus = "healthy",
        meta: str | None = None,
    ) -> TargetInfo:
        """Register a new target instance and return its metadata."""

        cleaned_id = target_id.strip()
        if not _TARGET_ID_RE.match(cleaned_id):
            raise ValueError(f"invalid target id: {cleaned_id!r}")
        if cleaned_id in self._entries:
            raise ValueError(f"duplicate target id: {cleaned_id}")

        resolved_label = cleaned_id if label is None else label.strip()
        effective_default = is_default or self._default_id is None
        info = TargetInfo(
            id=cleaned_id,
            label=resolved_label,
            status=status,
            meta=meta,
            is_default=effective_default,
        )
        if effective_default:
            self._default_id = cleaned_id
        self._entries[cleaned_id] = _TargetEntry(value=value, info=info)
        return info

    def resolve(self, target_id: str | None = None) -> tuple[str, _T]:
        """Resolve an explicit or default target ID to ``(cleaned_id, value)``."""

        cleaned = target_id.strip() if target_id is not None else ""
        if not cleaned:
            if self._default_id is None or self._default_id not in self._entries:
                raise TargetNotFoundError("no targets configured")
            return self._default_id, self._entries[self._default_id].value
        entry = self._entries.get(cleaned)
        if entry is None:
            raise TargetNotFoundError(f"unknown target: {cleaned}")
        return cleaned, entry.value

    def get(self, target_id: str | None = None) -> _T:
        """Return the registered value for ``target_id`` or the default target."""

        return self.resolve(target_id)[1]

    def set_status(
        self,
        target_id: str,
        status: TargetStatus,
        *,
        meta: str | None = None,
    ) -> None:
        """Update the health status (and optional metadata) for a registered target."""

        cleaned = target_id.strip()
        entry = self._entries.get(cleaned)
        if entry is None:
            raise TargetNotFoundError(f"unknown target: {cleaned}")
        next_meta = entry.info.meta if meta is None else meta
        entry.info = TargetInfo(
            id=entry.info.id,
            label=entry.info.label,
            status=status,
            meta=next_meta,
            is_default=(cleaned == self._default_id),
        )

    def list_targets(self) -> list[TargetInfo]:
        """Return metadata snapshots for all registered targets."""

        return [
            entry.info.model_copy(update={"is_default": (target_id == self._default_id)})
            for target_id, entry in self._entries.items()
        ]


def _record_unique_id(item: BaseModel, seen_ids: set[str]) -> None:
    raw_id = getattr(item, "id", None)
    if raw_id is None:
        return
    cleaned_id = raw_id.strip() if isinstance(raw_id, str) else str(raw_id)
    if not cleaned_id:
        raise ValueError("target id must not be empty")
    if cleaned_id in seen_ids:
        raise ValueError(f"duplicate target id: {cleaned_id}")
    seen_ids.add(cleaned_id)


def parse_targets_json(raw_json: str, model_cls: type[_ModelT]) -> list[_ModelT]:
    """Parse a JSON array of target configurations and validate uniqueness of ``id``."""

    cleaned = raw_json.strip()
    if not cleaned or cleaned == "[]":
        return []
    try:
        decoded = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError("targets JSON must be valid JSON") from exc
    if not isinstance(decoded, list):
        raise ValueError("targets JSON must be a JSON array")

    parsed: list[_ModelT] = []
    seen_ids: set[str] = set()
    for raw_item in decoded:
        item = model_cls.model_validate(raw_item)
        _record_unique_id(item, seen_ids)
        parsed.append(item)
    return parsed
