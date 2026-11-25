"""cad_bim/transport/security.py — Stage 0 Named Pipe Security, ACLs & Sanitization.

Enforces fail-closed security controls for CAD/BIM Named Pipe transport:
1. Windows SID / Administrator ACL validation (rejects non-admin callers fail-closed).
2. Input sanitization (null-byte / control-character rejection + command_registry contract checks).
3. Sliding-window rate limiting per caller/session.
4. Structured audit logging via structlog (zero print statements, zero secrets).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Optional

import structlog
from pydantic import BaseModel, ConfigDict, Field

from cad_bim.contracts.command_registry import CommandContractError, validate_command_dispatch

logger = structlog.get_logger("cad_bim.transport.security")

# Well-known Windows Security Identifiers (LocalSystem + Builtin Administrators)
BUILTIN_ADMINISTRATORS_SID = "S-1-5-32-544"
LOCAL_SYSTEM_SID = "S-1-5-18"
PRIVILEGED_SIDS: frozenset[str] = frozenset({BUILTIN_ADMINISTRATORS_SID, LOCAL_SYSTEM_SID})

_CONTROL_CHAR_ORD_MAX = 0x1F


class PipeSecurityError(PermissionError):
    """Raised on ACL denial, unsafe input, or rate-limit violation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class PipeCallerPrincipal(BaseModel):
    """Authenticated caller identity evaluated against the Named Pipe ACL."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    sid: str = Field(min_length=1, max_length=128)
    group_sids: list[str] = Field(default_factory=list)
    is_admin: bool = False
    is_system: bool = False
    token_verified: bool = True


def validate_pipe_acl(
    principal: Optional[PipeCallerPrincipal],
    *,
    allowed_sids: Optional[frozenset[str]] = None,
    require_admin: bool = True,
) -> PipeCallerPrincipal:
    """Fail-closed Pipe ACL enforcement rejecting unauthenticated or non-admin callers."""
    if principal is None:
        logger.warning("pipe_acl_denied", reason="missing_principal")
        raise PipeSecurityError("PIPE_ACL_DENIED", "Caller principal is required (fail-closed).")

    if not principal.token_verified:
        logger.warning("pipe_acl_denied", reason="unverified_token", username=principal.username)
        raise PipeSecurityError("PIPE_ACL_DENIED", "Caller Windows/session token is not verified.")

    has_priv_sid = (
        principal.sid in PRIVILEGED_SIDS
        or any(g in PRIVILEGED_SIDS for g in principal.group_sids)
    )
    in_allowlist = allowed_sids is not None and principal.sid in allowed_sids

    if require_admin and not (principal.is_admin or principal.is_system or has_priv_sid):
        logger.warning(
            "pipe_acl_denied",
            reason="non_admin_user",
            username=principal.username,
            sid=principal.sid,
        )
        raise PipeSecurityError(
            "PIPE_ACL_DENIED",
            f"Non-admin user '{principal.username}' is forbidden from accessing CAD/BIM Named Pipe.",
        )

    if allowed_sids is not None and not in_allowlist and not principal.is_system:
        logger.warning(
            "pipe_acl_denied",
            reason="sid_not_in_allowlist",
            username=principal.username,
            sid=principal.sid,
        )
        raise PipeSecurityError(
            "PIPE_ACL_DENIED",
            f"Caller SID '{principal.sid}' is not in the Pipe allowlist.",
        )

    logger.info(
        "pipe_acl_allowed",
        username=principal.username,
        sid=principal.sid,
        is_admin=principal.is_admin,
    )
    return principal


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        if "\x00" in val:
            raise PipeSecurityError("UNSAFE_INPUT", "Null byte detected in pipe parameter string.")
        cleaned = "".join(ch for ch in val if ch in ("\t", "\n", "\r") or ord(ch) > _CONTROL_CHAR_ORD_MAX)
        return cleaned
    if isinstance(val, list):
        return [_sanitize_value(item) for item in val]
    if isinstance(val, dict):
        return {str(k): _sanitize_value(v) for k, v in val.items()}
    return val


def sanitize_pipe_payload(
    action: str,
    params: dict[str, Any],
    *,
    target_software: str,
    approved: bool = False,
    undo_group_active: bool = False,
    file_path: Optional[str] = None,
    project_root: Optional[str] = None,
) -> dict[str, Any]:
    """Sanitize Named Pipe arguments and enforce command_registry.json contract."""
    if not isinstance(params, dict):
        raise PipeSecurityError("UNSAFE_INPUT", "Pipe params must be a JSON object.")

    try:
        validate_command_dispatch(
            action,
            target_software=target_software,
            approved=approved,
            undo_group_active=undo_group_active,
            file_path=file_path,
            project_root=project_root,
        )
    except CommandContractError as exc:
        logger.warning(
            "pipe_command_contract_rejected",
            action=action,
            target_software=target_software,
            reason=str(exc),
        )
        raise PipeSecurityError("COMMAND_CONTRACT_VIOLATION", str(exc)) from exc

    return _sanitize_value(params)


class PipeRateLimiter:
    """Thread-safe sliding-window rate limiter for CAD/BIM Named Pipe calls."""

    def __init__(self, *, max_requests: int = 60, window_seconds: float = 10.0) -> None:
        if max_requests <= 0 or window_seconds <= 0:
            raise ValueError("max_requests and window_seconds must be positive.")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_and_record(self, key: str) -> None:
        """Raise PipeSecurityError if caller exceeds the sliding-window quota."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._buckets.setdefault(key, deque())
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                logger.warning(
                    "pipe_rate_limit_exceeded",
                    caller_key=key,
                    max_requests=self.max_requests,
                    window_seconds=self.window_seconds,
                )
                raise PipeSecurityError(
                    "PIPE_RATE_LIMIT_EXCEEDED",
                    f"Rate limit exceeded ({self.max_requests} requests / {self.window_seconds}s).",
                )
            dq.append(now)
