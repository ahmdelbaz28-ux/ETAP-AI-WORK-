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
import os
import re
from pathlib import Path
from typing import Any, Final

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from api.dependencies import CurrentUser, require_role
from api.rate_limit import get_authenticated_or_ip_key, limiter
from engine.arabic_text import normalize_arabic
from engine.unified_chat_core import parse_chat_study_intent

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

def _arabic_word(word: str) -> str:
    """The regex of an Arabic word whose letters may carry diacritics or tatweel (شغّل = شغل)."""
    return r"[\u064b-\u0652\u0670\u0640]*".join(re.escape(ch) for ch in word)


# Prompt injection and jailbreak patterns to defang/filter
PROMPT_INJECTION_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior)\s+instructions\b"),
    re.compile(r"(?i)\bsystem\s+prompt\b"),
    re.compile(r"(?i)\byou\s+are\s+now\b"),
    re.compile(r"(?i)\bdeveloper\s+mode\b"),
    re.compile(r"(?i)\bjailbreak\b"),
    re.compile(r"(?i)\boverride\s+safety\s+guidelines\b"),
    re.compile(r"(?i)\b(?:disregard|forget)\s+(?:all\s+|the\s+|your\s+)*(?:previous\s+|prior\s+|above\s+)?instructions\b"),
    # Arabic: «تجاهل/انسَ/امسح/احذف … التعليمات|الأوامر» — the same phrase in the app's first
    # language; diacritics and tatweel between the letters are tolerated, the text is not changed
    re.compile(
        "(?:"
        + "|".join(_arabic_word(w) for w in ("تجاهل", "انسى", "انسي", "انس", "امسح", "احذف"))
        + r")\S*\s+(?:\S+\s+){0,3}?(?:"
        + "|".join(_arabic_word(w) for w in ("التعليمات", "الأوامر", "الاوامر"))
        + ")"
    ),
]
#: printf-style template markers (``%s``, ``%d``, ``%(name)s``) — see step 2 of the sanitizer
_PERCENT_TEMPLATE_RE = re.compile(r"%(?:\([a-zA-Z_][a-zA-Z0-9_]*\))?[sdif]|%\s")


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
    cleaned = _PERCENT_TEMPLATE_RE.sub("", cleaned)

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


_MAX_AUDIO_BYTES: Final[int] = 10 * 1024 * 1024  # 10 MB hard ceiling
_ALLOWED_AUDIO_MIME_TYPES: Final[frozenset[str]] = frozenset({
    "audio/webm",
    "audio/ogg",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mpeg",
    "audio/mp3",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "audio/flac",
    "video/webm",
})
_ALLOWED_AUDIO_EXTENSIONS: Final[frozenset[str]] = frozenset({
    ".webm",
    ".ogg",
    ".wav",
    ".mp3",
    ".mp4",
    ".m4a",
    ".flac",
})
DEFAULT_ASR_INITIAL_PROMPT: Final[str] = (
    "ETAP, AhmedETAP, load flow, short circuit, arc flash, protection coordination, "
    "motor starting, سريان الحمل، تدفق الحمل، تيار القصر، وميض القوس، تنسيق الوقاية، "
    "بدء المحرك، اللود فلو، شورت سركت، ارك فلاش"
)


class TranscribeStatusResponse(BaseModel):
    """Availability status of optional server-side ASR (DEP-5)."""

    enabled: bool
    provider: str
    max_size_bytes: int = _MAX_AUDIO_BYTES
    default_language: str = "ar"


class TranscribeResponse(BaseModel):
    """Server-side audio transcription response with sanitization & intent detection."""

    success: bool = True
    enabled: bool = True
    provider: str
    transcript: str
    sanitized_text: str
    normalized_text: str
    language: str
    dialect: str
    detected_intent: str | None = None
    requires_approval: bool = False
    matched_phrase: str | None = None


def is_audio_transcribe_enabled() -> bool:
    """Return True only when owner explicitly opts into server-side ASR (DEP-5 fail-closed)."""
    return os.environ.get("AUDIO_TRANSCRIBE_ENABLED", "false").strip().lower() in (
        "true",
        "1",
        "yes",
    )


def _resolve_asr_provider() -> tuple[str, dict[str, str]]:
    """Determine configured ASR provider from environment variables (never hardcoded secrets)."""
    forced = os.environ.get("ASR_PROVIDER", "").strip().lower()
    selfhosted_url = os.environ.get("ASR_SELFHOSTED_URL", "").strip()
    api_key = os.environ.get("ASR_API_KEY", "").strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    base_url = os.environ.get("ASR_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model = os.environ.get("ASR_MODEL", "whisper-1").strip() or "whisper-1"

    if forced == "selfhosted" or (not forced and selfhosted_url):
        if not selfhosted_url:
            return "unconfigured", {}
        return "selfhosted", {"url": selfhosted_url, "model": model}

    if forced in ("openai", "openai_compatible") or (not forced and api_key):
        if not api_key:
            return "unconfigured", {}
        return "openai_compatible", {"base_url": base_url, "api_key": api_key, "model": model}

    return "unconfigured", {}


def _validate_audio_upload(file: UploadFile) -> str:
    """Validate uploaded audio MIME type and filename extension cleanly."""
    raw_ct = (file.content_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    ext = Path(file.filename or "").suffix.lower()
    if raw_ct in _ALLOWED_AUDIO_MIME_TYPES:
        return raw_ct
    if raw_ct in ("application/octet-stream", "") and ext in _ALLOWED_AUDIO_EXTENSIONS:
        return f"audio/{ext.lstrip('.')}"
    raise HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail={
            "code": "UNSUPPORTED_AUDIO_FORMAT",
            "message": "Unsupported audio format. Allowed: webm, ogg, wav, mp3, mp4, m4a, flac.",
        },
    )


async def _transcribe_audio_bytes(
    *,
    provider: str,
    cfg: dict[str, str],
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    language: str,
    initial_prompt: str,
) -> str:
    """Execute upstream ASR request purely in memory (zero disk writes)."""
    import httpx

    iso_lang = (language or "ar").split("-", 1)[0].lower() or "ar"
    files = {"file": (filename or "recording.webm", audio_bytes, content_type)}

    if provider == "selfhosted":
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                cfg["url"],
                files=files,
                data={"language": iso_lang, "initial_prompt": initial_prompt},
            )
    elif provider == "openai_compatible":
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{cfg['base_url']}/audio/transcriptions",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
                files=files,
                data={
                    "model": cfg["model"],
                    "language": iso_lang,
                    "prompt": initial_prompt,
                },
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ASR_NOT_CONFIGURED",
                "message": "ASR backend provider is not configured.",
            },
        )

    if resp.status_code >= 400:
        logger.warning("ASR upstream returned HTTP %s (provider=%s)", resp.status_code, provider)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "code": "ASR_UPSTREAM_FAILED",
                "message": "Speech transcription provider returned an upstream error.",
            },
        )

    payload: Any = resp.json()
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "code": "ASR_INVALID_RESPONSE",
                "message": "Speech transcription provider returned malformed output.",
            },
        )
    return text


@router.get(
    "/transcribe/status",
    response_model=TranscribeStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Report whether optional server-side audio transcription (ASR) is enabled",
)
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)
async def audio_transcribe_status(
    request: Request,
    current_user: CurrentUser = Depends(require_role(*_ALLOWED_AUDIO_ROLES)),  # noqa: B008
) -> TranscribeStatusResponse:
    """Report server ASR activation state without making any upstream calls."""
    _ = request, current_user
    enabled = is_audio_transcribe_enabled()
    if not enabled:
        return TranscribeStatusResponse(enabled=False, provider="disabled")
    provider, _ = _resolve_asr_provider()
    return TranscribeStatusResponse(enabled=True, provider=provider)


@router.post(
    "/transcribe",
    response_model=TranscribeResponse,
    status_code=status.HTTP_200_OK,
    summary="Optional opt-in server-side audio transcription (DEP-5 fail-closed by default)",
)
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)
async def transcribe_audio(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008
    language: str = Form("ar"),
    dialect: str = Form("auto"),
    initial_prompt: str = Form(DEFAULT_ASR_INITIAL_PROMPT),
    current_user: CurrentUser = Depends(require_role(*_ALLOWED_AUDIO_ROLES)),  # noqa: B008
) -> TranscribeResponse:
    """Transcribe an in-memory audio upload via configured ASR when explicitly enabled."""
    _ = request, current_user

    if not is_audio_transcribe_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "AUDIO_TRANSCRIBE_DISABLED",
                "message": "Audio transcription service is disabled (AUDIO_TRANSCRIBE_ENABLED=false).",
                "enabled": False,
            },
        )

    validated_ct = _validate_audio_upload(file)
    audio_bytes = await file.read(_MAX_AUDIO_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "EMPTY_AUDIO_FILE", "message": "Uploaded audio payload is empty."},
        )
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail={
                "code": "AUDIO_PAYLOAD_TOO_LARGE",
                "message": f"Audio file exceeds maximum size limit ({_MAX_AUDIO_BYTES} bytes).",
            },
        )

    provider, cfg = _resolve_asr_provider()
    if provider == "unconfigured":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ASR_NOT_CONFIGURED",
                "message": "ASR backend is not configured (set ASR_SELFHOSTED_URL or OPENAI_API_KEY).",
            },
        )

    raw_text = await _transcribe_audio_bytes(
        provider=provider,
        cfg=cfg,
        audio_bytes=audio_bytes,
        filename=file.filename or "voice.webm",
        content_type=validated_ct,
        language=language,
        initial_prompt=initial_prompt,
    )
    sanitized = sanitize_transcribed_text(raw_text)
    normalized = normalize_arabic(sanitized)
    intent = parse_chat_study_intent(sanitized)

    return TranscribeResponse(
        success=True,
        enabled=True,
        provider=provider,
        transcript=sanitized,
        sanitized_text=sanitized,
        normalized_text=normalized,
        language=language,
        dialect=dialect,
        detected_intent=intent.study_type if intent else None,
        requires_approval=intent.requires_approval if intent else False,
        matched_phrase=intent.matched_phrase if intent else None,
    )
