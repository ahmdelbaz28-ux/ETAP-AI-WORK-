"""
api/chat_stream.py — Server-side LLM chat streaming (P4b & S1 BYOK).

``POST /api/v1/chat/stream`` accepts ``{session_id, messages[],
provider?, model?}`` (NO API keys in body payload) and replies with a unified SSE envelope::

    event: token  data: {"delta": "..."}    per generated chunk
    event: done   data: {...}               on successful completion
    event: error  data: {"code", "message"} on failure

Credential & Header Resolution (Channel Boundaries):
- Canonical Stream Channel: ``X-User-LLM-Key`` and ``X-User-LLM-Provider``
  are the ONLY client credential headers accepted for SSE chat streaming
  (consumed solely by ``ui/src/lib/llm-chat.ts:1219`` and allowed in CORS).
- Legacy Channel: ``x-active-*`` headers are legacy REST-only credentials used by
  ``ui/src/lib/api.ts:21-35`` (which may configure custom base URLs ignored by the streaming
  resolver) and are STRICTLY NOT accepted or consumed on the /api/v1/chat/stream path
  to prevent inadvertent credential disclosure.
- Resolution Precedence: Server environment keys (OPENAI_API_KEY / ANTHROPIC_API_KEY /
  GEMINI_API_KEY) take precedence. If server keys are missing, an authorized client BYOK
  header key (X-User-LLM-Key) is used. If neither is present, HTTP 503 is returned.

Security invariants:
1. No keys in body payload — schema uses ``extra="forbid"`` so any client-supplied
   credential field in JSON body is rejected with 422. BYOK credentials must be passed
   via transport headers only.
2. Provider allowlist — only OpenAI-compatible, Anthropic, and Gemini adapters,
   reusing ui/api/llm-proxy.js wire patterns (SSE framing, ``[DONE]``
   sentinel, Anthropic ``content_block_delta``).
3. Zero credential leakage — client and server keys NEVER appear in logs or client-facing
   error bodies. Upstream failures are sanitized via ``sanitize_error_text`` with
   ``extra_secrets`` redaction before emission.
4. Auth required — Bearer access token via get_current_user_from_header
   (mirrors the P4a agent-exec path).
5. Per-user rate limiting — bounded sliding window (platform rule).
6. Output Privacy Gating — LLM response message content capture into Langfuse/external
   observability is strictly gated behind the ``langfuse_output_capture`` feature flag
   (zero content logged when flag is disabled).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import math
import os
import re
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing_extensions import Annotated

from api.dependencies import CurrentUser, get_current_user_from_header
from core.retry import get_retry_backoff_delay, is_transient_http_status
from integrations.llm_request_params import (
    anthropic_message_params,
    gemini_generation_config,
    openai_chat_params,
)

logger = logging.getLogger("api.chat_stream")

SSE_DATA_PREFIX = "data:"
_CONTENT_TYPE_JSON = "application/json"
_SAFE_SESSION_ID_PATTERN = r"[^A-Za-z0-9_-]"

router = APIRouter(prefix="/api/v1/chat", tags=["chat-stream"])

# ─── Configuration ─────────────────────────────────────────────────────────
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 32_000
MAX_SESSION_ID_CHARS = 128
MAX_ERROR_ECHO_CHARS = 300
MAX_STREAM_RETRIES = 2
_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.25, 0.75)
DEFAULT_STUDY_CACHE_TTL_SECONDS = 86_400
DEFAULT_SSE_HEARTBEAT_SECONDS = 15.0

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _get_sse_heartbeat_seconds() -> float:
    """Return SSE heartbeat keepalive interval in seconds (`0` disables heartbeats)."""
    raw = os.environ.get("SSE_HEARTBEAT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_SSE_HEARTBEAT_SECONDS
    try:
        val = float(raw)
        return val if val >= 0 else DEFAULT_SSE_HEARTBEAT_SECONDS
    except ValueError:
        return DEFAULT_SSE_HEARTBEAT_SECONDS


def _get_study_cache_ttl_seconds() -> int:
    raw = os.environ.get("CHAT_STUDY_CACHE_TTL_SECONDS", "").strip()
    if not raw:
        return DEFAULT_STUDY_CACHE_TTL_SECONDS
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_STUDY_CACHE_TTL_SECONDS


def _get_engine_version() -> str:
    try:
        return (_REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def _get_prompts_manifest_version() -> str:
    try:
        data = json.loads((_REPO_ROOT / "prompts.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "unknown").strip()
    except (OSError, ValueError):
        return "unknown"

RATE_LIMIT_REQUESTS = 30  # chat streams per...
RATE_LIMIT_WINDOW_SECONDS = 60.0  # ...60 s sliding window per user
MAX_RATE_BUCKETS = 4096  # bounded per-user bucket map (self-pruning)

UPSTREAM_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

# ─── Providers (M4.5: derived from the single policy point) ─────────────────
#
# config/llm-provider-policy.json is THE provider policy decision point.
# Everything below is derived from it at import time — a provider added,
# removed, renamed or re-keyed there changes this module automatically.
# Import failures are fail-closed: a missing/invalid policy breaks the import
# instead of silently serving a stale hard-coded allow-list.
from integrations.provider_policy import (
    allowed_provider_ids as _policy_allowed,
)
from integrations.provider_policy import (  # noqa: E402  (placed after config consts)
    chat_capable_provider_ids as _policy_chat_capable,
)
from integrations.provider_policy import (  # noqa: E402  (placed after config consts)
    provider_api_type as _policy_api_type,
)
from integrations.provider_policy import (  # noqa: E402  (placed after config consts)
    provider_defaults as _policy_defaults,
)
from integrations.provider_policy import (
    provider_env_map as _policy_env_map,
)

_POLICY_ENV = _policy_env_map()                      # {pid: {api_key, base_url, model}}
_POLICY_DEFAULTS = _policy_defaults("chat_stream")   # {pid: {base_url, default_model}}
_POLICY_ALL_DEFAULTS = _policy_defaults(None)        # every enabled provider

SUPPORTED_PROVIDERS: tuple[str, ...] = _policy_allowed("chat_stream")

#: Providers the chat endpoint can serve: the ``chat_stream`` surface (server
#: env keys) PLUS every ``byok`` provider whose wire type the chat adapters
#: implement (encrypted key store + user-supplied base URL / model).
CHAT_PROVIDER_IDS: tuple[str, ...] = _policy_chat_capable()


def _api_type(provider_id: str) -> str:
    """Wire protocol of ``provider_id`` (from the policy)."""
    try:
        return _policy_api_type(provider_id)
    except Exception:  # noqa: BLE001 — unknown providers fall back to openai
        return "openai"

# Environment variables holding server-side provider configuration.
# NAMES are safe to expose; VALUES never leave the box.
PROVIDER_API_KEY_ENV = {pid: cfg["api_key"] for pid, cfg in _POLICY_ENV.items() if pid in SUPPORTED_PROVIDERS}
PROVIDER_BASE_URL_ENV = {pid: cfg["base_url"] for pid, cfg in _POLICY_ENV.items() if pid in SUPPORTED_PROVIDERS}
PROVIDER_DEFAULT_BASE_URL = {pid: d["base_url"] for pid, d in _POLICY_DEFAULTS.items()}
PROVIDER_MODEL_ENV = {pid: cfg["model"] for pid, cfg in _POLICY_ENV.items() if pid in SUPPORTED_PROVIDERS}
PROVIDER_DEFAULT_MODEL = {pid: d["default_model"] for pid, d in _POLICY_DEFAULTS.items()}

ANTHROPIC_VERSION_HEADER = "2023-06-01"

# Secret-shaped strings inside upstream bodies (defence-in-depth on top of
# exact env-value redaction in sanitize_error_text).
_SECRET_SHAPE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{6,}|AIza[0-9A-Za-z_-]{16,}|xox[a-zA-Z]-[A-Za-z0-9-]{6,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._~+/-]{10,}|([?&](?:api_?key|key|token)=)([^&\s]+))"
)


# ─── Errors ────────────────────────────────────────────────────────────────
class UpstreamProviderError(Exception):
    """Upstream LLM provider returned a non-OK / in-band error response."""

    def __init__(self, upstream_status: int, body_text: str) -> None:
        super().__init__(body_text)
        self.upstream_status = upstream_status
        self.body_text = body_text


# ─── Request models ────────────────────────────────────────────────────────
class ChatMessageIn(BaseModel):
    role: str = Field(pattern="^(system|user|assistant)$")
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class ChatStreamRequest(BaseModel):
    """Wire contract for POST /api/v1/chat/stream.

    ``extra="forbid"`` is deliberate SECURITY: a request carrying any
    credential-ish extra field in the JSON payload (apiKey / api_key / token ...)
    is rejected outright with 422.
    Client-supplied BYOK keys MUST be passed via transport headers (X-User-LLM-Key),
    never in the request body. Server environment keys take precedence; when absent,
    authorized header keys are utilized securely without logging.
    """

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=MAX_SESSION_ID_CHARS)
    messages: List[ChatMessageIn] = Field(min_length=1, max_length=MAX_MESSAGES)
    provider: Optional[str] = Field(default=None, min_length=1, max_length=64)
    model: Optional[str] = Field(default=None, min_length=1, max_length=128)
    project_id: Optional[str] = Field(default=None, max_length=128)
    active_revision: Optional[str] = Field(default=None, max_length=64)
    # F-6af2435146 (missing size limit): system_data is caller-controlled and
    # used downstream for cache keying / system snapshotting. Bound it at the
    # request model: max nesting depth and max serialized size, rejected with 422.
    system_data: Optional[dict[str, Any]] = Field(default=None)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=32_768)
    stop: Optional[List[Annotated[str, Field(min_length=1, max_length=256)]]] = Field(
        default=None,
        max_length=8,
    )

    @field_validator("system_data")
    @classmethod
    def _system_data_must_be_bounded(cls, value: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """Reject oversized/deeply-nested system_data payloads (422)."""
        if value is None:
            return None

        max_depth = 12
        max_serialized_bytes = 64 * 1024  # 64 KiB

        def _check_depth(node: Any, depth: int) -> None:
            if depth > max_depth:
                raise ValueError(f"system_data exceeds maximum nesting depth of {max_depth}")
            if isinstance(node, dict):
                for k, v in node.items():
                    _check_depth(k, depth + 1)
                    _check_depth(v, depth + 1)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    _check_depth(item, depth + 1)

        _check_depth(value, 0)

        try:
            serialized = json.dumps(value, default=str)
        except (TypeError, ValueError) as exc:
            raise ValueError("system_data must be JSON-serializable") from exc
        if len(serialized.encode("utf-8")) > max_serialized_bytes:
            raise ValueError(
                f"system_data exceeds maximum serialized size of {max_serialized_bytes} bytes"
            )
        return value

    @field_validator("provider")
    @classmethod
    def _provider_must_be_chat_capable(cls, value: Optional[str]) -> Optional[str]:
        """Reject providers the chat endpoint cannot serve (422).

        The allow-list is derived from the policy document: the ``chat_stream``
        surface (server env keys) plus every ``byok`` provider whose wire type
        the chat adapters implement.
        """
        if value is None:
            return None
        pid = value.strip().lower()
        if pid not in CHAT_PROVIDER_IDS:
            raise ValueError(
                f"provider '{pid}' is not available for chat streaming",
            )
        return pid


class ProviderConfig(BaseModel):
    """Resolved server-side provider configuration (never serialized out)."""

    id: str
    api_key: str
    base_url: str
    model: str
    api_type: str = "openai"
    #: Per-request overrides carried to the upstream adapter.
    max_tokens: Optional[int] = None
    stop: Optional[List[str]] = None


def _env_provider_config(provider_id: str, model: Optional[str]) -> Optional[ProviderConfig]:
    """Resolve a provider from the server environment (admin-configured key)."""
    env_cfg = _POLICY_ENV.get(provider_id)
    if not env_cfg:
        return None
    api_key = os.environ.get(env_cfg["api_key"], "").strip()
    if not api_key:
        return None
    defaults = _POLICY_ALL_DEFAULTS.get(provider_id, {})
    base_url = (
        os.environ.get(env_cfg["base_url"], "").strip().rstrip("/")
        or defaults.get("base_url", "").strip().rstrip("/")
    )
    resolved_model = (
        (model or "").strip()
        or os.environ.get(env_cfg["model"], "").strip()
        or defaults.get("default_model", "").strip()
    )
    if not base_url or not resolved_model:
        return None
    return ProviderConfig(
        id=provider_id,
        api_key=api_key,
        base_url=base_url,
        model=resolved_model,
        api_type=_api_type(provider_id),
    )


def _stored_provider_config(
    provider_id: str,
    model: Optional[str],
    tenant_id: str = "default",
    user_id: str = "default",
) -> tuple[Optional[ProviderConfig], str]:
    """Resolve a provider from the encrypted BYOK key store.

    Returns ``(config, reason)`` where ``reason`` explains why no config could
    be built (empty when a config was produced).
    """
    try:
        from services.api_key_store import api_key_store

        stored = api_key_store.get_key(provider_id, tenant_id=tenant_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 — an unreadable store is "not configured"
        logger.warning("Provider key store unavailable for %s: %s", provider_id, exc)
        return None, "the encrypted provider key store is unavailable"

    if stored is None:
        return None, "no key is stored for this provider"
    if not stored.is_active:
        return None, "the stored key is deactivated"
    if not (stored.api_key or "").strip():
        return None, "the stored key is empty"

    from integrations.provider_policy import provider_is_custom_endpoint
    from services.api_key_store import validate_provider_base_url

    env_cfg = _POLICY_ENV.get(provider_id, {})
    defaults = _POLICY_ALL_DEFAULTS.get(provider_id, {})

    # Security: Only custom-endpoint providers may use a stored base_url.
    # Standard providers always use system/policy defaults.
    if provider_is_custom_endpoint(provider_id) and (stored.base_url or "").strip():
        base_url = validate_provider_base_url(stored.base_url.strip())
    else:
        base_url = (
            os.environ.get(env_cfg.get("base_url", ""), "").strip().rstrip("/")
            or defaults.get("base_url", "").strip().rstrip("/")
        )

    resolved_model = (
        (model or "").strip()
        or (stored.model_name or "").strip()
        or os.environ.get(env_cfg.get("model", ""), "").strip()
        or defaults.get("default_model", "").strip()
    )
    if not base_url:
        return None, "no base URL is configured for this provider"
    if not resolved_model:
        return None, "no model is configured for this provider"

    return (
        ProviderConfig(
            id=provider_id,
            api_key=stored.api_key.strip(),
            base_url=base_url,
            model=resolved_model,
            api_type=_api_type(provider_id),
        ),
        "",
    )


def _resolve_staging_default_provider(model: Optional[str]) -> str:
    """Return Staging default provider preference without changing Production order."""
    try:
        from api.environment import is_staging_environment
    except Exception:
        return ""
    if not is_staging_environment():
        return ""
    staging_pref = os.environ.get("STAGING_LLM_PROVIDER", "").strip().lower()
    if staging_pref and staging_pref in CHAT_PROVIDER_IDS:
        return staging_pref
    return "nvidia" if _env_provider_config("nvidia", model) is not None else ""


def _default_provider_candidates(model: Optional[str]) -> tuple[str, ...]:
    """Return ordered default provider IDs when caller omits ``provider``.

    Production and dev/test preserve ``SUPPORTED_PROVIDERS`` (``openai`` first).
    Honours ``LLM_DEFAULT_PROVIDER`` (or ``STAGING_LLM_PROVIDER`` / ``nvidia``
    in Staging when configured) cleanly before falling back to ``SUPPORTED_PROVIDERS``.
    """
    override = (
        os.environ.get("LLM_DEFAULT_PROVIDER", "").strip().lower()
        or _resolve_staging_default_provider(model)
    )
    if (
        override
        and override in CHAT_PROVIDER_IDS
        and _env_provider_config(override, model) is not None
    ):
        return (override, *(pid for pid in SUPPORTED_PROVIDERS if pid != override))
    return SUPPORTED_PROVIDERS


def resolve_provider_config(
    provider: Optional[str],
    model: Optional[str],
    user_api_key: Optional[str] = None,
    user_provider: Optional[str] = None,
    tenant_id: str = "default",
    user_id: str = "default",
) -> ProviderConfig:
    """Build the provider config from SERVER-SIDE environment or authorized BYOK header.

    Resolution order per provider:
      1. server environment key (providers on the ``chat_stream`` surface, or
         configured ``LLM_DEFAULT_PROVIDER`` / Staging ``nvidia`` default),
      2. the encrypted BYOK key store (providers on the ``byok`` surface —
         including the generic OpenAI/Anthropic compatible custom endpoints),
      3. an authorized client BYOK key header (``X-User-LLM-Key``) combined
         with the stored endpoint/model of the requested provider.

    Raises 503 when no provider can be configured.
    """
    effective_provider = (provider or user_provider or "").strip().lower() or None
    candidates = (effective_provider,) if effective_provider else _default_provider_candidates(model)
    chosen: Optional[ProviderConfig] = None
    missing: List[str] = []
    reasons: dict[str, str] = {}

    for pid in candidates:
        if pid not in CHAT_PROVIDER_IDS:
            missing.append(pid)
            reasons[pid] = "the provider is not available for chat streaming"
            continue

        env_cfg = _env_provider_config(pid, model)
        if env_cfg is not None:
            chosen = env_cfg
            break

        # The encrypted key store is only consulted for an EXPLICITLY requested
        # provider. Auto-selection stays deterministic (server env keys only),
        # so an operator's stored key can never silently change which provider
        # an un-targeted request uses.
        if effective_provider:
            stored_cfg, reason = _stored_provider_config(
                pid, model, tenant_id=tenant_id, user_id=user_id
            )
            if stored_cfg is not None:
                chosen = stored_cfg
                break
            if reason:
                reasons[pid] = reason

        missing.append(pid)

    # Fallback to BYOK user-supplied API key if server-side key is absent
    if chosen is None and user_api_key and user_api_key.strip():
        target_pid = (
            effective_provider if effective_provider in CHAT_PROVIDER_IDS else "openai"
        )
        stored_cfg, _ = _stored_provider_config(
            target_pid, model, tenant_id=tenant_id, user_id=user_id
        )
        if stored_cfg is not None:
            chosen = stored_cfg.model_copy(update={"api_key": user_api_key.strip()})
        else:
            env_cfg = _env_provider_config(target_pid, model)
            if env_cfg is None:
                defaults = _POLICY_ALL_DEFAULTS.get(target_pid, {})
                base_url = (
                    os.environ.get(
                        PROVIDER_BASE_URL_ENV.get(target_pid, ""),
                        "",
                    ).strip().rstrip("/")
                    or defaults.get("base_url", "").strip().rstrip("/")
                )
                resolved_model = (
                    (model or "").strip()
                    or os.environ.get(
                        PROVIDER_MODEL_ENV.get(target_pid, ""),
                        "",
                    ).strip()
                    or defaults.get("default_model", "").strip()
                )
                if base_url and resolved_model:
                    env_cfg = ProviderConfig(
                        id=target_pid,
                        api_key=user_api_key.strip(),
                        base_url=base_url,
                        model=resolved_model,
                        api_type=_api_type(target_pid),
                    )
            if env_cfg is not None:
                chosen = env_cfg

    if chosen is None:
        if effective_provider:
            code = "PROVIDER_NOT_CONFIGURED"
            detail = reasons.get(effective_provider, "")
            message = "Requested LLM provider is not configured on the server."
            if detail:
                message = f"Requested LLM provider is not configured: {detail}."
        else:
            code = "NO_LLM_PROVIDER_CONFIGURED"
            message = (
                "No LLM provider is configured on the server. Set OPENAI_API_KEY "
                "or ANTHROPIC_API_KEY in the server environment (admin action), "
                "store a key in Settings → AI Providers, or supply BYOK."
            )
        safe_code = re.sub(r"[^A-Za-z0-9_.-]", "", str(code or ""))[:32]
        safe_missing = ",".join(re.sub(r"[^A-Za-z0-9_.-]", "", str(m))[:32] for m in missing) or "-"
        logger.warning("chat stream rejected: %s (missing=%s)", safe_code, safe_missing)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": code, "message": message},
        )
    return chosen


# ─── Rate limiting (bounded window, per user) + per-tenant LLM spend cap ───
# P1-K (launch remediation): the previous per-process in-memory dict under-
# counted on multi-replica deployments (each replica granted its own full
# window). Counters now flow through api.distributed_counters — Redis adapter
# when configured (distributed), in-memory adapter retained as the fallback.

_LLM_SPEND_WINDOW_SECONDS = 86400  # daily counter window
#: H7: daily token ceiling per tenant applied in production when the operator has
#: not set LLM_SPEND_CAP_PER_TENANT_PER_DAY (raise/lower it via that variable).
DEFAULT_PRODUCTION_LLM_SPEND_CAP_PER_TENANT_PER_DAY = 2_000_000


def reset_chat_rate_limiter() -> None:
    """Clear counter state (used by tests and admin resets)."""
    from api.distributed_counters import reset_distributed_counters_for_tests

    reset_distributed_counters_for_tests()


def enforce_chat_rate_limit(user_id: str) -> None:
    """Allow at most RATE_LIMIT_REQUESTS per user in the window (distributed)."""
    from api.distributed_counters import incr_with_ttl

    hits = incr_with_ttl(f"chatrl:{user_id}", RATE_LIMIT_WINDOW_SECONDS)
    if hits > RATE_LIMIT_REQUESTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMITED",
                "message": "Too many chat requests. Please retry shortly.",
            },
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
        )


def check_llm_spend_allowance(tenant_id: str) -> None:
    """P1-K: per-tenant LLM spend gate — checked BEFORE the LLM call.

    Cap via LLM_SPEND_CAP_PER_TENANT_PER_DAY (total tokens/day). Unset or 0 →
    unlimited (counting still happens, so operators can enable the cap at any
    time without losing the running total)."""
    cap_raw = os.environ.get("LLM_SPEND_CAP_PER_TENANT_PER_DAY", "").strip()
    if not cap_raw:
        # H7: production must never run without a ceiling. Non-production keeps the
        # explicit opt-in behaviour (unset = unlimited) so local/test runs are untouched.
        try:
            from api.environment import is_production_environment

            if not is_production_environment():
                return
        except Exception:  # noqa: BLE001 — environment resolver unavailable: keep the safe default
            pass
        cap = DEFAULT_PRODUCTION_LLM_SPEND_CAP_PER_TENANT_PER_DAY
    else:
        try:
            cap = int(cap_raw)
        except ValueError:
            logger.warning("LLM_SPEND_CAP_PER_TENANT_PER_DAY is not an integer (%r) — cap disabled", cap_raw)
            return
        if cap <= 0:
            return
    from api.distributed_counters import get_counter

    key = f"llmspend:{tenant_id}"
    spent = get_counter(key, _LLM_SPEND_WINDOW_SECONDS)
    if spent >= cap:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "LLM_SPEND_CAP_REACHED",
                "message": (
                    f"Tenant daily LLM spend cap reached ({cap} tokens). "
                    "Retry after the daily window resets."
                ),
            },
            headers={"Retry-After": str(_LLM_SPEND_WINDOW_SECONDS)},
        )


def record_llm_spend(tenant_id: str, total_tokens: int) -> None:
    """Record actual token usage against the tenant's daily counter (P1-K)."""
    if total_tokens <= 0 or not tenant_id:
        return
    from api.distributed_counters import incr_with_ttl

    incr_with_ttl(f"llmspend:{tenant_id}", _LLM_SPEND_WINDOW_SECONDS, amount=int(total_tokens))


# ─── Secret redaction ──────────────────────────────────────────────────────
def _redact_secret_match(match: re.Match[str]) -> str:
    prefix = match.group(2)
    if prefix:
        return f"{prefix}[REDACTED]"
    return "[REDACTED]"


def sanitize_error_text(
    text: str, limit: int = MAX_ERROR_ECHO_CHARS, extra_secrets: Optional[List[str]] = None
) -> str:
    """Truncate and strip secret-shaped / configured-credential substrings."""
    out = _SECRET_SHAPE_RE.sub(_redact_secret_match, text or "")
    all_secrets: List[str] = list(extra_secrets or [])
    for env_name, env_value in os.environ.items():
        needle = (env_value or "").strip()
        if (
            needle
            and len(needle) >= 12
            and env_name.upper().endswith(("API_KEY", "TOKEN", "SECRET"))
        ):
            all_secrets.append(needle)
    for needle in all_secrets:
        if needle and len(needle) >= 8 and needle in out:
            out = out.replace(needle, "[REDACTED]")
    out = " ".join(out.split())  # collapse whitespace/newlines from upstream bodies
    if len(out) > limit:
        out = out[:limit] + "…"
    return out


def _build_http_client() -> httpx.AsyncClient:
    """Factory hook so tests can inject ``httpx.MockTransport`` clients."""
    return httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT)


# ─── Streaming accumulators (usage / finish reason / tool calls) ─────────────
_STREAM_USAGE_CTX: contextvars.ContextVar[Optional[Dict[str, int]]] = contextvars.ContextVar(
    "_STREAM_USAGE_CTX", default=None
)
_STREAM_INFO_CTX: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "_STREAM_INFO_CTX", default=None
)


def _record_stream_usage(
    *,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    total_tokens: Optional[int] = None,
) -> None:
    """Capture upstream token usage counts into the active stream's accumulator."""
    acc = _STREAM_USAGE_CTX.get()
    if acc is None:
        return
    if prompt_tokens is not None:
        acc["prompt_tokens"] = max(0, int(prompt_tokens))
    if completion_tokens is not None:
        acc["completion_tokens"] = max(0, int(completion_tokens))
    if total_tokens is not None:
        acc["total_tokens"] = max(0, int(total_tokens))
    elif "prompt_tokens" in acc or "completion_tokens" in acc:
        acc["total_tokens"] = acc.get("prompt_tokens", 0) + acc.get("completion_tokens", 0)


def _stream_info() -> Dict[str, Any]:
    """Per-attempt accumulator: ``finish_reason`` + normalized ``tool_calls``."""
    info = _STREAM_INFO_CTX.get()
    return info if info is not None else {}


def _record_finish(reason: Any) -> None:
    if reason:
        _stream_info()["finish_reason"] = str(reason)


def _normalize_tool_name(name: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]", "", str(name or ""))[:64]


def _merge_tool_call(slot: Dict[str, Any], *, call_id: Any = None, name: Any = None, args: Any = None) -> None:
    """Merge a streamed tool-call fragment into its slot (H5/C5 wire normalization)."""
    if call_id:
        slot["id"] = str(call_id)
    if name:
        slot["name"] = _normalize_tool_name(name)
    if args:
        slot["args_buffer"] = (slot.get("args_buffer") or "") + str(args)


def _tool_slot(index: Any) -> Dict[str, Any]:
    info = _stream_info()
    slots = info.setdefault("tool_calls", {})
    key = str(index) if index is not None else "0"
    return slots.setdefault(key, {"id": "", "name": "", "args_buffer": ""})


def _tool_calls_normalized(info: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Finish the accumulated tool calls: parse argument JSON (fail-closed to ``{}``)."""
    out: List[Dict[str, Any]] = []
    src = info if info is not None else _stream_info()
    for slot in (src.get("tool_calls") or {}).values():
        raw = (slot.get("args_buffer") or "").strip() or "{}"
        try:
            args = json.loads(raw)
        except ValueError:
            args = {}
        out.append(
            {
                "id": slot.get("id") or f"call_{len(out)}",
                "name": slot.get("name") or "",
                "arguments": args if isinstance(args, dict) else {},
            }
        )
    return out


#: Output-token budget per chat completion (the client may lower it via ``max_tokens``).
DEFAULT_MAX_OUTPUT_TOKENS = 4096


# ─── Upstream adapters (same wire patterns as ui/api/llm-proxy.js) ─────────
# C3/C4: token-limit and sampling parameters are derived from the per-model
# capability layer (integrations/llm_request_params) — a parameter a model
# rejects or ignores is never sent.
def _openai_tool_declaration(tool: dict) -> dict:
    """Internal tool definition → Chat Completions ``tools[]`` entry."""
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
        },
    }


def _openai_messages(payload_body: List[dict]) -> List[dict]:
    """Convert the internal message list into Chat Completions ``messages``.

    The internal history carries tool traffic in a provider-neutral shape (flat
    ``tool_calls`` with parsed arguments, ``role: "tool"`` results). Chat Completions needs
    ``tool_calls[].type == "function"`` with a nested ``function`` whose ``arguments`` is a
    JSON string, and tool results addressed by ``tool_call_id``.
    """
    out: List[dict] = []
    for m in payload_body:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [
                        {
                            "id": tc.get("id"),
                            "type": "function",
                            "function": {
                                "name": tc.get("name"),
                                "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                            },
                        }
                        for tc in m["tool_calls"]
                    ],
                }
            )
            continue
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id"),
                    "content": str(m.get("content", "")),
                }
            )
            continue
        out.append({"role": role, "content": m.get("content")})
    return out


async def _openai_upstream_tokens(
    client: httpx.AsyncClient,
    cfg: ProviderConfig,
    payload_body: List[dict],
    tools: Optional[List[dict]] = None,
) -> AsyncIterator[str]:
    """Yield content deltas from an OpenAI-compatible /chat/completions SSE."""
    url = f"{cfg.base_url}/chat/completions"
    body: Dict[str, Any] = {
        "model": cfg.model,
        "messages": _openai_messages(payload_body),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    body.update(openai_chat_params(cfg.model, max_tokens=cfg.max_tokens or DEFAULT_MAX_OUTPUT_TOKENS))
    if cfg.stop:
        body["stop"] = list(cfg.stop)
    if tools:
        # Chat Completions wire format: every declaration is {"type": "function", "function": {...}}.
        body["tools"] = [_openai_tool_declaration(t) for t in tools]
        body["tool_choice"] = "auto"
    headers = {"Content-Type": _CONTENT_TYPE_JSON, "Authorization": f"Bearer {cfg.api_key}"}
    async with client.stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            raise UpstreamProviderError(
                resp.status_code, (await resp.aread()).decode("utf-8", "replace")
            )
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line.startswith(SSE_DATA_PREFIX):
                continue
            data = line[len(SSE_DATA_PREFIX) :].strip()
            if data == "[DONE]":
                _mark_stream_end_if_unfinished()
                return
            try:
                parsed = json.loads(data)
            except ValueError:
                continue  # skip keep-alives / partial frames
            if parsed.get("error"):
                raise UpstreamProviderError(resp.status_code, data)
            usage = parsed.get("usage")
            if isinstance(usage, dict) and usage:
                _record_stream_usage(
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    total_tokens=usage.get("total_tokens"),
                )
            choices = parsed.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            if choice.get("finish_reason"):
                _record_finish(choice.get("finish_reason"))
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if content:
                yield str(content)
            for tc in delta.get("tool_calls") or []:
                _merge_tool_call(
                    _tool_slot(tc.get("index", 0)),
                    call_id=tc.get("id"),
                    name=(tc.get("function") or {}).get("name"),
                    args=(tc.get("function") or {}).get("arguments"),
                )
        _mark_stream_end_if_unfinished()


def _mark_stream_end_if_unfinished() -> None:
    """H5: a stream that ends without a terminal frame is reported as incomplete."""
    if not _stream_info().get("finish_reason"):
        _record_finish("incomplete")


def _anthropic_messages(payload_body: List[dict]) -> tuple[List[dict], List[dict]]:
    """Convert the internal message list into Anthropic ``(messages, system_blocks)``.

    Tool traffic is carried as native ``tool_use`` / ``tool_result`` content blocks.
    """
    system_blocks: List[dict] = []
    messages: List[dict] = []
    for m in payload_body:
        role = m.get("role")
        if role == "system":
            system_blocks.append({"type": "text", "text": str(m.get("content", ""))})
            continue
        if role == "assistant":
            blocks: List[dict] = []
            if (m.get("content") or "").strip():
                blocks.append({"type": "text", "text": str(m.get("content"))})
            for tc in m.get("tool_calls") or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.get("id"),
                        "name": tc.get("name"),
                        "input": tc.get("arguments") or {},
                    }
                )
            messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
            continue
        if role == "tool":
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": m.get("tool_call_id"),
                            "content": str(m.get("content", "")),
                        }
                    ],
                }
            )
            continue
        text = str(m.get("content", ""))
        if messages and messages[-1]["role"] == "user" and all(b.get("type") == "text" for b in messages[-1]["content"]):
            messages[-1]["content"][0]["text"] += "\n\n" + text  # roles must alternate
        else:
            messages.append({"role": "user", "content": [{"type": "text", "text": text}]})
    return messages, system_blocks


async def _anthropic_upstream_tokens(
    client: httpx.AsyncClient,
    cfg: ProviderConfig,
    payload_body: List[dict],
    tools: Optional[List[dict]] = None,
) -> AsyncIterator[str]:
    """Yield text deltas from the Anthropic /v1/messages SSE stream."""
    chat_messages, system_blocks = _anthropic_messages(payload_body)
    body: dict = {
        "model": cfg.model.replace("anthropic/", ""),
        "messages": chat_messages,
        "stream": True,
    }
    # Anthropic requires max_tokens; temperature/top_p/top_k are never sent (C4).
    body.update(anthropic_message_params(cfg.model, max_tokens=cfg.max_tokens or DEFAULT_MAX_OUTPUT_TOKENS))
    if cfg.stop:
        body["stop_sequences"] = list(cfg.stop)
    if system_blocks:
        # M2: the server system prompt is stable across turns — mark it cacheable.
        system_blocks[0]["cache_control"] = {"type": "ephemeral"}
        body["system"] = system_blocks
    if tools:
        body["tools"] = [
            {"name": t["name"], "description": t.get("description", ""), "input_schema": t.get("parameters") or {}}
            for t in tools
        ]
        body["tool_choice"] = {"type": "auto"}
    url = f"{cfg.base_url}/messages"
    headers = {
        "Content-Type": _CONTENT_TYPE_JSON,
        "x-api-key": cfg.api_key,
        "anthropic-version": ANTHROPIC_VERSION_HEADER,
    }
    block_index: Optional[str] = None
    async with client.stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            raise UpstreamProviderError(
                resp.status_code, (await resp.aread()).decode("utf-8", "replace")
            )
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line.startswith(SSE_DATA_PREFIX):
                continue
            try:
                parsed = json.loads(line[len(SSE_DATA_PREFIX) :].strip())
            except ValueError:
                continue
            event_type = parsed.get("type")
            if event_type == "message_start":
                msg_usage = (parsed.get("message") or {}).get("usage") or {}
                if isinstance(msg_usage, dict) and msg_usage:
                    _record_stream_usage(prompt_tokens=msg_usage.get("input_tokens"))
            elif event_type == "content_block_start":
                block = parsed.get("content_block") or {}
                block_index = str(parsed.get("index", 0))
                if block.get("type") == "tool_use":
                    _merge_tool_call(
                        _tool_slot(block_index),
                        call_id=block.get("id"),
                        name=block.get("name"),
                    )
            elif event_type == "content_block_delta":
                delta = parsed.get("delta") or {}
                if delta.get("type") == "input_json_delta":
                    _merge_tool_call(_tool_slot(block_index or parsed.get("index", 0)), args=delta.get("partial_json"))
                else:
                    text = delta.get("text")
                    if text:
                        yield str(text)
            elif event_type == "message_delta":
                delta_usage = parsed.get("usage") or {}
                if isinstance(delta_usage, dict) and delta_usage:
                    _record_stream_usage(completion_tokens=delta_usage.get("output_tokens"))
                if parsed.get("delta", {}).get("stop_reason"):
                    _record_finish(parsed["delta"]["stop_reason"])
            elif event_type == "message_stop":
                _mark_stream_end_if_unfinished()
                return
            elif event_type == "error":
                msg = parsed.get("error", {}).get("message") or "Anthropic stream error"
                raise UpstreamProviderError(resp.status_code, msg)
        _mark_stream_end_if_unfinished()


def _gemini_contents(payload_body: List[dict]) -> tuple[List[dict], Optional[str]]:
    """Convert the internal message list into Gemini ``(contents, system_text)``."""
    system_text: Optional[str] = None
    contents: List[dict] = []
    for m in payload_body:
        role = m.get("role")
        if role == "system":
            system_text = "\n\n".join(p for p in (system_text, str(m.get("content", ""))) if p)
            continue
        if role == "assistant":
            parts: List[dict] = []
            if (m.get("content") or "").strip():
                parts.append({"text": str(m.get("content"))})
            for tc in m.get("tool_calls") or []:
                parts.append({"functionCall": {"name": tc.get("name"), "args": tc.get("arguments") or {}}})
            contents.append({"role": "model", "parts": parts or [{"text": ""}]})
            continue
        if role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": m.get("name") or m.get("tool_call_id"),
                                "response": {"content": str(m.get("content", ""))},
                            }
                        }
                    ],
                }
            )
            continue
        contents.append({"role": "user", "parts": [{"text": str(m.get("content", ""))}]})
    return contents, system_text


def _build_gemini_payload(
    payload_body: List[dict], cfg: Optional[ProviderConfig] = None, tools: Optional[List[dict]] = None
) -> dict:
    """Construct Google Gemini contents payload with systemInstruction."""
    contents, system_text = _gemini_contents(payload_body)
    model = cfg.model if cfg is not None else ""
    generation_config = gemini_generation_config(
        model, max_tokens=(cfg.max_tokens if cfg is not None else None) or DEFAULT_MAX_OUTPUT_TOKENS
    )
    if cfg is not None and cfg.stop:
        generation_config["stopSequences"] = list(cfg.stop)
    body: dict = {"contents": contents, "generationConfig": generation_config}
    if system_text:
        body["systemInstruction"] = {"parts": [{"text": system_text}]}
    if tools:
        body["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                    }
                    for t in tools
                ]
            }
        ]
    return body


def _extract_gemini_deltas(data: str, status_code: int) -> List[str]:
    """Parse Gemini SSE JSON chunk and return text deltas, or raise on error."""
    try:
        parsed = json.loads(data)
    except ValueError:
        return []
    if parsed.get("error"):
        msg = parsed.get("error", {}).get("message") or "Gemini stream error"
        raise UpstreamProviderError(status_code, msg)
    deltas: List[str] = []
    candidates = parsed.get("candidates") or []
    if candidates:
        first = candidates[0]
        if first.get("finishReason"):
            _record_finish(first.get("finishReason"))
        for part in (first.get("content") or {}).get("parts") or []:
            text = part.get("text")
            if text:
                deltas.append(str(text))
            fn = part.get("functionCall")
            if fn:
                _merge_tool_call(
                    _tool_slot(len(_stream_info().get("tool_calls") or {})),
                    call_id=fn.get("name"),
                    name=fn.get("name"),
                    args=json.dumps(fn.get("args") or {}, ensure_ascii=False),
                )
    return deltas


def _extract_gemini_usage(data: str) -> None:
    """Capture usageMetadata token counts from Gemini SSE chunk when present."""
    try:
        parsed = json.loads(data)
    except ValueError:
        return
    usage_meta = parsed.get("usageMetadata")
    if isinstance(usage_meta, dict) and usage_meta:
        _record_stream_usage(
            prompt_tokens=usage_meta.get("promptTokenCount"),
            completion_tokens=usage_meta.get("candidatesTokenCount"),
            total_tokens=usage_meta.get("totalTokenCount"),
        )


async def _gemini_upstream_tokens(
    client: httpx.AsyncClient,
    cfg: ProviderConfig,
    payload_body: List[dict],
    tools: Optional[List[dict]] = None,
) -> AsyncIterator[str]:
    """Yield text deltas from Google Gemini streamGenerateContent SSE stream."""
    body = _build_gemini_payload(payload_body, cfg, tools)
    model_name = cfg.model.replace("gemini/", "").replace("google/", "")
    url = f"{cfg.base_url.rstrip('/')}/models/{model_name}:streamGenerateContent?alt=sse"
    headers = {
        "Content-Type": _CONTENT_TYPE_JSON,
        "x-goog-api-key": cfg.api_key,
    }
    async with client.stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            raise UpstreamProviderError(
                resp.status_code, (await resp.aread()).decode("utf-8", "replace")
            )
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line.startswith(SSE_DATA_PREFIX):
                continue
            data = line[len(SSE_DATA_PREFIX) :].strip()
            if not data:
                continue
            _extract_gemini_usage(data)
            for delta in _extract_gemini_deltas(data, resp.status_code):
                yield delta
        _mark_stream_end_if_unfinished()


#: Finish reasons that mean "the answer was cut short" or "refused" per wire type
#: (H5). Anything else that is not a normal stop is surfaced as-is.
_TRUNCATING_FINISH_REASONS = frozenset({"length", "max_tokens", "MAX_TOKENS"})
_REFUSAL_FINISH_REASONS = frozenset(
    {"content_filter", "refusal", "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
)


def classify_finish_reason(reason: Optional[str]) -> Dict[str, Any]:
    """Map a wire-specific finish reason to ``{truncated, refused}`` flags (H5)."""
    r = (reason or "").strip()
    return {
        "finish_reason": r or None,
        "truncated": r in _TRUNCATING_FINISH_REASONS,
        "refused": r in _REFUSAL_FINISH_REASONS,
        "incomplete": r in ("incomplete", "") or r is None,
    }


_UPSTREAM_ADAPTERS = {
    "openai": _openai_upstream_tokens,
    "anthropic": _anthropic_upstream_tokens,
    "gemini": _gemini_upstream_tokens,
}


# ─── SSE envelope helpers ──────────────────────────────────────────────────
def _sse(event: str, data: dict) -> str:
    return f"event: {event}\n{SSE_DATA_PREFIX} {json.dumps(data, ensure_ascii=False)}\n\n"


def _is_chat_failover_enabled() -> bool:
    """Return True when opt-in CHAT_FAILOVER=1/true is set in environment."""
    return os.environ.get("CHAT_FAILOVER", "").strip().lower() in ("1", "true", "yes", "on")


def _is_retryable_stream_error(exc: Exception) -> bool:
    """Only transient upstream failures (429, 5xx, timeout, transport) are retryable."""
    if isinstance(exc, UpstreamProviderError):
        return is_transient_http_status(exc.upstream_status)
    return isinstance(exc, (httpx.TimeoutException, httpx.HTTPError, ConnectionError, TimeoutError))


def _resolve_failover_configs(
    primary_cfg: ProviderConfig,
    *,
    is_byok: bool = False,
) -> List[ProviderConfig]:
    """Build ordered list of server-configured failover providers when CHAT_FAILOVER=1.

    Security invariant (Rule G7): user-supplied BYOK credentials are NEVER forwarded
    or re-targeted to another provider. Only server env-configured providers on the
    chat_stream surface are eligible as failover targets.
    """
    configs: List[ProviderConfig] = [primary_cfg]
    if is_byok or not _is_chat_failover_enabled():
        return configs
    for pid in SUPPORTED_PROVIDERS:
        if pid == primary_cfg.id:
            continue
        alt_cfg = _env_provider_config(pid, None)
        if alt_cfg is not None:
            configs.append(alt_cfg)
    return configs


def _drive_adapter(adapter, client, candidate, body, tools):
    """Call an upstream adapter with ``tools`` when its signature accepts them.

    Production adapters take ``tools``; narrower adapters (and test doubles) that
    predate tool calling are called without it instead of failing the stream.
    """
    import inspect

    params = inspect.signature(adapter).parameters
    if "tools" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return adapter(client, candidate, body, tools=tools)
    return adapter(client, candidate, body)


async def _chat_event_stream(
    session_id: str,
    messages: Sequence[ChatMessageIn | Dict[str, Any]],
    cfg: ProviderConfig,
    *,
    fallback_configs: Optional[List[ProviderConfig]] = None,
    tenant_id: str = "",
    context: Any = None,
    system_data: Optional[dict[str, Any]] = None,
) -> AsyncIterator[str]:
    """Drive the upstream adapter(s) and translate failures into SSE events.

    Trust boundary (api/chat_trust.py, C5/H2/M2):
    * the system prompt is ALWAYS the server-owned one (C1/C2);
    * engineering numbers are held back while streaming and released only after
      verification against tool results / retrieved text / the user's message;
    * the model can call the deterministic engine through tools — execution always
      requires human approval, reading persisted results does not;
    * truncation / refusal finish reasons are reported in ``done`` (H5).

    Applies bounded retry (``MAX_STREAM_RETRIES = 2``) on transient errors
    (HTTP 429, 5xx, timeout, connectivity) prior to first delta emission, and
    opt-in failover when ``fallback_configs`` / ``CHAT_FAILOVER=1`` is supplied.
    Errors NEVER echo secrets: every outward message passes through
    :func:`sanitize_error_text`; message CONTENT is never logged unless
    langfuse_output_capture is explicitly enabled.
    """
    from api.chat_retrieval import data_envelope, retrieve_for_chat
    from api.chat_trust import (
        CHAT_TOOLS,
        MAX_TOOL_ROUNDS,
        MenuPathHoldbackFilter,
        NumericHoldbackFilter,
        apply_release,
        chat_system_prompt,
        execute_chat_tool,
        mask_all_numbers,
        prompt_provenance,
        summarize_verification,
        tool_result_envelope,
        verify_menu_paths,
        verify_numbers,
    )

    started = time.monotonic()
    deltas = 0
    candidate_cfgs: List[ProviderConfig] = [cfg]
    if fallback_configs:
        for alt in fallback_configs:
            if alt.id != cfg.id:
                candidate_cfgs.append(alt)
    all_secrets = [c.api_key for c in candidate_cfgs if c.api_key]
    active_cfg = cfg
    usage_stats: Dict[str, int] = {}
    final_info: Dict[str, Any] = {}
    filters: List[NumericHoldbackFilter] = []
    # menu paths are held after the numeric filter, with their own marker indices (1_000_000+)
    path_filters: List[MenuPathHoldbackFilter] = []
    # the filters of the round being streamed; their carry is delivered if that round fails
    round_filter: Optional[NumericHoldbackFilter] = None
    path_filter: Optional[MenuPathHoldbackFilter] = None

    def _flush_held_text() -> str:
        """When the provider fails in the middle of an answer, the prose held back only
        because it might still grow into a menu path or a number is delivered to the reader.
        A value that was held has no verdict at that point and is masked, never shown."""
        nonlocal round_filter, path_filter
        if round_filter is None or path_filter is None:
            return ""
        tail = path_filter.feed(round_filter.flush()) + path_filter.flush()
        round_filter = path_filter = None
        released, _masked = apply_release(tail, {})
        return released

    tool_log: List[Dict[str, Any]] = []
    emitted_parts: List[str] = []   # as streamed (hold-back markers in place)
    raw_parts: List[str] = []       # verbatim model text (for schema validation)
    # Traceability sources for the numeric verifier (review item 1): tool results (computed values)
    # and the user's own messages (restated inputs). Retrieved documents are NEVER a source.
    tool_results: List[Dict[str, Any]] = []
    # Messages arrive as ChatMessageIn objects (fresh request) or as plain dicts (pruned
    # history, H4): normalize once so every consumer below uses mapping access.
    messages = [
        {"role": m.get("role"), "content": m.get("content")} if isinstance(m, dict) else {"role": m.role, "content": m.content}
        for m in messages
    ]
    user_texts: List[str] = [str(m["content"]) for m in messages if m["role"] == "user"]
    verifier_error = False

    try:
        from agents.prompt_loader import get_system_prompt
        from api.feature_flags import is_strict_feature_enabled

        # C1/C2: the server system prompt is the ONLY system message ever sent upstream.
        sys_prompt = chat_system_prompt(get_system_prompt("etap_engineer_agent"))
        body: List[dict] = [{"role": "system", "content": sys_prompt}]
        body.extend({"role": m["role"], "content": m["content"]} for m in messages)

        # H6: retrieval-grounded context — supplied as DATA (never instructions),
        # with real citations; also a traceability source for the numeric verifier.
        last_question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        retrieval = retrieve_for_chat(last_question)
        envelope = data_envelope(retrieval)
        if envelope:
            body.insert(1, {"role": "user", "content": envelope})

        async with _build_http_client() as client:
            last_exc: Optional[Exception] = None
            stream_completed = False
            switch_reason = ""
            prev_provider_id = cfg.id

            usage_total: Dict[str, int] = {}  # every model round counts toward usage and spend

            for _round in range(MAX_TOOL_ROUNDS):
                # Each round starts with a clean slate: a stale "completed" flag from the
                # previous round must never mask a failed follow-up (and replay its tools).
                stream_completed = False
                last_exc = None
                final_info: Dict[str, Any] = {}
                for cfg_idx, candidate in enumerate(candidate_cfgs):
                    adapter = _UPSTREAM_ADAPTERS.get(candidate.api_type)
                    if adapter is None:
                        last_exc = UpstreamProviderError(
                            400,
                            f"the chat stream cannot drive the '{candidate.api_type}' wire type",
                        )
                        if cfg_idx == 0 and len(candidate_cfgs) == 1:
                            raise last_exc
                        prev_provider_id = candidate.id
                        switch_reason = "unsupported_wire_type"
                        continue

                    if cfg_idx > 0:
                        yield _sse(
                            "provider_switched",
                            {
                                "from": prev_provider_id,
                                "to": candidate.id,
                                "reason": switch_reason or "upstream_unavailable",
                                "session_id": session_id,
                            },
                        )

                    active_cfg = candidate
                    for attempt in range(MAX_STREAM_RETRIES + 1):
                        provider_deltas = 0
                        collected_tokens: List[str] = []
                        from integrations.langfuse_integration import langfuse_tracker

                        obs_cm = langfuse_tracker.get_context_manager(
                            name=f"chat_stream.{candidate.id}",
                            metadata={
                                "provider": candidate.id,
                                "model": candidate.model,
                                "agent": "etap_engineer_agent",
                                "attempt": attempt + 1,
                            },
                            session_id=session_id,
                        )
                        round_filter = NumericHoldbackFilter(
                            start_index=sum(len(f.segments) for f in filters)
                        )
                        path_filter = MenuPathHoldbackFilter(
                            start_index=1_000_000 + sum(len(f.segments) for f in path_filters)
                        )
                        raw_round: List[str] = []
                        stream_info: Dict[str, Any] = {}
                        try:
                            usage_stats = {}
                            usage_ctx_token = _STREAM_USAGE_CTX.set(usage_stats)
                            info_ctx_token = _STREAM_INFO_CTX.set(stream_info)
                            try:
                                with obs_cm as obs:
                                    try:
                                        async for delta in _drive_adapter(adapter, client, candidate, body, CHAT_TOOLS):
                                            provider_deltas += 1
                                            deltas += 1
                                            raw_round.append(delta)
                                            raw_parts.append(delta)
                                            piece = path_filter.feed(round_filter.feed(delta))
                                            if piece:
                                                collected_tokens.append(piece)
                                                yield _sse("token", {"delta": piece})
                                        numeric_tail = round_filter.flush()
                                        tail = path_filter.feed(numeric_tail) + path_filter.flush()
                                        if tail:
                                            collected_tokens.append(tail)
                                            yield _sse("token", {"delta": tail})
                                        if hasattr(obs, "update"):
                                            full_output_text = "".join(collected_tokens)
                                            obs_kwargs: dict[str, Any] = {}
                                            if usage_stats:
                                                obs_kwargs["usage"] = {
                                                    "input": usage_stats.get("prompt_tokens", 0),
                                                    "output": usage_stats.get("completion_tokens", 0),
                                                    "total": usage_stats.get(
                                                        "total_tokens",
                                                        usage_stats.get("prompt_tokens", 0)
                                                        + usage_stats.get("completion_tokens", 0),
                                                    ),
                                                }
                                            if is_strict_feature_enabled("langfuse_output_capture"):
                                                obs.update(
                                                    output=full_output_text[
                                                        : langfuse_tracker.max_capture_chars
                                                    ],
                                                    **obs_kwargs,
                                                )
                                            else:
                                                # P-B5: Obfuscated summary — zero response content logged to tracker
                                                obs.update(
                                                    output=f"[REDACTED: langfuse_output_capture=disabled, chars={len(full_output_text)}, deltas={deltas}, provider={candidate.id}]",
                                                    **obs_kwargs,
                                                )
                                    except Exception as exc:
                                        if hasattr(obs, "record_exception"):
                                            with contextlib.suppress(Exception):
                                                obs.record_exception(exc)
                                        raise
                            finally:
                                # every attempt that consumed tokens counts — earlier rounds too
                                for key, val in (usage_stats or {}).items():
                                    usage_total[key] = usage_total.get(key, 0) + int(val or 0)
                                _STREAM_INFO_CTX.reset(info_ctx_token)
                                _STREAM_USAGE_CTX.reset(usage_ctx_token)
                            final_info = stream_info
                            round_raw_text = "".join(raw_round)
                            filters.append(round_filter)
                            path_filters.append(path_filter)
                            emitted_parts.extend(collected_tokens)
                            stream_completed = True
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            last_exc = exc
                            # Fail fast on non-retryable 4xx (400/401/403/404/422) or if partial tokens were already emitted
                            if provider_deltas > 0 or not _is_retryable_stream_error(exc):
                                raise
                            if attempt < MAX_STREAM_RETRIES:
                                delay = get_retry_backoff_delay(attempt, _RETRY_BACKOFF_SECONDS)
                                logger.warning(
                                    "chat stream transient failure provider=%s attempt=%d/%d retrying_in=%.2fs (%s)",
                                    candidate.id,
                                    attempt + 1,
                                    MAX_STREAM_RETRIES + 1,
                                    delay,
                                    exc.__class__.__name__,
                                )
                                await asyncio.sleep(delay)
                                continue
                            prev_provider_id = candidate.id
                            if isinstance(exc, UpstreamProviderError):
                                switch_reason = f"http_{exc.upstream_status}"
                            elif isinstance(exc, httpx.TimeoutException):
                                switch_reason = "timeout"
                            else:
                                switch_reason = "connectivity_error"
                            break

                    if stream_completed:
                        break

                if not stream_completed and last_exc is not None:
                    raise last_exc

                # ── Tool round (C5/H2): execute through the deterministic machinery ──
                calls = _tool_calls_normalized(final_info)
                if not calls:
                    break
                body.append({"role": "assistant", "content": round_raw_text, "tool_calls": calls})
                for call in calls:
                    result = await execute_chat_tool(
                        call["name"], call.get("arguments") or {}, context=context, system_data=system_data
                    )
                    tool_log.append({"name": call["name"], "status": result.get("status")})
                    if result.get("status") == "PENDING_APPROVAL":
                        yield _sse(
                            "workflow_step",
                            {
                                "type": "workflow_step",
                                "run_id": session_id,
                                "step_id": "s1",
                                "action": str(result.get("study_type") or ""),
                                "status": "PENDING_APPROVAL",
                                "requires_approval": True,
                                "pending_action_id": result.get("pending_action_id"),
                            },
                        )
                    tool_results.append({"name": call["name"], "result": result})
                    body.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "name": call["name"],
                            "content": tool_result_envelope(result),
                        }
                    )
            else:
                logger.info("chat stream reached the tool-round limit (%d)", MAX_TOOL_ROUNDS)

        done_payload: dict[str, Any] = {
            "session_id": session_id,
            "provider": active_cfg.id,
            "model": active_cfg.model,
            "deltas": deltas,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        # H5: truncation / refusal / incomplete stream
        done_payload.update(classify_finish_reason(final_info.get("finish_reason")))
        if done_payload["truncated"]:
            done_payload["notice"] = "The reply was cut short by the model's output limit."
        elif done_payload["refused"]:
            done_payload["notice"] = "The model provider declined to complete this reply."
        elif done_payload["finish_reason"] == "incomplete":
            done_payload["notice"] = "The model stream ended before completion."
        # M2: prompt + policy provenance
        try:
            from integrations.provider_policy import get_provider_policy

            policy_version = get_provider_policy().get("version")
        except Exception:  # noqa: BLE001 — provenance must never break the stream
            policy_version = None
        done_payload.update(prompt_provenance(sys_prompt, _get_prompts_manifest_version(), policy_version))
        if tool_log:
            done_payload["tool_calls"] = tool_log
        # H6: honest retrieval provenance + citations the client can display
        done_payload["retrieval"] = retrieval.provenance
        if retrieval.citations:
            done_payload["citations"] = retrieval.citations

        if usage_total:
            p_tok = int(usage_total.get("prompt_tokens", 0))
            c_tok = int(usage_total.get("completion_tokens", 0))
            t_tok = int(usage_total.get("total_tokens", p_tok + c_tok))
            done_payload["usage"] = {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": t_tok,
            }
            try:
                from api.token_budget import budget_manager

                budget_manager.record_usage(
                    session_id=session_id,
                    agent_handle="etap_engineer_agent",
                    input_tokens=p_tok,
                    output_tokens=c_tok,
                )
            except Exception as budget_exc:
                logger.debug("budget_manager.record_usage skipped in chat stream: %s", budget_exc)
            # P1-K: record actual usage against the tenant's daily LLM spend counter.
            try:
                record_llm_spend(tenant_id, t_tok)
            except Exception as spend_exc:
                logger.debug("record_llm_spend skipped in chat stream: %s", spend_exc)

        # ── C5: verify every held number BEFORE it is shown ─────────────────────
        all_segments = [seg for f in filters for seg in f.segments]
        verdicts: Dict[str, Dict[str, Any]] = {}
        try:
            verdicts = verify_numbers(all_segments, tool_results=tool_results, user_texts=user_texts)
        except Exception as exc:  # noqa: BLE001 — the verifier failing means BLOCK, never pass
            verifier_error = True
            logger.warning("chat numeric verifier failed (%s) — all held values stay masked", exc.__class__.__name__)
            verdicts = {
                str(seg.index): {"text": mask_all_numbers(seg.text), "masked": True, "unverified": ["verifier_error"]}
                for seg in all_segments
            }
        # menu paths: released only when a retrieved guide passage contains them (owner round 4)
        path_segments = [seg for f in path_filters for seg in f.segments]
        path_verdicts = verify_menu_paths(path_segments, retrieved_texts=retrieval.source_texts)
        verdicts.update(path_verdicts)
        verification = summarize_verification(verdicts, verifier_error=verifier_error)
        withheld_paths = sum(1 for v in path_verdicts.values() if v.get("masked"))
        done_payload["verification"] = verification
        done_payload["numeric_release"] = verdicts
        if verifier_error:
            done_payload["answer_unvalidated"] = True
            done_payload["unvalidated_reason"] = "numeric verifier failed — held values withheld (fail-closed)"
        elif verification["masked"]:
            done_payload["answer_unvalidated"] = True
            done_payload["unvalidated_reason"] = (
                f"{verification['masked']} numeric value(s) had no traceable source and were withheld"
                if withheld_paths == 0
                else (
                    f"{verification['masked'] - withheld_paths} numeric value(s) and {withheld_paths} menu path(s) "
                    "had no traceable source and were withheld"
                )
            )

        # P-B4: Backend validation against EngineerAnswer when chat_structured is enabled
        if is_strict_feature_enabled("chat_structured"):
            from api.answer_schema import EngineerAnswer

            # Schema validation runs on the VERBATIM model text (the streamed copy
            # carries hold-back markers in place of numbers).
            full_text = "".join(raw_parts).strip()
            try:
                ans_obj = EngineerAnswer.model_validate_json(full_text)
                done_payload["structured"] = True

                # V-04 (ADR-0003) + P1-F: deterministic assertion layer in STRICT mode.
                # FAIL-CLOSED (C5): a verifier exception marks the answer UNVALIDATED —
                # it is never silently passed through.
                try:
                    from copilot.ai.engineering_assertions import validate_fallback_output

                    st = getattr(ans_obj, "study_type", None) or "load_flow"
                    p_data = getattr(ans_obj, "parameters", {}) or {}
                    if isinstance(p_data, dict) and p_data:
                        is_safe, summary = validate_fallback_output(str(st), p_data, strict_mode=True)
                        done_payload["assertion_passed"] = is_safe
                        done_payload["assertion_summary"] = summary
                        if not is_safe and summary.get("has_critical_failures"):
                            done_payload["answer_unvalidated"] = True
                            done_payload["unvalidated_reason"] = (
                                "critical engineering assertion failures — answer marked unvalidated"
                            )
                            done_payload["parameters_stripped"] = True
                    else:
                        done_payload["assertion_passed"] = False
                        done_payload["answer_unvalidated"] = True
                        done_payload["unvalidated_reason"] = (
                            "no checkable engineering parameters in structured answer"
                        )
                        done_payload["assertion_summary"] = {
                            "total_checks": 0,
                            "passed": 0,
                            "failed": 0,
                            "has_critical_failures": False,
                            "note": "empty parameters — nothing to validate; answer marked unvalidated",
                        }
                except Exception as val_exc:
                    logger.warning("chat structured assertion layer failed: %s", val_exc.__class__.__name__)
                    done_payload["assertion_passed"] = False
                    done_payload["answer_unvalidated"] = True
                    done_payload["unvalidated_reason"] = "engineering assertion layer failed (fail-closed)"
            except Exception as schema_err:
                try:
                    from core.metrics import record_validation_failure

                    record_validation_failure("chat_structured_schema")
                except Exception:
                    pass
                done_payload["structured"] = False
                done_payload["structured_errors"] = [
                    f"{err.get('loc')}: {err.get('msg')}"
                    for err in getattr(schema_err, "errors", lambda: [])()
                ] if hasattr(schema_err, "errors") else ["JSON validation failed"]

        yield _sse("done", done_payload)
    except UpstreamProviderError as exc:
        held_tail = _flush_held_text()
        if held_tail:
            yield _sse("token", {"delta": held_tail})
        sanitized = sanitize_error_text(exc.body_text, extra_secrets=all_secrets)
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        safe_detail = re.sub(r"[\r\n]", " ", str(sanitized or ""))[:128]
        logger.warning(
            "chat stream upstream error session=%s provider=%s status=%s detail=%s",
            safe_sid,
            active_cfg.id,
            exc.upstream_status,
            safe_detail,
        )
        yield _sse(
            "error",
            {
                "code": "UPSTREAM_ERROR",
                "message": f"LLM provider returned an error (HTTP {exc.upstream_status}).",
                "detail": sanitized,
                "session_id": session_id,
            },
        )
    except httpx.TimeoutException:
        held_tail = _flush_held_text()
        if held_tail:
            yield _sse("token", {"delta": held_tail})
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        logger.warning("chat stream timeout session=%s provider=%s", safe_sid, active_cfg.id)
        yield _sse(
            "error",
            {
                "code": "UPSTREAM_TIMEOUT",
                "message": "LLM provider timed out. Please retry.",
                "session_id": session_id,
            },
        )
    except httpx.HTTPError as exc:
        held_tail = _flush_held_text()
        if held_tail:
            yield _sse("token", {"delta": held_tail})
        # Connectivity/DNS/TLS issues: generic message outward, detail sanitized.
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        sanitized_conn = sanitize_error_text(str(exc), extra_secrets=all_secrets)
        logger.warning(
            "chat stream connectivity error session=%s provider=%s: %s",
            safe_sid,
            active_cfg.id,
            exc.__class__.__name__,
        )
        yield _sse(
            "error",
            {
                "code": "CONNECTIVITY_ERROR",
                "message": "Could not reach the LLM provider.",
                "detail": sanitized_conn,
                "session_id": session_id,
            },
        )
    except asyncio.CancelledError:
        raise  # client disconnected — propagate quietly, no error frame needed
    except Exception as exc:  # noqa: BLE001 — final belt-and-braces guard
        held_tail = _flush_held_text()
        if held_tail:
            yield _sse("token", {"delta": held_tail})
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        logger.exception(
            "chat stream unexpected failure session=%s provider=%s: %s",
            safe_sid,
            active_cfg.id,
            exc.__class__.__name__,
        )
        yield _sse(
            "error",
            {
                "code": "INTERNAL_ERROR",
                "message": "Unexpected server error while streaming the reply.",
                "session_id": session_id,
            },
        )


async def _with_sse_heartbeat(
    gen: AsyncIterator[str],
    interval_seconds: Optional[float] = None,
) -> AsyncIterator[str]:
    """Wrap an SSE async generator and emit `: ping\\n\\n` comments during upstream idle pauses.

    Runs the inner generator inside a single persistent pump task backed by a
    bounded ``asyncio.Queue(maxsize=1)`` so that:
    1. Every yield/resume executes in the exact same ``contextvars.Context``
       (preserving ``_STREAM_USAGE_CTX`` and observability spans across yields).
    2. Heartbeat timeouts never cancel the underlying upstream stream.
    Setting ``SSE_HEARTBEAT_SECONDS=0`` (or ``interval_seconds <= 0``) disables heartbeats.
    """
    interval = _get_sse_heartbeat_seconds() if interval_seconds is None else float(interval_seconds)
    if interval <= 0:
        try:
            async for chunk in gen:
                yield chunk
        finally:
            if hasattr(gen, "aclose"):
                with contextlib.suppress(BaseException):
                    await gen.aclose()
        return

    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=1)

    async def _pump() -> None:
        try:
            async for chunk in gen:
                await queue.put(("item", chunk))
            await queue.put(("done", None))
        except Exception as exc:
            await queue.put(("exc", exc))
        finally:
            if hasattr(gen, "aclose"):
                with contextlib.suppress(BaseException):
                    await gen.aclose()

    pump_task = asyncio.create_task(_pump())
    pending_get: Optional[asyncio.Task[tuple[str, Any]]] = asyncio.create_task(queue.get())
    try:
        while pending_get is not None:
            done, _ = await asyncio.wait({pending_get}, timeout=interval)
            if not done:
                yield ": ping\n\n"
                continue
            kind, payload = pending_get.result()
            pending_get = None
            if kind == "done":
                break
            if kind == "exc":
                raise payload
            yield payload
            pending_get = asyncio.create_task(queue.get())
    finally:
        if pending_get is not None and not pending_get.done():
            pending_get.cancel()
            with contextlib.suppress(BaseException):
                await pending_get
        if not pump_task.done():
            pump_task.cancel()
        with contextlib.suppress(BaseException):
            await pump_task


async def _resolve_project_system_data(
    project_id: Optional[str],
    tenant_id: Optional[str],
    prompt: str = "",
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Fetch persisted Project.system_config for tenant-scoped zero-guessing lookup."""
    from engine.unified_chat_core import extract_project_id_from_prompt

    resolved_pid = project_id or extract_project_id_from_prompt(prompt)
    if not resolved_pid:
        return None, None
    try:
        from sqlalchemy import select

        from api.database import async_session
        from api.projects import Project

        async with async_session() as db:
            stmt = select(Project).where(
                (Project.id == resolved_pid) | (Project.name == resolved_pid)
            )
            if tenant_id:
                stmt = stmt.where((Project.tenant_id == tenant_id) | (Project.tenant_id.is_(None)))
            proj = (await db.execute(stmt)).scalar_one_or_none()
            if proj is not None and isinstance(proj.system_config, dict):
                return proj.id, proj.system_config
    except Exception as exc:
        logger.debug("Project system_config lookup skipped: %s", exc)
    return resolved_pid, None


async def _persist_chat_study_for_project(context: Any, user: Any, study_type: str, result_payload: Any) -> None:
    """Owner item 7 (2027-01-02): a study completed from the chat on a project is a project study.

    It is persisted the way the studies API persists one, so the project's report and exports
    include it (before: they answered NO_STUDY_RESULTS for a study run only from the chat).
    Persistence is additive — a failure never breaks the answer that reaches the user.
    """
    if not getattr(context, "project_id", None):
        return
    try:
        from api.services.study_result_persistence import persist_canonical_study_result

        await persist_canonical_study_result(
            tenant_id=context.tenant_id,
            project_id=context.project_id,
            created_by=context.user_id or None,
            study_type=str(study_type),
            parameters=None,
            data=result_payload.get("data") if isinstance(result_payload, dict) else {},
            success=True,
            status_label="completed",
            provider="unified_chat_core",
            trace_id=context.session_id,
            user=user,
        )
    except Exception as exc:  # noqa: BLE001 — persistence is additive; the answer still reaches the user
        logger.warning("chat study not persisted for the project: %s", exc.__class__.__name__)


async def _study_intent_event_stream(
    *,
    prompt: str,
    context: Any,
    study_type: str,
    requires_approval: bool,
    system_data: Optional[dict[str, Any]],
    user: Any = None,
) -> AsyncIterator[str]:
    """Active Gate N3 SSE stream: disambiguation (Format B) or DAG orchestrator dispatch."""
    import uuid as _uuid

    from engine.unified_chat_core import (
        AgentRunStore,
        CompositeWorkflowDAG,
        DAGStep,
        dispatch_chat_to_orchestrator,
        next_revision_label,
        validate_study_inputs_zero_guessing,
    )

    disamb = validate_study_inputs_zero_guessing(study_type, system_data, prompt=prompt)
    if disamb is not None:
        yield _sse(
            "disambiguation",
            {
                "type": "disambiguation",
                "format": disamb.format,
                "status": disamb.status,
                "study_type": disamb.study_type,
                "missing_fields": disamb.missing_fields,
                "questions": disamb.questions,
                "message": disamb.message,
                "session_id": context.session_id,
                "project_id": context.project_id,
            },
        )
        yield _sse("token", {"delta": disamb.message})
        yield _sse(
            "done",
            {
                "session_id": context.session_id,
                "provider": "unified_chat_core",
                "disambiguation": True,
                "active_revision": context.active_revision,
            },
        )
        return

    steps: list[DAGStep] = []
    if study_type == "zenon_etap_draw":
        steps.append(
            DAGStep(
                step_id="s1",
                action="zenon_import",
                depends_on=[],
                requires_approval=False,
                parameters={"project_id": context.project_id},
            )
        )
        steps.append(
            DAGStep(
                step_id="s2",
                action="etap_draw",
                depends_on=["s1"],
                requires_approval=True,
                parameters={"project_id": context.project_id},
            )
        )
    elif requires_approval:
        steps.append(
            DAGStep(
                step_id="s1",
                action="load_flow",
                depends_on=[],
                requires_approval=False,
                parameters={"system_data_keys": sorted((system_data or {}).keys())},
            )
        )
        steps.append(
            DAGStep(
                step_id="s2",
                action=study_type,
                depends_on=["s1"],
                requires_approval=True,
                parameters={"project_id": context.project_id},
            )
        )
    else:
        steps.append(
            DAGStep(
                step_id="s1",
                action=study_type,
                depends_on=[],
                requires_approval=False,
                parameters={"project_id": context.project_id},
            )
        )

    dag = CompositeWorkflowDAG(steps)
    plan = dag.prepare_execution_plan(approved_steps=set())
    run_id = str(_uuid.uuid4())
    store = AgentRunStore()
    step_map = {s.step_id: s for s in steps}

    for entry in plan:
        if entry["status"] == "PENDING_APPROVAL":
            pending_id = await store.create_pending_approval_for_step(
                context=context,
                step=step_map[entry["step_id"]],
            )
            entry["pending_action_id"] = pending_id
        yield _sse("workflow_step", {"type": "workflow_step", "run_id": run_id, **entry})

    run_status = "PENDING_APPROVAL" if any(p["status"] == "PENDING_APPROVAL" for p in plan) else "READY"
    await store.save_run(run_id=run_id, context=context, steps=plan, status=run_status)

    summary_parts: list[str] = []
    cache_ttl = _get_study_cache_ttl_seconds()
    any_cache_hit = False
    last_cache_key: Optional[str] = None
    last_savings_ms = 0
    for entry in plan:
        if entry["status"] == "READY":
            dispatch_res: Optional[dict[str, Any]] = None
            cache_eligible = (
                cache_ttl > 0
                and not requires_approval
                and len(plan) == 1
                and bool(system_data)
            )
            cache = None
            cache_params: Optional[dict[str, Any]] = None
            engine_ver = ""
            expected_cache_key: Optional[str] = None

            if cache_eligible:
                try:
                    from api.semantic_cache_redis import get_distributed_semantic_cache

                    cache = get_distributed_semantic_cache()
                    engine_ver = _get_engine_version()
                    cache_params = {
                        "prompts_version": _get_prompts_manifest_version(),
                        "scope": "study_intent_chat",
                    }
                    expected_cache_key = cache._make_cache_key(
                        system_data,
                        cache_params,
                        entry["action"],
                        tenant_id=context.tenant_id,
                        provider="unified_chat_core",
                        capability_id=entry["action"],
                        engine_version=engine_ver,
                    )
                    cached = await cache.lookup(
                        system_data,
                        cache_params,
                        entry["action"],
                        tenant_id=context.tenant_id,
                        provider="unified_chat_core",
                        capability_id=entry["action"],
                        engine_version=engine_ver,
                    )
                    if (
                        cached is not None
                        and cached.cache_key == expected_cache_key
                        and math.isclose(float(cached.similarity), 1.0, rel_tol=1e-9, abs_tol=1e-9)
                        and (time.time() - cached.cached_at) <= cache_ttl
                        and isinstance(cached.result, dict)
                    ):
                        cached_payload = cached.result
                        entry["status"] = "COMPLETED"
                        entry["cached"] = True
                        new_rev = next_revision_label(context.active_revision)
                        context.active_revision = new_rev
                        any_cache_hit = True
                        last_cache_key = expected_cache_key
                        last_savings_ms = int(cached_payload.get("elapsed_ms") or 0)
                        with contextlib.suppress(Exception):
                            from core.metrics import CACHE_HITS_TOTAL

                            CACHE_HITS_TOTAL.inc()
                        yield _sse(
                            "cache_hit",
                            {
                                "type": "cache_hit",
                                "cache_key": expected_cache_key,
                                "study_type": entry["action"],
                                "cached_at": cached.cached_at,
                                "elapsed_savings_ms": last_savings_ms,
                                "session_id": context.session_id,
                            },
                        )
                        yield _sse(
                            "workflow_step",
                            {
                                "type": "workflow_step",
                                "run_id": run_id,
                                **entry,
                                "result": cached_payload.get("result"),
                            },
                        )
                        yield _sse(
                            "revision_update",
                            {
                                "type": "revision_update",
                                "active_revision": new_rev,
                                "project_id": context.project_id,
                                "session_id": context.session_id,
                                "status": "completed",
                            },
                        )
                        if cached_payload.get("formatted_response"):
                            summary_parts.append(str(cached_payload["formatted_response"]))
                        else:
                            summary_parts.append(
                                f"Completed {entry['action']} (cached, active revision: {new_rev})."
                            )
                        await _persist_chat_study_for_project(context, user, entry["action"], cached_payload.get("result"))
                        continue
                except Exception as cache_exc:
                    logger.debug("chat study cache lookup skipped: %s", cache_exc)

            t_study_start = time.monotonic()
            try:
                dispatch_res = await dispatch_chat_to_orchestrator(
                    prompt=prompt,
                    context=context,
                    study_type=entry["action"],
                    system_data=system_data,
                )
            except Exception as exc:  # noqa: BLE001 — a failing study is reported, the stream is never cut
                logger.exception("chat workflow step %s (%s) failed to dispatch", entry.get("step_id"), entry.get("action"))
                dispatch_res = {
                    "orchestrated": False,
                    "reason": f"INTERNAL_ERROR: the study could not be dispatched ({exc.__class__.__name__}).",
                }
            study_elapsed_ms = int((time.monotonic() - t_study_start) * 1000)
            if dispatch_res.get("orchestrated"):
                entry["status"] = "COMPLETED"
                new_rev = next_revision_label(context.active_revision)
                context.active_revision = new_rev
                if cache_eligible and cache is not None and cache_params is not None:
                    with contextlib.suppress(Exception):
                        from core.metrics import CACHE_MISSES_TOTAL

                        CACHE_MISSES_TOTAL.inc()
                        await cache.store(
                            system_data,
                            cache_params,
                            entry["action"],
                            {
                                "result": dispatch_res.get("result"),
                                "formatted_response": dispatch_res.get("formatted_response"),
                                "elapsed_ms": study_elapsed_ms,
                            },
                            metadata={
                                "study_type": entry["action"],
                                "engine_version": engine_ver,
                                "prompts_version": cache_params["prompts_version"],
                            },
                            custom_ttl=cache_ttl,
                            tenant_id=context.tenant_id,
                            provider="unified_chat_core",
                            capability_id=entry["action"],
                            engine_version=engine_ver,
                        )
                yield _sse(
                    "workflow_step",
                    {"type": "workflow_step", "run_id": run_id, **entry, "result": dispatch_res.get("result")},
                )
                await _persist_chat_study_for_project(context, user, entry["action"], dispatch_res.get("result"))
                yield _sse(
                    "revision_update",
                    {
                        "type": "revision_update",
                        "active_revision": new_rev,
                        "project_id": context.project_id,
                        "session_id": context.session_id,
                        "status": "completed",
                    },
                )
                if dispatch_res.get("formatted_response"):
                    summary_parts.append(str(dispatch_res["formatted_response"]))
                else:
                    summary_parts.append(
                        f"Completed {entry['action']} (active revision: {new_rev})."
                    )
            else:
                entry["status"] = "BLOCKED"
                yield _sse("workflow_step", {"type": "workflow_step", "run_id": run_id, **entry})
                summary_parts.append(str(dispatch_res.get("reason") or "Study blocked."))
        elif entry["status"] == "PENDING_APPROVAL":
            summary_parts.append(
                f"Step '{entry['action']}' halted at Dual-Control Gate (PENDING_APPROVAL, action_id={entry.get('pending_action_id')})."
            )

    final_status = (
        "PENDING_APPROVAL"
        if any(p["status"] == "PENDING_APPROVAL" for p in plan)
        else ("BLOCKED" if any(p["status"] == "BLOCKED" for p in plan) else "COMPLETED")
    )
    await store.save_run(run_id=run_id, context=context, steps=plan, status=final_status)

    done_event_data: dict[str, Any] = {
        "session_id": context.session_id,
        "provider": "unified_chat_core",
        "run_id": run_id,
        "active_revision": context.active_revision,
        "status": final_status,
    }
    if any_cache_hit and last_cache_key:
        done_event_data["cache_hit"] = True
        done_event_data["cache_key"] = last_cache_key
        done_event_data["elapsed_savings_ms"] = last_savings_ms

    yield _sse("token", {"delta": " ".join(summary_parts)})
    yield _sse("done", done_event_data)


# ─── Endpoint ──────────────────────────────────────────────────────────────
@router.get(
    "/runs/current",
    summary="Restore latest CompositeWorkflowDAG run for session/project (Gate N3)",
)
async def get_current_workflow_run(
    user: Annotated[CurrentUser, Depends(get_current_user_from_header)],
    session_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    """Return the latest persisted AgentRunRecord for UI refresh & approval recovery.

    SECURITY (audit 2026-12 HIGH): the run is user-scoped within the tenant —
    an engineer cannot read another user's run (and thereby discover their
    session_id to flip session auto-approval). Admins see the latest run of
    their tenant.
    """
    from engine.unified_chat_core import AgentRunStore

    store = AgentRunStore()
    run = await store.get_latest_run(
        session_id=session_id,
        project_id=project_id,
        tenant_id=user.tenant_id or "default_tenant",
        user_id=user.user_id,
        is_admin=getattr(user, "role", "") == "admin",
    )
    return {"success": True, "data": run}


@router.post(
    "/stream",
    summary="Server-side LLM chat stream (SSE) — P4b",
    description=(
        "Accepts {session_id, messages, provider?, model?} with NO API keys. "
        "Keys are read from the server environment or the encrypted BYOK key "
        "store. Responds with a text/event-stream emitting token/done/error events."
    ),
)
async def chat_stream_endpoint(
    request: Request,
    payload: ChatStreamRequest,
    user: Annotated[CurrentUser, Depends(get_current_user_from_header)],
) -> StreamingResponse:
    """Stream a chat completion through a server-configured LLM provider.

    Provider resolution happens BEFORE the stream starts so misconfiguration
    surfaces as a normal HTTP error (503) rather than a mid-stream event.
    """
    enforce_chat_rate_limit(user.user_id)
    # P1-K: per-tenant LLM spend gate — checked BEFORE the LLM call streams.
    check_llm_spend_allowance(getattr(user, "tenant_id", "") or "")
    # Gate N3: bind live UniversalSessionContext for ChiefEngineeringOrchestrator routing
    from engine.unified_chat_core import (
        UniversalSessionContext,
        parse_chat_study_intent,
    )

    n3_ctx = UniversalSessionContext(
        session_id=payload.session_id,
        tenant_id=user.tenant_id or "default_tenant",
        user_id=user.user_id,
        user_role=str(getattr(user, "role", "") or "") or None,
        project_id=payload.project_id,
        active_revision=payload.active_revision or "Rev-0",
    )

    # Gate N1.2: sanitize user prompt messages at chat stream intake
    from security.prompt_shield import sanitize_prompt_input

    sanitized_messages = []
    client_system_dropped = 0
    for msg in payload.messages:
        if msg.role == "system":
            # C2: a client-supplied system message can never reach the model. The
            # server-owned safety prompt (api.chat_trust.chat_system_prompt) is the
            # ONLY system message; attempts to replace it are dropped and counted.
            client_system_dropped += 1
            continue
        clean_text, _was_sanitized, _patterns = sanitize_prompt_input(
            msg.content, source="api.chat_stream"
        )
        sanitized_messages.append(msg.model_copy(update={"content": clean_text}))
    if client_system_dropped:
        logger.info("chat stream dropped %d client system message(s)", client_system_dropped)
    if not any(m.role == "user" for m in sanitized_messages):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "NO_USER_MESSAGE", "message": "At least one user message is required."},
        )
    payload = payload.model_copy(update={"messages": sanitized_messages})

    # T-20.1: Active Intent Interceptor -> Zero-Guessing Disambiguation or Orchestrator Dispatch
    last_user_msg = next(
        (m.content for m in reversed(payload.messages) if m.role == "user"),
        "",
    )
    intent = parse_chat_study_intent(last_user_msg)
    if intent is not None:
        if payload.system_data is not None:
            resolved_system_data = payload.system_data
        else:
            resolved_pid, resolved_system_data = await _resolve_project_system_data(
                payload.project_id, n3_ctx.tenant_id, prompt=last_user_msg
            )
            if resolved_pid and not n3_ctx.project_id:
                n3_ctx.project_id = resolved_pid
        return StreamingResponse(
            _with_sse_heartbeat(
                _study_intent_event_stream(
                    prompt=last_user_msg,
                    context=n3_ctx,
                    study_type=intent.study_type,
                    requires_approval=intent.requires_approval,
                    system_data=resolved_system_data,
                    user=user,
                )
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    user_api_key = request.headers.get("x-user-llm-key", "").strip() or None
    user_provider = request.headers.get("x-user-llm-provider", "").strip().lower() or None

    # Provider resolution FIRST: the provider decides which model is valid
    # (env key, stored BYOK model, policy default). The policy cascade is only
    # applied afterwards, and only when the resolved provider actually serves
    # the cascaded model — a cascade model must never leak into a custom
    # endpoint or a provider-specific model list.
    cfg = resolve_provider_config(
        payload.provider,
        payload.model,
        user_api_key=user_api_key,
        user_provider=user_provider,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
    )
    if payload.max_tokens is not None or payload.stop is not None:
        cfg = cfg.model_copy(
            update={"max_tokens": payload.max_tokens, "stop": payload.stop},
        )

    # C7: a retired model id is refused before any upstream call (422).
    try:
        from integrations.provider_policy import ProviderPolicyError, assert_model_not_retired

        assert_model_not_retired(cfg.model)
    except ProviderPolicyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "MODEL_RETIRED", "message": sanitize_error_text(str(exc))},
        ) from exc

    # C6: safety-critical questions always use the strongest model the resolved
    # provider actually serves (Arabic + English), regardless of prompt length.
    if not payload.model and payload.messages:
        try:
            from integrations.model_router import select_model_for_provider
            from integrations.provider_policy import provider_models

            prompt_content = " ".join(m.content for m in payload.messages if getattr(m, "content", None))
            selection = select_model_for_provider(prompt_content, provider_models(cfg.id))
            if selection is not None:
                cfg = cfg.model_copy(update={"model": selection.model})
                logger.info(
                    "chat stream resolved model via policy cascade: %s (tier: %s, reason: %s)",
                    selection.model,
                    selection.tier,
                    selection.reason,
                )
        except Exception as exc:
            logger.debug("select_model_for_provider skipped in chat stream: %s", exc)

    # H4: prune BEFORE the stream starts so an oversized last message is a clear
    # 422 instead of a silently dropped question inside an already-open SSE stream.
    from api.feature_flags import is_strict_feature_enabled as _strict_flag

    pruned_messages = list(payload.messages)
    if _strict_flag("chat_history_prune"):
        from api.token_budget import budget_manager

        try:
            pruned_messages = budget_manager.prune_history(
                [{"role": m.role, "content": m.content} for m in payload.messages],
                max_tokens=8000,
                keep_system=False,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "MESSAGE_TOO_LONG", "message": sanitize_error_text(str(exc))},
            ) from exc
    safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(payload.session_id or ""))[:32]
    safe_uid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(user.user_id or ""))[:32]
    is_byok = bool(user_api_key and cfg.api_key == user_api_key)
    uses_user_key = is_byok or (_env_provider_config(cfg.id, payload.model) is None)
    failover_candidates = _resolve_failover_configs(cfg, is_byok=uses_user_key)
    fallback_configs = failover_candidates[1:] or None
    logger.info(
        "chat stream opened session=%s provider=%s user=%s byok=%s",
        safe_sid,
        cfg.id,
        safe_uid,
        is_byok,
    )
    tool_system_data = payload.system_data
    if tool_system_data is None and payload.project_id:
        _resolved_pid, tool_system_data = await _resolve_project_system_data(
            payload.project_id, n3_ctx.tenant_id, prompt=last_user_msg
        )
    return StreamingResponse(
        _with_sse_heartbeat(
            _chat_event_stream(
                payload.session_id,
                pruned_messages,
                cfg,
                fallback_configs=fallback_configs,
                tenant_id=getattr(user, "tenant_id", "") or "",
                context=n3_ctx,
                system_data=tool_system_data,
            )
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
