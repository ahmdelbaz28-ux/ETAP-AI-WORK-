"""cad_bim/transport/named_pipe_protocol.py — Stage 0 Named Pipe JSON-Line Protocol.

Defines fail-closed Pydantic v2 schemas and line-delimited JSON framing for
local Cloud/Python <-> C# AutoCAD/Revit Named Pipe transport.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_PIPE_MESSAGE_BYTES = 1_048_576  # 1 MiB frame ceiling (DoS protection)
MAX_PARAM_DEPTH = 8
AUTOCAD_PIPE_NAME = r"\\.\pipe\ahmedetap_autocad"
REVIT_PIPE_NAME = r"\\.\pipe\ahmedetap_revit"


class PipeMessageType(str, Enum):
    COMMAND = "command"
    RESPONSE = "response"
    HEARTBEAT = "heartbeat"
    ERROR = "error"


class PipeTargetSoftware(str, Enum):
    AUTOCAD = "AutoCAD"
    REVIT = "Revit"


class PipeErrorInfo(BaseModel):
    """Structured error payload aligned with cad_bim/contracts/command_registry.py."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    retryable: bool = False


class PipeCommandRequest(BaseModel):
    """Validated JSON-line request envelope sent over a Named Pipe bridge."""

    model_config = ConfigDict(extra="forbid")

    message_type: Literal["command"] = PipeMessageType.COMMAND.value
    request_id: str = Field(default_factory=lambda: str(uuid.uuid4()), min_length=1, max_length=64)
    target_software: PipeTargetSoftware
    action: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_sec: float = Field(default=30.0, gt=0.0, le=300.0)
    approved: bool = False
    undo_group_active: bool = False
    file_path: Optional[str] = Field(default=None, max_length=512)
    project_root: Optional[str] = Field(default=None, max_length=512)
    session_id: Optional[str] = Field(default=None, max_length=64)
    tenant_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("params")
    @classmethod
    def _validate_param_depth(cls, value: dict[str, Any]) -> dict[str, Any]:
        def _check_depth(obj: Any, depth: int) -> None:
            if depth > MAX_PARAM_DEPTH:
                raise ValueError(f"Pipe params nesting depth exceeds maximum ({MAX_PARAM_DEPTH}).")
            if isinstance(obj, dict):
                for v in obj.values():
                    _check_depth(v, depth + 1)
            elif isinstance(obj, list):
                for item in obj:
                    _check_depth(item, depth + 1)

        _check_depth(value, 1)
        return value


class PipeCommandResponse(BaseModel):
    """Validated JSON-line response envelope returned by a Named Pipe bridge."""

    model_config = ConfigDict(extra="forbid")

    message_type: Literal["response", "error"] = PipeMessageType.RESPONSE.value
    request_id: str = Field(min_length=1, max_length=64)
    success: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error: Optional[PipeErrorInfo] = None
    duration_ms: Optional[float] = Field(default=None, ge=0.0)


class PipeHeartbeat(BaseModel):
    """Health/keepalive frame emitted across the Named Pipe."""

    model_config = ConfigDict(extra="forbid")

    message_type: Literal["heartbeat"] = PipeMessageType.HEARTBEAT.value
    pipe_name: str = Field(min_length=1, max_length=128)
    target_software: PipeTargetSoftware
    pid: int = Field(ge=0)
    timestamp_utc: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class PipeProtocolError(ValueError):
    """Raised when a Named Pipe frame fails serialization or schema validation."""


def encode_pipe_message(
    model: PipeCommandRequest | PipeCommandResponse | PipeHeartbeat,
) -> bytes:
    """Encode a validated Pydantic frame as newline-delimited UTF-8 JSON."""
    payload = model.model_dump_json() + "\n"
    raw = payload.encode("utf-8")
    if len(raw) > MAX_PIPE_MESSAGE_BYTES:
        raise PipeProtocolError(
            f"Encoded pipe frame size ({len(raw)} bytes) exceeds limit ({MAX_PIPE_MESSAGE_BYTES})."
        )
    return raw


def decode_pipe_message(
    raw_line: bytes | str,
) -> PipeCommandRequest | PipeCommandResponse | PipeHeartbeat:
    """Decode and strictly validate one newline-delimited JSON Named Pipe frame."""
    if isinstance(raw_line, bytes):
        if len(raw_line) > MAX_PIPE_MESSAGE_BYTES:
            raise PipeProtocolError(
                f"Incoming pipe frame exceeds limit ({MAX_PIPE_MESSAGE_BYTES} bytes)."
            )
        try:
            text = raw_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PipeProtocolError("Incoming pipe frame is not valid UTF-8.") from exc
    else:
        if len(raw_line.encode("utf-8")) > MAX_PIPE_MESSAGE_BYTES:
            raise PipeProtocolError(
                f"Incoming pipe frame exceeds limit ({MAX_PIPE_MESSAGE_BYTES} bytes)."
            )
        text = raw_line

    stripped = text.strip()
    if not stripped:
        raise PipeProtocolError("Empty Named Pipe frame.")

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise PipeProtocolError(f"Malformed JSON in Named Pipe frame: {exc}") from exc

    if not isinstance(parsed, dict):
        raise PipeProtocolError("Named Pipe JSON frame must decode to a JSON object.")

    msg_type = parsed.get("message_type")
    try:
        if msg_type == PipeMessageType.COMMAND.value:
            return PipeCommandRequest.model_validate(parsed)
        if msg_type in (PipeMessageType.RESPONSE.value, PipeMessageType.ERROR.value):
            return PipeCommandResponse.model_validate(parsed)
        if msg_type == PipeMessageType.HEARTBEAT.value:
            return PipeHeartbeat.model_validate(parsed)
    except Exception as exc:
        raise PipeProtocolError(f"Pipe schema validation failed: {exc}") from exc

    raise PipeProtocolError(f"Unknown or missing pipe message_type: {msg_type!r}")
