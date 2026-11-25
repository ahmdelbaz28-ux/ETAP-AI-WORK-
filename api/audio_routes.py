"""
api/audio_routes.py — Bilingual Voice & Audio Processing Router for AhmedETAP
=============================================================================

Provides secure endpoints for:
  - Voice transcribed prompt sanitization and prompt-injection defense
  - Filtering control codes, script tags, and malicious injection vectors
  - Normalizing whitespace and formatting for engineering AI agent ingestion
"""

from __future__ import annotations

import logging
import re
from typing import Final

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from api.dependencies import CurrentUser, require_role
from api.rate_limit import get_authenticated_or_ip_key, limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/audio", tags=["Audio"])

_ALLOWED_AUDIO_ROLES: Final[tuple[str, ...]] = (
    "viewer",
    "operator",
    "analyst",
    "engineer",
    "lead_engineer",
    "checker",
    "auditor",
    "safety_officer",
    "admin",
)

# Prompt injection and jailbreak patterns to defang/filter
PROMPT_INJECTION_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior)\s+instructions\b"),
    re.compile(r"(?i)\bsystem\s+prompt\b"),
    re.compile(r"(?i)\byou\s+are\s+now\b"),
    re.compile(r"(?i)\bdeveloper\s+mode\b"),
    re.compile(r"(?i)\bjailbreak\b"),
    re.compile(r"(?i)\boverride\s+safety\s+guidelines\b"),
]


def sanitize_transcribed_text(raw_text: str) -> str:
    """
    Sanitizes voice-transcribed input to prevent prompt injection attacks,
    strips non-printable control characters, and normalizes whitespace.
    """
    if not isinstance(raw_text, str):
        raise ValueError("Transcript payload must be a string.")
    if not raw_text:
        return ""

    # 1. Remove non-printable control characters using space boundary so words never fuse
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", " ", raw_text)

    # 2. Neutralize code injection and template formatting markers
    cleaned = cleaned.replace("`", "'").replace("${", "{").replace("}}", "} ")

    # 3. Filter prompt injection attempts
    for pat in PROMPT_INJECTION_PATTERNS:
        cleaned = pat.sub("[FILTERED]", cleaned)

    # 4. Normalize multi-whitespace
    return re.sub(r"\s+", " ", cleaned).strip()


class SanitizeRequest(BaseModel):
    """Payload for transcribed voice text sanitization."""

    text: str = Field(..., max_length=10000, description="Raw transcribed voice text to sanitize")


class SanitizeResponse(BaseModel):
    """Sanitized voice output response."""

    success: bool = True
    sanitized_text: str
    original_length: int
    sanitized_length: int


@router.post(
    "/sanitize",
    response_model=SanitizeResponse,
    status_code=status.HTTP_200_OK,
    summary="Sanitize transcribed voice input",
    description="Filters control characters, prompt injection patterns, and template strings from voice transcripts.",
)
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)
async def sanitize_audio_transcript(
    request: Request,
    payload: SanitizeRequest,
    current_user: CurrentUser = Depends(require_role(*_ALLOWED_AUDIO_ROLES)),  # noqa: B008
) -> SanitizeResponse:
    """Sanitize voice-transcribed text behind authentication, RBAC, and rate limiting (fail-closed)."""
    _ = request, current_user
    try:
        raw = payload.text
        sanitized = sanitize_transcribed_text(raw)
        return SanitizeResponse(
            success=True,
            sanitized_text=sanitized,
            original_length=len(raw),
            sanitized_length=len(sanitized),
        )
    except Exception as exc:
        logger.warning("Audio transcript sanitization failed (fail-closed): %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "AUDIO_SANITIZE_FAILED",
                "message": "Voice transcript sanitization failed; raw input rejected.",
            },
        ) from exc
