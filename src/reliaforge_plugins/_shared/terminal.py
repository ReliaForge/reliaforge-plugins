"""Shared browser <-> backend WebSocket terminal message codec."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError


class TerminalProtocolError(ValueError):
    """Raised when an incoming WebSocket control frame violates the terminal contract."""


class ResizeControlMessage(BaseModel):
    """Upstream terminal viewport resize message."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["resize"] = "resize"
    cols: int = Field(ge=1, le=500)
    rows: int = Field(ge=1, le=200)


class PingControlMessage(BaseModel):
    """Upstream keepalive ping message."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["ping"] = "ping"


class PongControlMessage(BaseModel):
    """Downstream keepalive pong response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["pong"] = "pong"


class ExitControlMessage(BaseModel):
    """Downstream terminal process exit notification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["exit"] = "exit"
    code: int


class ErrorControlMessage(BaseModel):
    """Downstream terminal session error notification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["error"] = "error"
    reason: str = Field(min_length=1, max_length=500)


ClientControlMessage = Annotated[
    ResizeControlMessage | PingControlMessage,
    Field(discriminator="type"),
]
ServerControlMessage = Annotated[
    PongControlMessage | ExitControlMessage | ErrorControlMessage,
    Field(discriminator="type"),
]

_CLIENT_CONTROL_ADAPTER: TypeAdapter[ResizeControlMessage | PingControlMessage] = TypeAdapter(
    ClientControlMessage
)


@dataclass(frozen=True)
class TerminalBinaryFrame:
    """Raw terminal I/O bytes passed through without UTF-8 decoding."""

    data: bytes


@dataclass(frozen=True)
class TerminalControlFrame:
    """Validated JSON control message from the browser."""

    message: ResizeControlMessage | PingControlMessage


@dataclass(frozen=True)
class TerminalDisconnect:
    """Browser WebSocket disconnect event."""

    code: int


def parse_client_control_message(raw_text: str) -> ResizeControlMessage | PingControlMessage:
    """Parse and validate one JSON control frame sent by the browser."""

    try:
        return _CLIENT_CONTROL_ADAPTER.validate_json(raw_text)
    except ValidationError as exc:
        raise TerminalProtocolError("invalid terminal control message") from exc


def encode_server_control_message(
    message: PongControlMessage | ExitControlMessage | ErrorControlMessage,
) -> str:
    """Serialize one server-to-browser control message as compact JSON."""

    return message.model_dump_json()


def encode_pong() -> str:
    """Serialize a pong control frame."""

    return encode_server_control_message(PongControlMessage())


def encode_exit(code: int) -> str:
    """Serialize an exit control frame."""

    return encode_server_control_message(ExitControlMessage(code=code))


def encode_error(reason: str) -> str:
    """Serialize an error control frame."""

    return encode_server_control_message(ErrorControlMessage(reason=reason))


def decode_ws_client_event(
    event: Mapping[str, Any],
) -> TerminalBinaryFrame | TerminalControlFrame | TerminalDisconnect:
    """Decode an ASGI websocket.receive/disconnect event without UTF-8 decoding binary frames."""

    if event.get("type") == "websocket.disconnect":
        raw_code = event.get("code", 1000)
        return TerminalDisconnect(code=int(raw_code) if isinstance(raw_code, int) else 1000)

    raw_bytes = event.get("bytes")
    if isinstance(raw_bytes, (bytes, bytearray)):
        return TerminalBinaryFrame(data=bytes(raw_bytes))

    raw_text = event.get("text")
    if isinstance(raw_text, str):
        return TerminalControlFrame(message=parse_client_control_message(raw_text))

    raise TerminalProtocolError("unsupported websocket frame payload")
