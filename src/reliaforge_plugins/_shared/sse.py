"""Server-Sent Events streaming response helper with heartbeats and disconnect cancellation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterable, AsyncIterator, Mapping

from fastapi import Request
from fastapi.responses import StreamingResponse


def format_sse_event(
    data: str,
    *,
    event: str | None = None,
    event_id: str | None = None,
    retry_ms: int | None = None,
) -> str:
    """Format one Server-Sent Event frame with newline-safe metadata fields."""

    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id.replace(chr(13), '').replace(chr(10), '')}")
    if event is not None:
        lines.append(f"event: {event.replace(chr(13), '').replace(chr(10), '')}")
    if retry_ms is not None and retry_ms >= 0:
        lines.append(f"retry: {retry_ms}")
    payload_lines = data.splitlines() or [""]
    for payload_line in payload_lines:
        lines.append(f"data: {payload_line}")
    return "\n".join(lines) + "\n\n"


def _normalize_sse_chunk(chunk: str | bytes) -> str | bytes:
    if isinstance(chunk, bytes):
        return chunk if chunk.endswith(b"\n\n") else chunk.rstrip(b"\n") + b"\n\n"
    return chunk if chunk.endswith("\n\n") else chunk.rstrip("\n") + "\n\n"


async def _pull_next(iterator: AsyncIterator[str | bytes]) -> str | bytes:
    return await anext(iterator)


async def _cancel_pending_task(task: asyncio.Task[str | bytes] | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
            await task


async def _close_async_iterator(iterator: AsyncIterator[str | bytes]) -> None:
    aclose = getattr(iterator, "aclose", None)
    if callable(aclose):
        with contextlib.suppress(asyncio.CancelledError):
            await aclose()


def sse_response(
    request: Request,
    events_iter: AsyncIterable[str | bytes],
    *,
    ping_interval: float = 15.0,
    disconnect_poll_interval: float = 0.25,
    headers: Mapping[str, str] | None = None,
) -> StreamingResponse:
    """Return a StreamingResponse emitting SSE chunks, heartbeats, and immediate cancellation."""

    if ping_interval <= 0:
        raise ValueError("ping_interval must be positive")
    if disconnect_poll_interval <= 0:
        raise ValueError("disconnect_poll_interval must be positive")

    async def _stream() -> AsyncIterator[str | bytes]:
        iterator = aiter(events_iter)
        pending_next: asyncio.Task[str | bytes] | None = None
        loop = asyncio.get_running_loop()
        last_emit = loop.time()
        try:
            while not await request.is_disconnected():
                if pending_next is None:
                    pending_next = asyncio.create_task(_pull_next(iterator))
                remaining = max(0.005, ping_interval - (loop.time() - last_emit))
                wait_step = min(disconnect_poll_interval, remaining)
                done, _ = await asyncio.wait({pending_next}, timeout=wait_step)
                if pending_next in done:
                    try:
                        chunk = pending_next.result()
                    except StopAsyncIteration:
                        break
                    finally:
                        pending_next = None
                    yield _normalize_sse_chunk(chunk)
                    last_emit = loop.time()
                    continue
                if loop.time() - last_emit >= ping_interval:
                    yield ": ping\n\n"
                    last_emit = loop.time()
        finally:
            await _cancel_pending_task(pending_next)
            await _close_async_iterator(iterator)

    merged_headers = dict(headers) if headers else {}
    merged_headers["Cache-Control"] = "no-cache"
    merged_headers["X-Accel-Buffering"] = "no"
    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers=merged_headers,
    )
