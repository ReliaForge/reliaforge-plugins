"""Docker multiplexed stream frame demultiplexer and log line timestamp parser."""

from __future__ import annotations

import re
from typing import Literal

from .models import DockerLogLine

StreamKind = Literal["stdout", "stderr", "tty"]

_HEADER_SIZE = 8
_MUX_STREAM_TYPES: dict[int, StreamKind] = {0: "stdout", 1: "stdout", 2: "stderr"}
_TIMESTAMP_PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+(.*)$"
)


def parse_log_line(raw_line: str, *, stream: StreamKind, timestamps: bool) -> DockerLogLine:
    """Parse an optional Docker RFC3339Nano timestamp prefix from one decoded log line."""

    cleaned = raw_line.rstrip("\r")
    if timestamps:
        match = _TIMESTAMP_PATTERN.match(cleaned)
        if match is not None:
            return DockerLogLine(
                timestamp=match.group(1),
                stream=stream,
                message=match.group(2),
            )
    return DockerLogLine(timestamp=None, stream=stream, message=cleaned)


def _is_multiplex_header(buf: bytearray) -> bool:
    return len(buf) >= _HEADER_SIZE and buf[0] in _MUX_STREAM_TYPES and buf[1:4] == b"\x00\x00\x00"


class DockerLogDemuxer:
    """Incremental parser for Docker 8-byte multiplexed log frames and raw TTY output."""

    def __init__(self, *, tty: bool | None = None, timestamps: bool = True) -> None:
        self._mode: Literal["auto", "multiplexed", "tty"] = (
            "tty" if tty is True else ("multiplexed" if tty is False else "auto")
        )
        self._timestamps = timestamps
        self._buffer = bytearray()
        self._partial_lines: dict[StreamKind, str] = {"stdout": "", "stderr": "", "tty": ""}

    def feed(self, chunk: bytes) -> list[DockerLogLine]:
        """Consume raw bytes from Docker logs and emit complete parsed lines."""

        if not chunk:
            return []
        self._buffer.extend(chunk)
        self._detect_mode(eof=False)
        if self._mode == "multiplexed":
            return self._drain_multiplexed()
        if self._mode == "tty":
            return self._drain_tty()
        return []

    def finish(self) -> list[DockerLogLine]:
        """Flush any remaining buffered bytes or trailing unterminated lines at EOF."""

        self._detect_mode(eof=True)
        lines: list[DockerLogLine] = []
        if self._mode == "multiplexed":
            lines.extend(self._drain_multiplexed())
            if self._buffer:
                lines.extend(self._emit_text(bytes(self._buffer), stream="stdout", flush=True))
                self._buffer.clear()
        else:
            lines.extend(self._drain_tty())
            if self._buffer:
                lines.extend(self._emit_text(bytes(self._buffer), stream="tty", flush=True))
                self._buffer.clear()
        for stream_name in ("stdout", "stderr", "tty"):
            kind: StreamKind = stream_name
            rem = self._partial_lines[kind]
            if rem:
                self._partial_lines[kind] = ""
                lines.append(parse_log_line(rem, stream=kind, timestamps=self._timestamps))
        return lines

    def _detect_mode(self, *, eof: bool) -> None:
        if self._mode != "auto":
            return
        if _is_multiplex_header(self._buffer):
            self._mode = "multiplexed"
            return
        if len(self._buffer) >= _HEADER_SIZE or b"\n" in self._buffer or (eof and self._buffer):
            self._mode = "tty"

    def _drain_multiplexed(self) -> list[DockerLogLine]:
        out: list[DockerLogLine] = []
        while len(self._buffer) >= _HEADER_SIZE:
            if not _is_multiplex_header(self._buffer):
                # Fallback cleanly if trailing data is non-multiplexed text.
                out.extend(self._drain_tty())
                break
            frame_len = int.from_bytes(self._buffer[4:8], "big")
            total_len = _HEADER_SIZE + frame_len
            if len(self._buffer) < total_len:
                break
            stream = _MUX_STREAM_TYPES[self._buffer[0]]
            payload = bytes(self._buffer[_HEADER_SIZE:total_len])
            del self._buffer[:total_len]
            out.extend(self._emit_text(payload, stream=stream, flush=False))
        return out

    def _drain_tty(self) -> list[DockerLogLine]:
        data = bytes(self._buffer)
        self._buffer.clear()
        return self._emit_text(data, stream="tty", flush=False)

    def _emit_text(self, payload: bytes, *, stream: StreamKind, flush: bool) -> list[DockerLogLine]:
        text = self._partial_lines[stream] + payload.decode("utf-8", errors="replace")
        parts = text.split("\n")
        if flush:
            self._partial_lines[stream] = ""
            complete = [p for p in parts if p]
        else:
            self._partial_lines[stream] = parts.pop()
            complete = parts
        return [
            parse_log_line(line, stream=stream, timestamps=self._timestamps) for line in complete
        ]


def demux_docker_logs(
    raw: bytes,
    *,
    tty: bool | None = None,
    timestamps: bool = True,
) -> list[DockerLogLine]:
    """Demultiplex a complete Docker logs payload into structured log lines."""

    demuxer = DockerLogDemuxer(tty=tty, timestamps=timestamps)
    lines = demuxer.feed(raw)
    lines.extend(demuxer.finish())
    return lines
