"""Per-plugin WebSocket terminal session tracking and graceful shutdown."""

from __future__ import annotations

import contextlib
import secrets
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class SessionCapacityError(RuntimeError):
    """Raised when registering a WebSocket session exceeds max_sessions."""


@runtime_checkable
class ClosableWebSocket(Protocol):
    """Minimal WebSocket interface required for session tracking and shutdown."""

    async def close(self, code: int = 1000, reason: str | None = None) -> None: ...


@dataclass(frozen=True)
class SessionEntry:
    """Metadata for one active terminal WebSocket session."""

    session_id: str
    websocket: ClosableWebSocket
    actor: str
    target: str
    started_at: float
    last_activity: float


@dataclass(frozen=True)
class SessionStats:
    """Duration and byte counters for a tracked terminal session."""

    session_id: str
    duration_seconds: float
    bytes_in: int
    bytes_out: int


class SessionRegistry:
    """Instance-scoped tracker for active WebSocket connections."""

    def __init__(
        self,
        *,
        max_sessions: int = 8,
        idle_timeout_seconds: float = 900.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        if idle_timeout_seconds <= 0:
            raise ValueError("idle_timeout_seconds must be positive")
        self._max_sessions = max_sessions
        self._idle_timeout_seconds = idle_timeout_seconds
        self._clock = clock or time.monotonic
        self._sessions: dict[str, SessionEntry] = {}
        self._byte_counters: dict[str, tuple[int, int]] = {}

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    @property
    def idle_timeout_seconds(self) -> float:
        return self._idle_timeout_seconds

    @property
    def active_count(self) -> int:
        return len(self._sessions)

    def register(
        self,
        websocket: ClosableWebSocket,
        *,
        actor: str = "",
        target: str = "",
        session_id: str | None = None,
    ) -> str:
        """Register an active WebSocket connection or fail when capacity is reached."""

        if len(self._sessions) >= self._max_sessions:
            raise SessionCapacityError("maximum concurrent terminal sessions reached")
        assigned_id = session_id or secrets.token_urlsafe(12)
        if assigned_id in self._sessions:
            raise ValueError(f"session id already registered: {assigned_id}")
        now = self._clock()
        self._sessions[assigned_id] = SessionEntry(
            session_id=assigned_id,
            websocket=websocket,
            actor=actor,
            target=target,
            started_at=now,
            last_activity=now,
        )
        self._byte_counters[assigned_id] = (0, 0)
        return assigned_id

    def touch(self, session_id: str) -> None:
        """Update last-activity timestamp for an active session."""

        entry = self._sessions.get(session_id)
        if entry is None:
            return
        self._sessions[session_id] = SessionEntry(
            session_id=entry.session_id,
            websocket=entry.websocket,
            actor=entry.actor,
            target=entry.target,
            started_at=entry.started_at,
            last_activity=self._clock(),
        )

    def record_bytes(
        self,
        session_id: str,
        *,
        bytes_in: int = 0,
        bytes_out: int = 0,
    ) -> None:
        """Accumulate incoming and outgoing byte counters for a tracked session."""

        if session_id not in self._sessions:
            return
        cur_in, cur_out = self._byte_counters.get(session_id, (0, 0))
        self._byte_counters[session_id] = (
            cur_in + max(0, bytes_in),
            cur_out + max(0, bytes_out),
        )

    def elapsed_seconds(self, session_id: str) -> float:
        """Return elapsed duration in seconds for a tracked session, or 0.0 if missing."""

        entry = self._sessions.get(session_id)
        if entry is None:
            return 0.0
        return max(0.0, self._clock() - entry.started_at)

    def stats(self, session_id: str) -> SessionStats | None:
        """Return rounded duration and byte counters for an active session, or None if missing."""

        if session_id not in self._sessions:
            return None
        bytes_in, bytes_out = self._byte_counters.get(session_id, (0, 0))
        return SessionStats(
            session_id=session_id,
            duration_seconds=round(self.elapsed_seconds(session_id), 3),
            bytes_in=bytes_in,
            bytes_out=bytes_out,
        )

    def is_idle_expired(self, session_id: str) -> bool:
        """Return whether an active session has exceeded idle_timeout_seconds."""

        entry = self._sessions.get(session_id)
        if entry is None:
            return False
        return (self._clock() - entry.last_activity) >= self._idle_timeout_seconds

    def unregister(self, session_id: str) -> SessionEntry | None:
        """Remove a session and its byte counters from the registry if present."""

        self._byte_counters.pop(session_id, None)
        return self._sessions.pop(session_id, None)

    def snapshot(self) -> tuple[SessionEntry, ...]:
        """Return an immutable snapshot of currently tracked sessions."""

        return tuple(self._sessions.values())

    @contextlib.asynccontextmanager
    async def track(
        self,
        websocket: ClosableWebSocket,
        *,
        actor: str = "",
        target: str = "",
    ) -> AsyncIterator[str]:
        """Register a session on entry and guarantee removal on exit."""

        session_id = self.register(websocket, actor=actor, target=target)
        try:
            yield session_id
        finally:
            self.unregister(session_id)

    async def close_all(self, code: int = 1001, reason: str = "Plugin stopping") -> int:
        """Close all tracked WebSocket sessions (defaulting to code 1001) and clear state."""

        entries = tuple(self._sessions.values())
        self._sessions.clear()
        self._byte_counters.clear()
        closed = 0
        for entry in entries:
            with contextlib.suppress(Exception):
                await entry.websocket.close(code=code, reason=reason)
                closed += 1
        return closed
