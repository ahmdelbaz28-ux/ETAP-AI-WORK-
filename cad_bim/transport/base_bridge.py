"""cad_bim/transport/base_bridge.py — Stage 0 Abstract Desktop Bridge Base Class.

Provides unified connection lifecycle, Feature Flag Governance, ACL validation,
rate limiting, 30s timeout handling, exponential backoff, and asyncio.Lock safety
for AutoCAD and Revit bridges.
"""

from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from typing import Any, Optional

import structlog

from api.feature_flags import is_strict_feature_enabled
from cad_bim.transport.named_pipe_protocol import (
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeTargetSoftware,
)
from cad_bim.transport.security import (
    PipeCallerPrincipal,
    PipeRateLimiter,
    PipeSecurityError,
    sanitize_pipe_payload,
    validate_pipe_acl,
)

logger = structlog.get_logger("cad_bim.transport.base_bridge")


class BridgeFeatureDisabledError(PermissionError):
    """Raised fail-closed when the bridge's feature flag is inactive."""


class BaseDesktopBridge(ABC):
    """Abstract base class for AutoCAD & Revit desktop bridges."""

    target_software: PipeTargetSoftware
    feature_flag_key: str = "cad_desktop_bridge"
    command_feature_flag_key: str = "cad_desktop_bridge"
    default_timeout_sec: float = 30.0

    def __init__(
        self,
        *,
        pipe_name: str,
        rate_limiter: Optional[PipeRateLimiter] = None,
        max_retries: int = 3,
        base_backoff_sec: float = 0.25,
        max_backoff_sec: float = 10.0,
        seed: int = 42,
    ) -> None:
        self.pipe_name = pipe_name
        self._lock = asyncio.Lock()
        self._connected = False
        self._rate_limiter = rate_limiter or PipeRateLimiter()
        self._max_retries = max_retries
        self._base_backoff_sec = base_backoff_sec
        self._max_backoff_sec = max_backoff_sec
        self._rng = random.Random(seed)

    @property
    def is_connected(self) -> bool:
        return self._connected

    def ensure_feature_enabled(self) -> None:
        """Fail-closed check against api/feature_flags.py governance."""
        if not is_strict_feature_enabled(self.feature_flag_key, default=False):
            raise BridgeFeatureDisabledError(
                f"FEATURE_FLAG_DISABLED: '{self.feature_flag_key}' is disabled."
            )
        if (
            self.command_feature_flag_key
            and self.command_feature_flag_key != self.feature_flag_key
            and not is_strict_feature_enabled(self.command_feature_flag_key, default=False)
        ):
            raise BridgeFeatureDisabledError(
                f"FEATURE_FLAG_DISABLED: '{self.command_feature_flag_key}' is disabled."
            )

    def _compute_backoff_delay(self, attempt: int) -> float:
        exp = min(self._max_backoff_sec, self._base_backoff_sec * (2**attempt))
        jitter = self._rng.uniform(0.0, min(0.25, exp * 0.25))
        return round(exp + jitter, 4)

    @abstractmethod
    async def _open_connection(self) -> None:
        """Establish low-level transport connection to the desktop process."""

    @abstractmethod
    async def _close_connection(self) -> None:
        """Close low-level transport connection."""

    @abstractmethod
    async def _dispatch_raw(self, request: PipeCommandRequest) -> PipeCommandResponse:
        """Transmit validated request frame and await response frame."""

    async def connect(self, *, principal: Optional[PipeCallerPrincipal] = None) -> None:
        """Authenticate caller ACL and establish connection with exponential backoff."""
        self.ensure_feature_enabled()
        validate_pipe_acl(principal, require_admin=True)
        async with self._lock:
            if self._connected:
                return
            last_exc: Exception | None = None
            for attempt in range(self._max_retries):
                try:
                    await self._open_connection()
                    self._connected = True
                    logger.info(
                        "desktop_bridge_connected",
                        target=self.target_software.value,
                        pipe_name=self.pipe_name,
                        attempt=attempt + 1,
                    )
                    return
                except Exception as exc:
                    last_exc = exc
                    if attempt + 1 < self._max_retries:
                        delay = self._compute_backoff_delay(attempt)
                        logger.warning(
                            "desktop_bridge_connect_retry",
                            target=self.target_software.value,
                            attempt=attempt + 1,
                            delay_sec=delay,
                            error=str(exc),
                        )
                        await asyncio.sleep(delay)
            raise ConnectionError(
                f"Failed to connect to {self.target_software.value} bridge after {self._max_retries} attempts: {last_exc}"
            ) from last_exc

    async def disconnect(self) -> None:
        async with self._lock:
            if self._connected:
                await self._close_connection()
                self._connected = False
                logger.info("desktop_bridge_disconnected", target=self.target_software.value)

    async def send_command(
        self,
        request: PipeCommandRequest,
        *,
        principal: Optional[PipeCallerPrincipal] = None,
    ) -> PipeCommandResponse:
        """Validate Feature Flags, ACL, rate limit, registry contract, and dispatch with timeout."""
        self.ensure_feature_enabled()
        caller = validate_pipe_acl(principal, require_admin=True)
        self._rate_limiter.check_and_record(f"{caller.sid}:{request.session_id or 'default'}")

        if request.target_software != self.target_software:
            raise PipeSecurityError(
                "TARGET_MISMATCH",
                f"Request target '{request.target_software.value}' does not match bridge '{self.target_software.value}'.",
            )

        clean_params = sanitize_pipe_payload(
            request.action,
            request.params,
            target_software=self.target_software.value,
            approved=request.approved,
            undo_group_active=request.undo_group_active,
            file_path=request.file_path,
            project_root=request.project_root,
        )
        sanitized_req = request.model_copy(update={"params": clean_params})
        timeout = min(request.timeout_sec or self.default_timeout_sec, 300.0)

        async with self._lock:
            if not self._connected:
                raise ConnectionError(
                    f"{self.target_software.value} bridge is not connected."
                )
            try:
                async with asyncio.timeout(timeout):
                    return await self._dispatch_raw(sanitized_req)
            except TimeoutError:
                logger.error(
                    "desktop_bridge_timeout",
                    target=self.target_software.value,
                    action=sanitized_req.action,
                    timeout_sec=timeout,
                )
                return PipeCommandResponse(
                    message_type="error",
                    request_id=sanitized_req.request_id,
                    success=False,
                    error=PipeErrorInfo(
                        code="BRIDGE_TIMEOUT",
                        message=f"Desktop bridge timed out after {timeout}s waiting for '{sanitized_req.action}'.",
                        retryable=True,
                    ),
                )

    async def health_check(self, *, principal: Optional[PipeCallerPrincipal] = None) -> dict[str, Any]:
        """Return bridge readiness snapshot without mutating CAD/BIM state."""
        return {
            "target_software": self.target_software.value,
            "pipe_name": self.pipe_name,
            "connected": self._connected,
            "feature_enabled": is_strict_feature_enabled(self.feature_flag_key, default=False),
            "command_feature_enabled": is_strict_feature_enabled(
                self.command_feature_flag_key, default=False
            ),
            "principal_checked": principal.username if principal else None,
        }
