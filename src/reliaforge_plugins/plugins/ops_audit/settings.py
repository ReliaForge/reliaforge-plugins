"""Validated settings for the ops_audit plugin."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from reliaforge.plugins.settings import PluginSettings


class OpsAuditSettings(PluginSettings):
    """Configuration for SQLite audit persistence and bounded retention."""

    db_path: Path | None = None
    max_entries: int = Field(default=10000, ge=10, le=1_000_000)

    @field_validator("db_path", mode="before")
    @classmethod
    def _coerce_empty_db_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value
