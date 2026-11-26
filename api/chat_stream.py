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
import json
import logging
import os
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing_extensions import Annotated

from api.dependencies import CurrentUser, get_current_user_from_header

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
    r"(sk-[A-Za-z0-9_-]{6,}|xox[a-zA-Z]-[A-Za-z0-9-]{6,}|AKIA[0-9A-Z]{16})"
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
    system_data: Optional[dict[str, Any]] = Field(default=None)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=32_768)
    stop: Optional[List[Annotated[str, Field(min_length=1, max_length=256)]]] = Field(
        default=None,
        max_length=8,
    )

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
      1. server environment key (providers on the ``chat_stream`` surface),
      2. the encrypted BYOK key store (providers on the ``byok`` surface —
         including the generic OpenAI/Anthropic compatible custom endpoints),
      3. an authorized client BYOK key header (``X-User-LLM-Key``) combined
         with the stored endpoint/model of the requested provider.

    Raises 503 when no provider can be configured.
    """
    effective_provider = (provider or user_provider or "").strip().lower() or None
    candidates = (effective_provider,) if effective_provider else SUPPORTED_PROVIDERS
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


# ─── Rate limiting (bounded sliding window, per user) ──────────────────────
_RATE_BUCKETS: Dict[str, List[float]] = {}


def reset_chat_rate_limiter() -> None:
    """Clear in-memory buckets (used by tests and admin resets)."""
    _RATE_BUCKETS.clear()


def enforce_chat_rate_limit(user_id: str) -> None:
    """Allow at most RATE_LIMIT_REQUESTS per user in the sliding window."""
    now = time.monotonic()
    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
    hits = [t for t in _RATE_BUCKETS.get(user_id, ()) if t > cutoff]
    if len(hits) >= RATE_LIMIT_REQUESTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMITED",
                "message": "Too many chat requests. Please retry shortly.",
            },
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
        )
    hits.append(now)
    _RATE_BUCKETS[user_id] = hits
    if len(_RATE_BUCKETS) > MAX_RATE_BUCKETS:
        # Self-prune: drop expired buckets, then (still oversized) oldest ones.
        for uid in [u for u, ts in _RATE_BUCKETS.items() if all(t <= cutoff for t in ts)]:
            del _RATE_BUCKETS[uid]
        while len(_RATE_BUCKETS) > MAX_RATE_BUCKETS:
            _RATE_BUCKETS.pop(next(iter(_RATE_BUCKETS)))


# ─── Secret redaction ──────────────────────────────────────────────────────
def sanitize_error_text(
    text: str, limit: int = MAX_ERROR_ECHO_CHARS, extra_secrets: Optional[List[str]] = None
) -> str:
    """Truncate and strip secret-shaped / configured-credential substrings."""
    out = _SECRET_SHAPE_RE.sub("[REDACTED]", text or "")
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


# ─── Upstream adapters (same wire patterns as ui/api/llm-proxy.js) ─────────
async def _openai_upstream_tokens(
    client: httpx.AsyncClient, cfg: ProviderConfig, payload_body: List[dict]
) -> AsyncIterator[str]:
    """Yield content deltas from an OpenAI-compatible /chat/completions SSE."""
    from api.feature_flags import is_strict_feature_enabled

    use_sys = is_strict_feature_enabled("chat_system_prompt")
    url = f"{cfg.base_url}/chat/completions"
    body = {
        "model": cfg.model,
        "messages": payload_body,
        "max_tokens": cfg.max_tokens or (8192 if use_sys else 4096),
        "temperature": 0.2 if use_sys else 0.7,
        "stream": True,
    }
    if cfg.stop:
        body["stop"] = list(cfg.stop)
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
                return
            try:
                parsed = json.loads(data)
            except ValueError:
                continue  # skip keep-alives / partial frames
            if parsed.get("error"):
                raise UpstreamProviderError(resp.status_code, data)
            delta = (parsed.get("choices") or [{}])[0].get("delta", {}).get("content")
            if delta:
                yield str(delta)


async def _anthropic_upstream_tokens(
    client: httpx.AsyncClient, cfg: ProviderConfig, payload_body: List[dict]
) -> AsyncIterator[str]:
    """Yield text deltas from the Anthropic /v1/messages SSE stream."""
    from api.feature_flags import is_strict_feature_enabled

    use_sys = is_strict_feature_enabled("chat_system_prompt")
    system_parts = [m["content"] for m in payload_body if m["role"] == "system"]
    chat_messages = [m for m in payload_body if m["role"] != "system"]
    body: dict = {
        "model": cfg.model.replace("anthropic/", ""),
        "max_tokens": cfg.max_tokens or (8192 if use_sys else 4096),
        "messages": chat_messages,
        "stream": True,
    }
    if cfg.stop:
        body["stop_sequences"] = list(cfg.stop)
    if use_sys:
        body["temperature"] = 0.2
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    url = f"{cfg.base_url}/messages"
    headers = {
        "Content-Type": _CONTENT_TYPE_JSON,
        "x-api-key": cfg.api_key,
        "anthropic-version": ANTHROPIC_VERSION_HEADER,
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
            try:
                parsed = json.loads(line[len(SSE_DATA_PREFIX) :].strip())
            except ValueError:
                continue
            event_type = parsed.get("type")
            if event_type == "content_block_delta":
                text = parsed.get("delta", {}).get("text")
                if text:
                    yield str(text)
            elif event_type == "message_stop":
                return
            elif event_type == "error":
                msg = parsed.get("error", {}).get("message") or "Anthropic stream error"
                raise UpstreamProviderError(resp.status_code, msg)


def _build_gemini_payload(payload_body: List[dict], cfg: Optional[ProviderConfig] = None) -> dict:
    """Construct Google Gemini contents payload with systemInstruction."""
    from api.feature_flags import is_strict_feature_enabled

    use_sys = is_strict_feature_enabled("chat_system_prompt")
    system_parts = [m["content"] for m in payload_body if m["role"] == "system"]
    chat_messages = [m for m in payload_body if m["role"] != "system"]
    contents = [
        {
            "role": "model" if m["role"] == "assistant" else "user",
            "parts": [{"text": m["content"]}],
        }
        for m in chat_messages
    ]
    max_output_tokens = 8192 if use_sys else 4096
    stop_sequences: List[str] = []
    if cfg is not None:
        if cfg.max_tokens:
            max_output_tokens = cfg.max_tokens
        if cfg.stop:
            stop_sequences = list(cfg.stop)
    body: dict = {
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2 if use_sys else 0.7,
            "maxOutputTokens": max_output_tokens,
        },
    }
    if stop_sequences:
        body["generationConfig"]["stopSequences"] = stop_sequences
    if system_parts:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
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
        for part in (candidates[0].get("content") or {}).get("parts") or []:
            text = part.get("text")
            if text:
                deltas.append(str(text))
    return deltas


async def _gemini_upstream_tokens(
    client: httpx.AsyncClient, cfg: ProviderConfig, payload_body: List[dict]
) -> AsyncIterator[str]:
    """Yield text deltas from Google Gemini streamGenerateContent SSE stream."""
    body = _build_gemini_payload(payload_body, cfg)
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
            for delta in _extract_gemini_deltas(data, resp.status_code):
                yield delta


_UPSTREAM_ADAPTERS = {
    "openai": _openai_upstream_tokens,
    "anthropic": _anthropic_upstream_tokens,
    "gemini": _gemini_upstream_tokens,
}

#: Adapters are selected by the provider's WIRE TYPE (``api_type``) — never by
#: the provider id — so every OpenAI-compatible provider (including the
#: generic custom endpoint) is served by the OpenAI adapter.


# ─── SSE envelope helpers ──────────────────────────────────────────────────
def _sse(event: str, data: dict) -> str:
    return f"event: {event}\n{SSE_DATA_PREFIX} {json.dumps(data, ensure_ascii=False)}\n\n"


async def _chat_event_stream(
    session_id: str,
    messages: List[ChatMessageIn],
    cfg: ProviderConfig,
) -> AsyncIterator[str]:
    """Drive the upstream adapter and translate failures into SSE events.

    Errors NEVER echo secrets: every outward message passes through
    :func:`sanitize_error_text`; unsanitized context goes to server logs
    only, and message CONTENT is never logged unless langfuse_output_capture
    feature flag is explicitly enabled.
    """
    started = time.monotonic()
    deltas = 0
    try:
        from api.feature_flags import is_strict_feature_enabled

        body = [{"role": m.role, "content": m.content} for m in messages]

        # P-A4: System prompt injection (etap_engineer_agent canonical prompt)
        if is_strict_feature_enabled("chat_system_prompt"):
            from agents.prompt_loader import get_system_prompt_async
            try:
                sys_prompt = await get_system_prompt_async("etap_engineer_agent")
            except Exception:
                from agents.prompt_loader import get_system_prompt
                sys_prompt = get_system_prompt("etap_engineer_agent")
            # P-B4: When chat_structured is also enabled, append output schema instructions
            if is_strict_feature_enabled("chat_structured") and sys_prompt:
                sys_prompt += (
                    "\n\nOUTPUT FORMAT INSTRUCTIONS:\n"
                    "Provide your final engineering response strictly formatted as a valid JSON object "
                    "matching the EngineerAnswer schema with keys: 'title', 'summary', 'status' ('complete'|'partial'|'needs_input'|'error'), "
                    "'study_type', 'findings', 'parameters', 'standards_referenced', 'recommendations', 'confidence'."
                )
            if sys_prompt and (not body or body[0].get("role") != "system"):
                body.insert(0, {"role": "system", "content": sys_prompt})

        # P-A5: Token budget history pruning (8000 token cap for etap_engineer_agent)
        if is_strict_feature_enabled("chat_history_prune"):
            from api.token_budget import budget_manager
            body = budget_manager.prune_history(body, max_tokens=8000, keep_system=True)

        async with _build_http_client() as client:
            adapter = _UPSTREAM_ADAPTERS.get(cfg.api_type)
            if adapter is None:
                raise UpstreamProviderError(
                    400,
                    f"the chat stream cannot drive the '{cfg.api_type}' wire type",
                )
            from integrations.langfuse_integration import langfuse_tracker
            obs_cm = langfuse_tracker.get_context_manager(
                name=f"chat_stream.{cfg.id}",
                metadata={"provider": cfg.id, "model": cfg.model, "agent": "etap_engineer_agent"},
                session_id=session_id,
            )
            with obs_cm as obs:
                collected_tokens: list[str] = []
                try:
                    async for delta in adapter(client, cfg, body):
                        deltas += 1
                        collected_tokens.append(delta)
                        if len(delta) > 16_000:  # defensive trim on pathological chunks
                            delta = delta[:16_000]
                        yield _sse("token", {"delta": delta})
                    if hasattr(obs, "update"):
                        full_output_text = "".join(collected_tokens)
                        if is_strict_feature_enabled("langfuse_output_capture"):
                            obs.update(output=full_output_text[:langfuse_tracker.max_capture_chars])
                        else:
                            # P-B5: Obfuscated summary — zero response content logged to tracker
                            obs.update(
                                output=f"[REDACTED: langfuse_output_capture=disabled, chars={len(full_output_text)}, deltas={deltas}, provider={cfg.id}]"
                            )
                except Exception as exc:
                    if hasattr(obs, "record_exception"):
                        with contextlib.suppress(Exception):
                            obs.record_exception(exc)
                    raise

        done_payload: dict[str, Any] = {
            "session_id": session_id,
            "provider": cfg.id,
            "deltas": deltas,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

        # P-B4: Backend validation against EngineerAnswer when chat_structured is enabled
        if is_strict_feature_enabled("chat_structured"):
            from api.answer_schema import EngineerAnswer

            full_text = "".join(collected_tokens).strip()
            try:
                ans_obj = EngineerAnswer.model_validate_json(full_text)
                done_payload["structured"] = True

                # V-04 (ADR-0003): Validate AI-generated parameters with deterministic assertion layer
                try:
                    from copilot.ai.engineering_assertions import validate_fallback_output

                    st = getattr(ans_obj, "study_type", None) or "load_flow"
                    p_data = getattr(ans_obj, "parameters", {}) or {}
                    if isinstance(p_data, dict) and p_data:
                        is_safe, summary = validate_fallback_output(str(st), p_data, strict_mode=False)
                        done_payload["assertion_passed"] = is_safe
                        done_payload["assertion_summary"] = summary
                except Exception as val_exc:
                    logger.debug("validate_fallback_output skipped in chat stream: %s", val_exc)
            except Exception as schema_err:
                done_payload["structured"] = False
                done_payload["structured_errors"] = [
                    f"{err.get('loc')}: {err.get('msg')}"
                    for err in getattr(schema_err, "errors", lambda: [])()
                ] if hasattr(schema_err, "errors") else ["JSON validation failed"]

        yield _sse("done", done_payload)
    except UpstreamProviderError as exc:
        sanitized = sanitize_error_text(exc.body_text, extra_secrets=[cfg.api_key])
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        safe_detail = re.sub(r"[\r\n]", " ", str(sanitized or ""))[:128]
        logger.warning(
            "chat stream upstream error session=%s provider=%s status=%s detail=%s",
            safe_sid,
            cfg.id,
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
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        logger.warning("chat stream timeout session=%s provider=%s", safe_sid, cfg.id)
        yield _sse(
            "error",
            {
                "code": "UPSTREAM_TIMEOUT",
                "message": "LLM provider timed out. Please retry.",
                "session_id": session_id,
            },
        )
    except httpx.HTTPError as exc:
        # Connectivity/DNS/TLS issues: generic message outward, detail logged.
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        logger.warning(
            "chat stream connectivity error session=%s provider=%s: %s",
            safe_sid,
            cfg.id,
            exc.__class__.__name__,
        )
        yield _sse(
            "error",
            {
                "code": "CONNECTIVITY_ERROR",
                "message": "Could not reach the LLM provider.",
                "session_id": session_id,
            },
        )
    except asyncio.CancelledError:
        raise  # client disconnected — propagate quietly, no error frame needed
    except Exception as exc:  # noqa: BLE001 — final belt-and-braces guard
        safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(session_id or ""))[:32]
        logger.exception(
            "chat stream unexpected failure session=%s provider=%s: %s",
            safe_sid,
            cfg.id,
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


async def _study_intent_event_stream(
    *,
    prompt: str,
    context: Any,
    study_type: str,
    requires_approval: bool,
    system_data: Optional[dict[str, Any]],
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
    for entry in plan:
        if entry["status"] == "READY":
            dispatch_res = await dispatch_chat_to_orchestrator(
                prompt=prompt,
                context=context,
                study_type=entry["action"],
                system_data=system_data,
            )
            if dispatch_res.get("orchestrated"):
                entry["status"] = "COMPLETED"
                new_rev = next_revision_label(context.active_revision)
                context.active_revision = new_rev
                yield _sse(
                    "workflow_step",
                    {"type": "workflow_step", "run_id": run_id, **entry, "result": dispatch_res.get("result")},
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

    yield _sse("token", {"delta": " ".join(summary_parts)})
    yield _sse(
        "done",
        {
            "session_id": context.session_id,
            "provider": "unified_chat_core",
            "run_id": run_id,
            "active_revision": context.active_revision,
            "status": final_status,
        },
    )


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
    """Return the latest persisted AgentRunRecord for UI refresh & approval recovery."""
    from engine.unified_chat_core import AgentRunStore

    store = AgentRunStore()
    run = await store.get_latest_run(
        session_id=session_id,
        project_id=project_id,
        tenant_id=user.tenant_id or "default_tenant",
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
    # Gate N3: bind live UniversalSessionContext for ChiefEngineeringOrchestrator routing
    from engine.unified_chat_core import (
        UniversalSessionContext,
        parse_chat_study_intent,
    )

    n3_ctx = UniversalSessionContext(
        session_id=payload.session_id,
        tenant_id=user.tenant_id or "default_tenant",
        user_id=user.user_id,
        project_id=payload.project_id,
        active_revision=payload.active_revision or "Rev-0",
    )

    # Gate N1.2: sanitize user prompt messages at chat stream intake
    from security.prompt_shield import sanitize_prompt_input

    sanitized_messages = []
    for msg in payload.messages:
        clean_text, _was_sanitized, _patterns = sanitize_prompt_input(
            msg.content, source="api.chat_stream"
        )
        sanitized_messages.append(msg.model_copy(update={"content": clean_text}))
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
            _study_intent_event_stream(
                prompt=last_user_msg,
                context=n3_ctx,
                study_type=intent.study_type,
                requires_approval=intent.requires_approval,
                system_data=resolved_system_data,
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

    # M4.5 / R-5: Single-point model cascade resolution when model is not explicitly pinned
    if not payload.model and payload.messages:
        try:
            from integrations.model_router import resolve_model
            from integrations.provider_policy import provider_models

            prompt_content = " ".join(m.content for m in payload.messages if getattr(m, "content", None))
            selection = resolve_model(prompt_content)
            if selection is not None:
                served_models = provider_models(cfg.id)
                if selection.model in served_models:
                    cfg = cfg.model_copy(update={"model": selection.model})
                    logger.info(
                        "chat stream resolved model via policy cascade: %s (tier: %s)",
                        selection.model,
                        selection.tier,
                    )
        except Exception as exc:
            logger.debug("resolve_model skipped in chat stream: %s", exc)
    safe_sid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(payload.session_id or ""))[:32]
    safe_uid = re.sub(_SAFE_SESSION_ID_PATTERN, "", str(user.user_id or ""))[:32]
    is_byok = bool(user_api_key and cfg.api_key == user_api_key)
    logger.info(
        "chat stream opened session=%s provider=%s user=%s byok=%s",
        safe_sid,
        cfg.id,
        safe_uid,
        is_byok,
    )
    return StreamingResponse(
        _chat_event_stream(payload.session_id, payload.messages, cfg),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
