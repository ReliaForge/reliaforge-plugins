"""Single-connection SQLite audit store serialized via a dedicated worker thread."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from pydantic import JsonValue

from reliaforge_plugins._shared.audit import AuditEntryView, AuditOutcome, AuditRecordInput
from reliaforge_plugins._shared.intents import RiskLevel

from .models import (
    AuditEntriesResponse,
    AuditHttpEntry,
    AuditHttpStatus,
    AuditSummary24h,
    AuditSummaryResponse,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_entries (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    occurred_at TEXT NOT NULL,
    occurred_epoch REAL NOT NULL,
    actor TEXT NOT NULL,
    plugin_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    target TEXT NOT NULL,
    risk TEXT NOT NULL,
    outcome TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL,
    reason TEXT,
    metadata_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_occurred_epoch ON audit_entries (occurred_epoch DESC);
CREATE INDEX IF NOT EXISTS idx_audit_plugin_id ON audit_entries (plugin_id);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_entries (actor);
CREATE INDEX IF NOT EXISTS idx_audit_risk ON audit_entries (risk);
CREATE INDEX IF NOT EXISTS idx_audit_status ON audit_entries (status);
CREATE INDEX IF NOT EXISTS idx_audit_outcome ON audit_entries (outcome);
"""

_STATUS_BY_OUTCOME: dict[AuditOutcome, AuditHttpStatus] = {
    "succeeded": "succeeded",
    "started": "succeeded",
    "closed": "succeeded",
    "failed": "failed",
    "denied": "blocked",
}

_STATUS_TO_OUTCOMES: dict[AuditHttpStatus, tuple[str, ...]] = {
    "succeeded": ("succeeded", "started", "closed"),
    "failed": ("failed",),
    "blocked": ("denied",),
}

_DURATION_MENTION_RE = re.compile(
    r"(?:\(\d+(?:\.\d+)?s\)|\bduration\b|\b\d+(?:\.\d+)?\s*(?:seconds?|secs?)\b|\s\d+(?:\.\d+)?s\b)",
    re.IGNORECASE,
)


def map_outcome_to_status(outcome: AuditOutcome) -> AuditHttpStatus:
    """Map internal AuditOutcome values to the external HTTP contract status."""

    return _STATUS_BY_OUTCOME[outcome]


def _format_duration_seconds(raw_value: object) -> str | None:
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return None
    value = float(raw_value)
    if not math.isfinite(value) or value < 0:
        return None
    if value.is_integer():
        return f"{int(value)}s"
    rounded = round(value, 2)
    if rounded.is_integer():
        return f"{int(rounded)}s"
    formatted = f"{rounded:.2f}".rstrip("0").rstrip(".")
    return f"{formatted}s"


def _format_summary(entry: AuditRecordInput, api_status: AuditHttpStatus) -> str:
    base = (
        entry.reason.strip()
        if entry.reason is not None and entry.reason.strip()
        else f"{entry.action} on {entry.target} ({api_status})"
    )
    if entry.outcome != "closed":
        return base
    duration_label = _format_duration_seconds(entry.metadata.get("duration_seconds"))
    if duration_label is None or _DURATION_MENTION_RE.search(base):
        return base
    return f"{base} ({duration_label})"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_http_where_clause(
    *,
    plugin: str | None,
    actor: str | None,
    risk: RiskLevel | None,
    status: AuditHttpStatus | None,
    q: str | None,
    since_epoch: float | None,
    until_epoch: float | None,
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if plugin:
        clauses.append("plugin_id = ?")
        params.append(plugin)
    if actor:
        clauses.append("actor = ?")
        params.append(actor)
    if risk is not None:
        clauses.append("risk = ?")
        params.append(risk.value)
    if status is not None:
        outcomes = _STATUS_TO_OUTCOMES[status]
        placeholders = ", ".join("?" for _ in outcomes)
        clauses.append(f"outcome IN ({placeholders})")
        params.extend(outcomes)
    if q:
        pattern = f"%{_escape_like(q.lower())}%"
        clauses.append(
            "(LOWER(id) LIKE ? ESCAPE '\\' OR LOWER(plugin_id) LIKE ? ESCAPE '\\' "
            "OR LOWER(target) LIKE ? ESCAPE '\\' OR LOWER(summary) LIKE ? ESCAPE '\\' "
            "OR LOWER(action_id) LIKE ? ESCAPE '\\' OR LOWER(actor) LIKE ? ESCAPE '\\')"
        )
        params.extend((pattern, pattern, pattern, pattern, pattern, pattern))
    if since_epoch is not None:
        clauses.append("occurred_epoch >= ?")
        params.append(since_epoch)
    if until_epoch is not None:
        clauses.append("occurred_epoch <= ?")
        params.append(until_epoch)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def _row_to_protocol_view(row: sqlite3.Row) -> AuditEntryView:
    raw_metadata = cast(dict[str, JsonValue], json.loads(str(row["metadata_json"])))
    return AuditEntryView(
        id=str(row["id"]),
        timestamp=datetime.fromisoformat(str(row["occurred_at"]).replace("Z", "+00:00")),
        plugin_id=str(row["plugin_id"]),
        actor=str(row["actor"]),
        action=str(row["action_id"]),
        target=str(row["target"]),
        risk=RiskLevel(str(row["risk"])),
        outcome=cast(AuditOutcome, str(row["outcome"])),
        reason=cast(str | None, row["reason"]),
        metadata=raw_metadata,
    )


def _row_to_http_entry(row: sqlite3.Row) -> AuditHttpEntry:
    raw_metadata = cast(dict[str, JsonValue], json.loads(str(row["metadata_json"])))
    outcome = str(row["outcome"])
    if outcome in {"started", "closed", "denied"} and "raw_outcome" not in raw_metadata:
        raw_metadata = {**raw_metadata, "raw_outcome": outcome}
    return AuditHttpEntry(
        id=str(row["id"]),
        occurred_at=str(row["occurred_at"]),
        actor=str(row["actor"]),
        plugin_id=str(row["plugin_id"]),
        action_id=str(row["action_id"]),
        target=str(row["target"]),
        risk=RiskLevel(str(row["risk"])),
        status=cast(AuditHttpStatus, str(row["status"])),
        summary=str(row["summary"]),
        metadata=raw_metadata,
    )


class AuditStore:
    """Thread-confined SQLite storage supporting file-backed WAL or single :memory: mode."""

    def __init__(self, *, db_path: Path | None, max_entries: int) -> None:
        self._db_path = db_path
        self._max_entries = max_entries
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ops-audit-sqlite")
        self._conn: sqlite3.Connection | None = None
        self._next_seq = 1
        self._closed = False

    @property
    def persistent(self) -> bool:
        return self._db_path is not None

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def open(self) -> None:
        """Open the single SQLite connection on the dedicated worker thread."""

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self._open_sync)

    async def insert(self, entry: AuditRecordInput) -> AuditEntryView:
        """Persist one validated audit record and prune beyond max_entries."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._insert_sync, entry)

    async def query_protocol(
        self,
        *,
        plugin_id: str | None = None,
        actor: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEntryView]:
        """Query entries for AuditRecorderProtocol consumers."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            lambda: self._query_protocol_sync(
                plugin_id=plugin_id,
                actor=actor,
                outcome=outcome,
                limit=limit,
                offset=offset,
            ),
        )

    async def list_http_entries(
        self,
        *,
        plugin: str | None = None,
        actor: str | None = None,
        risk: RiskLevel | None = None,
        status: AuditHttpStatus | None = None,
        q: str | None = None,
        since_epoch: float | None = None,
        until_epoch: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AuditEntriesResponse:
        """Query filtered entries formatted for the HTTP API contract."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            lambda: self._list_http_entries_sync(
                plugin=plugin,
                actor=actor,
                risk=risk,
                status=status,
                q=q,
                since_epoch=since_epoch,
                until_epoch=until_epoch,
                limit=limit,
                offset=offset,
            ),
        )

    async def export_http_entries(
        self,
        *,
        plugin: str | None = None,
        actor: str | None = None,
        risk: RiskLevel | None = None,
        status: AuditHttpStatus | None = None,
        q: str | None = None,
        since_epoch: float | None = None,
        until_epoch: float | None = None,
        limit: int = 1000,
    ) -> list[AuditHttpEntry]:
        """Query bounded filtered entries for JSONL or CSV export."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            lambda: self._export_http_entries_sync(
                plugin=plugin,
                actor=actor,
                risk=risk,
                status=status,
                q=q,
                since_epoch=since_epoch,
                until_epoch=until_epoch,
                limit=limit,
            ),
        )

    async def get_http_entry(self, audit_id: str) -> AuditHttpEntry | None:
        """Fetch one audit entry by public ID."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._get_http_entry_sync, audit_id)

    async def get_summary(self, *, webhook_enabled: bool = False) -> AuditSummaryResponse:
        """Return persistence flag, total entry count, and 24-hour status breakdown."""

        self._ensure_open()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            lambda: self._get_summary_sync(webhook_enabled=webhook_enabled),
        )

    async def close(self) -> None:
        """Close the SQLite connection on its owning thread and shut down the executor."""

        if self._closed:
            return
        self._closed = True
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._executor, self._close_sync)
        finally:
            self._executor.shutdown(wait=True)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("audit store is closed")

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("audit store is not initialized")
        return self._conn

    def _open_sync(self) -> None:
        if self._db_path is None:
            conn = sqlite3.connect(":memory:")
        else:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._db_path))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA_SQL)
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS max_seq FROM audit_entries").fetchone()
        max_seq = int(row["max_seq"]) if row is not None else 0
        self._next_seq = max_seq + 1
        self._conn = conn

    def _insert_sync(self, entry: AuditRecordInput) -> AuditEntryView:
        conn = self._require_conn()
        now = datetime.now(UTC)
        occurred_at = now.isoformat().replace("+00:00", "Z")
        occurred_epoch = now.timestamp()
        api_status = map_outcome_to_status(entry.outcome)
        summary = _format_summary(entry, api_status)
        metadata_json = json.dumps(entry.metadata, sort_keys=True, separators=(",", ":"))

        seq = self._next_seq
        self._next_seq += 1
        audit_id = f"aud-{seq:04d}"

        with conn:
            conn.execute(
                """
                INSERT INTO audit_entries (
                    seq, id, occurred_at, occurred_epoch, actor, plugin_id,
                    action_id, target, risk, outcome, status, summary, reason, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq,
                    audit_id,
                    occurred_at,
                    occurred_epoch,
                    entry.actor,
                    entry.plugin_id,
                    entry.action,
                    entry.target,
                    entry.risk.value,
                    entry.outcome,
                    api_status,
                    summary,
                    entry.reason,
                    metadata_json,
                ),
            )
            conn.execute(
                """
                DELETE FROM audit_entries
                WHERE seq NOT IN (
                    SELECT seq FROM audit_entries ORDER BY seq DESC LIMIT ?
                )
                """,
                (self._max_entries,),
            )

        return AuditEntryView(
            id=audit_id,
            timestamp=now,
            plugin_id=entry.plugin_id,
            actor=entry.actor,
            action=entry.action,
            target=entry.target,
            risk=entry.risk,
            outcome=entry.outcome,
            reason=entry.reason,
            metadata=dict(entry.metadata),
        )

    def _query_protocol_sync(
        self,
        *,
        plugin_id: str | None,
        actor: str | None,
        outcome: str | None,
        limit: int,
        offset: int,
    ) -> list[AuditEntryView]:
        conn = self._require_conn()
        clauses: list[str] = []
        params: list[object] = []
        if plugin_id:
            clauses.append("plugin_id = ?")
            params.append(plugin_id)
        if actor:
            clauses.append("actor = ?")
            params.append(actor)
        if outcome:
            clauses.append("outcome = ?")
            params.append(outcome)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM audit_entries {where_sql} ORDER BY seq DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [_row_to_protocol_view(row) for row in rows]

    def _list_http_entries_sync(
        self,
        *,
        plugin: str | None,
        actor: str | None,
        risk: RiskLevel | None,
        status: AuditHttpStatus | None,
        q: str | None,
        since_epoch: float | None,
        until_epoch: float | None,
        limit: int,
        offset: int,
    ) -> AuditEntriesResponse:
        conn = self._require_conn()
        where_sql, params = _build_http_where_clause(
            plugin=plugin,
            actor=actor,
            risk=risk,
            status=status,
            q=q,
            since_epoch=since_epoch,
            until_epoch=until_epoch,
        )
        count_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM audit_entries {where_sql}",
            params,
        ).fetchone()
        total = int(count_row["cnt"]) if count_row is not None else 0
        rows = conn.execute(
            f"SELECT * FROM audit_entries {where_sql} ORDER BY seq DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return AuditEntriesResponse(
            total=total,
            entries=[_row_to_http_entry(row) for row in rows],
        )

    def _export_http_entries_sync(
        self,
        *,
        plugin: str | None,
        actor: str | None,
        risk: RiskLevel | None,
        status: AuditHttpStatus | None,
        q: str | None,
        since_epoch: float | None,
        until_epoch: float | None,
        limit: int,
    ) -> list[AuditHttpEntry]:
        conn = self._require_conn()
        where_sql, params = _build_http_where_clause(
            plugin=plugin,
            actor=actor,
            risk=risk,
            status=status,
            q=q,
            since_epoch=since_epoch,
            until_epoch=until_epoch,
        )
        rows = conn.execute(
            f"SELECT * FROM audit_entries {where_sql} ORDER BY seq DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [_row_to_http_entry(row) for row in rows]

    def _get_http_entry_sync(self, audit_id: str) -> AuditHttpEntry | None:
        conn = self._require_conn()
        row = conn.execute(
            "SELECT * FROM audit_entries WHERE id = ?",
            (audit_id,),
        ).fetchone()
        return _row_to_http_entry(row) if row is not None else None

    def _get_summary_sync(self, *, webhook_enabled: bool) -> AuditSummaryResponse:
        conn = self._require_conn()
        cutoff = datetime.now(UTC).timestamp() - 86400.0
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_all,
                COALESCE(SUM(CASE WHEN occurred_epoch >= ? THEN 1 ELSE 0 END), 0) AS last_total,
                COALESCE(
                    SUM(CASE WHEN occurred_epoch >= ? AND status = 'succeeded' THEN 1 ELSE 0 END),
                    0
                ) AS last_succeeded,
                COALESCE(
                    SUM(CASE WHEN occurred_epoch >= ? AND status = 'failed' THEN 1 ELSE 0 END),
                    0
                ) AS last_failed,
                COALESCE(
                    SUM(CASE WHEN occurred_epoch >= ? AND status = 'blocked' THEN 1 ELSE 0 END),
                    0
                ) AS last_blocked
            FROM audit_entries
            """,
            (cutoff, cutoff, cutoff, cutoff),
        ).fetchone()
        assert row is not None
        return AuditSummaryResponse(
            persistent=self.persistent,
            total_entries=int(row["total_all"]),
            last_24h=AuditSummary24h(
                total=int(row["last_total"]),
                succeeded=int(row["last_succeeded"]),
                failed=int(row["last_failed"]),
                blocked=int(row["last_blocked"]),
            ),
            webhook_enabled=webhook_enabled,
        )

    def _close_sync(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
