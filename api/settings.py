"""
api/settings.py — Settings API for user-supplied API keys

Endpoints:
  GET  /api/v1/settings/keys           — list all keys (masked)
  GET  /api/v1/settings/keys/{provider} — get one key (masked)
  POST /api/v1/settings/keys/{provider} — save/update a key
  DELETE /api/v1/settings/keys/{provider} — delete a key
  POST /api/v1/settings/keys/{provider}/test — test a key
  POST /api/v1/settings/keys/{provider}/activate — enable/disable
  POST /api/v1/settings/rotate         — rotate a secret by NAME (no value)
  GET  /api/v1/settings/health         — storage health check

SECURITY:
    - Keys are NEVER returned in plaintext (always masked: sk-***...***)
    - Keys are encrypted with AES-256 before storage
    - Test endpoint makes a minimal API call to verify the key works
    - Rotate endpoint accepts ONLY the key NAME. It never accepts a value.
      For provider API keys, the stored entry is deleted and the user must
      save a new value via POST /keys/{provider}. For environment-backed
      secrets (FERNET_ENCRYPTION_KEY, JWT_SECRET_KEY, …), the server cannot
      rotate them at runtime; the endpoint logs the request and returns
      actionable instructions instead of silently 404'ing.

Usage:
    # Save an OpenAI key
    POST /api/v1/settings/keys/openai
    {
        "api_key": "sk-xxx",
        "base_url": "https://api.openai.com/v1",  // optional
        "model_name": "gpt-5.5"                     // optional
    }

    # Get all keys (masked)
    GET /api/v1/settings/keys
    → {
        "openai": {"api_key_masked": "sk-***...***", "is_active": true, ...},
        "gemini": {"api_key_masked": "AIz***...***", "is_active": false, ...}
      }

    # Test a key
    POST /api/v1/settings/keys/openai/test
    → {"success": true, "data": {"success": true, "message": "OpenAI API key is valid",
       "provider": "openai", "latency_ms": 214, "reason": "ok"}}

    # Rotate an env-backed secret (no value transmitted)
    POST /api/v1/settings/rotate
    → {"success": true, "rotated": false, "key": "FERNET_ENCRYPTION_KEY",
       "message": "'FERNET_ENCRYPTION_KEY' is managed by the deployment …"}
"""

from __future__ import annotations

import logging
import os
from typing import Any

import fastapi

try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

import re as _re_for_log

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
)
from services.api_key_store import APIKeyStore, api_key_store

_SAFE_LOG_RE = _re_for_log.compile(r"[\x00-\x1f\x7f]")


def _sanitize_for_log(value: object, max_len: int = 200) -> str:
    """Sanitize user-controlled input before writing to logs."""
    if value is None:
        return "None"
    s = _SAFE_LOG_RE.sub("_", str(value))
    if len(s) > max_len:
        s = s[:max_len] + "...[truncated]"
    return s


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

# Type alias for FastAPI dependency (SonarCloud S8410)
ApiKeyDep = Annotated[str, Depends(get_api_key)]


# ─── Request models ────────────────────────────────────────────────────────


class SaveKeyRequest(BaseModel):
    """Request body for saving an API key."""

    api_key: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="The API key (will be encrypted before storage)",
    )
    base_url: str | None = Field(
        default=None,
        max_length=500,
        description="Custom endpoint URL (e.g., https://api.openai.com/v1)",
    )
    model_name: str | None = Field(
        default=None,
        max_length=100,
        description="Model name override (e.g., gpt-5.5)",
    )
    is_active: bool = Field(
        default=True,
        description="Whether this key should be used by the CUA Loop",
    )
    is_platform: bool = Field(
        default=False,
        description="Whether this is a platform-wide fallback key (admin only)",
    )


class ActivateKeyRequest(BaseModel):
    """Request body for activating/deactivating a key."""

    is_active: bool = Field(..., description="True to enable, False to disable")


class RotateKeyRequest(BaseModel):
    """Request body for rotating a secret by NAME only.

    SECURITY: this model intentionally does NOT have a `value` field. The
    server generates (or refuses to rotate) the new value — the client never
    sends one. This prevents secret leakage through the rotate API.
    """

    key: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Name of the secret to rotate (e.g. FERNET_ENCRYPTION_KEY). Value is NEVER sent.",
    )


# ─── Rotation allowlist ─────────────────────────────────────────────────────
# These are environment-variable-backed secrets that the UI's AllConfigurationTab
# marks as `isSecret: true`. The server CANNOT rotate them at runtime (they
# live in the OS environment / secret manager), but we accept the request so
# the UI gets a clear, actionable response instead of a silent 404.
# Audit note: keep this list in sync with the `isSecret: true` entries in
# `ui/src/components/AllConfigurationTab.tsx`.
ROTATABLE_ENV_SECRETS: frozenset[str] = frozenset(
    {
        "FERNET_ENCRYPTION_KEY",
        "ENCRYPTION_KEY",
        "CSRF_SECRET",
        "SESSION_SECRET",
        "POSTGRES_PASSWORD",
        "MASTRA_DB_URL",
        "AKAMAI_ORIGIN_SECRET",
        "CLOUDFLARE_ORIGIN_SECRET",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "VERCEL_TOKEN",
    }
)

# Provider API keys that CAN be rotated server-side via APIKeyStore.
# Deleting the stored entry forces the user to save a new value via
# POST /keys/{provider}. The new value never traverses this rotate endpoint.
ROTATABLE_PROVIDER_KEYS: frozenset[str] = frozenset(
    {"OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"}
)


# ─── Endpoints ─────────────────────────────────────────────────────────────


def _require_user_tenant(current_user: CurrentUser) -> tuple[str, str]:
    """Validate that caller has an authenticated, non-default tenant and user identity."""
    tenant_id = str(current_user.tenant_id or "").strip()
    if not tenant_id or tenant_id.lower() == "default":
        raise HTTPException(
            status_code=403,
            detail="Valid, non-default tenant_id is required",
        )
    user_id = str(current_user.user_id or "").strip()
    if not user_id:
        raise HTTPException(
            status_code=401,
            detail="Authenticated user_id is required",
        )
    return tenant_id, user_id


@router.get("/keys")
async def list_keys(
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """List all stored API keys (masked — never returns plaintext) scoped to tenant/user."""
    try:
        tenant_id, user_id = _require_user_tenant(current_user)
        keys = api_key_store.get_all_keys(tenant_id=tenant_id, user_id=user_id)
        return JSONResponse(
            content={
                "success": True,
                "data": keys,
                "providers": list(keys.keys()),
            },
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("Failed to list API keys")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "list_failed",
                "message": "Failed to list API keys",
            },
        )


@router.get("/keys/{provider}")
async def get_key(
    provider: str,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Get a single API key (masked — never returns plaintext) scoped to tenant/user."""
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported provider '{provider}'. Must be one of: {APIKeyStore.SUPPORTED_PROVIDERS}",
        )

    tenant_id, user_id = _require_user_tenant(current_user)
    config = api_key_store.get_key(provider, tenant_id=tenant_id, user_id=user_id)
    if not config:
        return JSONResponse(
            content={
                "success": True,
                "data": None,
                "message": f"No key stored for provider '{provider}'",
            },
        )

    return JSONResponse(content={"success": True, "data": config.to_masked_dict()})


@router.post("/keys/{provider}", responses={400: {"description": "Invalid API key configuration"}})
async def save_key(
    provider: str,
    request: SaveKeyRequest,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Save or update an API key (encrypted with AES-256) scoped to tenant/user."""
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported provider '{provider}'. Must be one of: {APIKeyStore.SUPPORTED_PROVIDERS}",
        )

    tenant_id, user_id = _require_user_tenant(current_user)
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can configure API keys.",
        )
    if request.is_platform:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant administrators are restricted to tenant-scoped keys and cannot configure platform-wide keys.",
        )
    is_platform = False

    try:
        api_key_store.set_key(
            provider=provider,
            api_key=request.api_key,
            base_url=request.base_url,
            model_name=request.model_name,
            is_active=request.is_active,
            tenant_id=tenant_id,
            user_id=user_id,
            is_platform=is_platform,
        )
        # Return masked version (never the plaintext)
        config = api_key_store.get_key(provider, tenant_id=tenant_id, user_id=user_id)
        masked = config.to_masked_dict() if config else None
        return JSONResponse(
            content={
                "success": True,
                "data": masked,
                "message": f"API key for '{provider}' saved successfully (encrypted)",
            },
        )
    except ValueError as exc:
        logger.warning(
            "api_key_save_validation_failed provider=%s error=%s",
            _sanitize_for_log(provider),
            _sanitize_for_log(str(exc)),
        )
        raise HTTPException(
            status_code=400,
            detail=f"Invalid API key configuration: {exc}",
        ) from exc
    except Exception:  # noqa: BLE001
        logger.exception("Failed to save API key")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "save_failed", "message": "Failed to save API key"},
        )


@router.delete("/keys/{provider}")
async def delete_key(
    provider: str,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Delete an API key permanently."""
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported provider '{provider}'. Must be one of: {APIKeyStore.SUPPORTED_PROVIDERS}",
        )

    tenant_id, user_id = _require_user_tenant(current_user)
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can delete API keys.",
        )
    deleted = api_key_store.delete_key(provider, tenant_id=tenant_id, user_id=user_id)
    return JSONResponse(
        content={
            "success": deleted,
            "message": f"API key for '{provider}' deleted"
            if deleted
            else f"No key found for provider '{provider}'",
        },
    )


@router.post("/keys/{provider}/activate")
async def activate_key(
    provider: str,
    request: ActivateKeyRequest,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Enable or disable a key without deleting it."""
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported provider '{provider}'. Must be one of: {APIKeyStore.SUPPORTED_PROVIDERS}",
        )

    tenant_id, user_id = _require_user_tenant(current_user)
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can activate or deactivate API keys.",
        )
    updated = api_key_store.set_active(provider, request.is_active, tenant_id=tenant_id, user_id=user_id)
    return JSONResponse(
        content={
            "success": updated,
            "message": f"Key for '{provider}' {'activated' if request.is_active else 'deactivated'}",
        },
    )


@router.post("/rotate", responses={400: {"description": "Key is not rotatable"}})
async def rotate_secret(
    request: RotateKeyRequest,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Rotate a secret by NAME.

    Accepts ONLY the key name — never the value. Two code paths:

    1. **Provider API keys** (OPENAI_API_KEY, GEMINI_API_KEY, ANTHROPIC_API_KEY):
       The stored entry is deleted from APIKeyStore. The caller must save a
       new value via ``POST /api/v1/settings/keys/{provider}``. Returns
       ``rotated: true``.

    2. **Environment-backed secrets** (FERNET_ENCRYPTION_KEY, CSRF_SECRET,
       R2_SECRET_ACCESS_KEY, …): The server cannot rotate these at runtime
       because they live in the OS environment / secret manager. The request
       is logged for audit purposes and the response contains actionable
       instructions ("rotate via your secret manager and restart").
       Returns ``rotated: false``.

    Any key not in the union of the two allowlists is rejected with 400 to
    prevent probing of arbitrary environment variables.
    """
    tenant_id, user_id = _require_user_tenant(current_user)
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can rotate secrets.",
        )
    # Normalize: env var names are uppercase, alphanumeric + underscore only.
    key = request.key.upper().strip()

    # ─── Provider-key path (server-side rotation via APIKeyStore) ────────
    if key in ROTATABLE_PROVIDER_KEYS:
        # OPENAI_API_KEY → provider "openai"
        provider = key.removesuffix("_API_KEY").lower()
        if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "rotated": False,
                    "key": key,
                    "error": "unsupported_provider",
                    "message": (
                        f"Provider '{provider}' is not in the supported list: "
                        f"{sorted(APIKeyStore.SUPPORTED_PROVIDERS)}"
                    ),
                },
            )
        deleted = api_key_store.delete_key(provider, tenant_id=tenant_id, user_id=user_id)
        logger.info(
            "provider_key_rotated key=%s provider=%s tenant=%s user=%s deleted=%s",
            key,
            provider,
            tenant_id,
            user_id,
            deleted,
        )
        return JSONResponse(
            content={
                "success": True,
                "rotated": deleted,
                "key": key,
                "message": (
                    f"Provider key '{key}' deleted. Save a new value via "
                    f"POST /api/v1/settings/keys/{provider}."
                ),
            }
        )

    # ─── Environment-backed path (manual rotation required) ─────────────
    if key in ROTATABLE_ENV_SECRETS:
        # Log the rotation request so audit trails capture who asked for what.
        # We do NOT touch os.environ here — env vars are owned by the
        # deployment environment (Vault, AWS Secrets Manager, GitHub Actions
        # secrets, etc.) and mutating them at runtime would not survive a
        # restart and could break running workers holding the old value.
        logger.info(
            "env_secret_rotation_requested key=%s — env-backed, manual rotation required",
            key,
        )
        return JSONResponse(
            content={
                "success": True,
                "rotated": False,
                "key": key,
                "message": (
                    f"'{key}' is managed by the deployment environment. "
                    "Rotate it via your secret manager (Vault, AWS Secrets Manager, "
                    "GitHub Actions secrets) and restart the service. "
                    "The new value never traverses this API."
                ),
            }
        )

    # ─── Reject unknown keys to prevent env-var probing ─────────────────
    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "rotated": False,
            "key": key,
            "error": "not_rotatable",
            "message": (
                f"Key '{key}' is not in the rotatable secrets allowlist. "
                "If this is a real secret that should be rotatable, add it to "
                "ROTATABLE_ENV_SECRETS or ROTATABLE_PROVIDER_KEYS in api/settings.py."
            ),
        },
    )


@router.post("/keys/{provider}/test")
async def test_key(
    provider: str,
    request: fastapi.Request,
    _: ApiKeyDep,
    current_user: CurrentUser = Depends(get_current_user_from_header),
) -> JSONResponse:
    """Test an API key by making a minimal upstream API call."""
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported provider '{provider}'. Must be one of: "
                f"{sorted(APIKeyStore.SUPPORTED_PROVIDERS)}"
            ),
        )

    tenant_id, user_id = _require_user_tenant(current_user)
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can test API keys.",
        )

    inline_config = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            from services.api_key_store import APIKeyConfig

            inline_api_key = body.get("api_key")
            if isinstance(inline_api_key, str) and inline_api_key.strip():
                inline_config = APIKeyConfig(
                    provider=provider,
                    api_key=inline_api_key.strip(),
                    base_url=body.get("base_url"),
                    model_name=body.get("model_name"),
                    is_active=True,
                    tenant_id=tenant_id,
                    user_id=user_id,
                )
    except Exception:
        inline_config = None

    if inline_config is not None:
        config = inline_config
    else:
        config = api_key_store.get_key(provider, tenant_id=tenant_id, user_id=user_id)
        if not config:
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": "key_not_found",
                    "message": f"No key stored for provider '{provider}'. Save a key first.",
                },
            )

    # Capability-driven probe — the registry comes from the policy document.
    try:
        result = test_provider_key(provider, config)
    except Exception:  # noqa: BLE001 — never leak a stack trace to the client
        logger.exception("Key test failed")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "test_failed", "message": "Failed to test API key"},
        )

    # Outer flag = endpoint outcome (the probe ran). Inner flag = key outcome.
    return JSONResponse(content={"success": True, "data": result})


@router.get("/health")
async def settings_health(
    _: ApiKeyDep,
) -> (
    JSONResponse
):  # NOSONAR Annotated[T, Depends(...)] migration will be done in API refactoring sprint
    """Get the API key storage health status and email provider diagnostics."""
    from datetime import datetime, timezone

    from integrations.resend_email import resend_client

    from datetime import datetime, timezone

    email_status = await resend_client.check_health()
    data = api_key_store.health_check()
    data["email_provider"] = email_status.get("status", "disabled")
    data["email_details"] = email_status.get("details", "")
    data["last_error_code"] = email_status.get("last_error_code", None)
    data["checked_at"] = datetime.now(timezone.utc).isoformat()
    data["registration_mode"] = os.getenv("REGISTRATION_MODE", "INVITE_ONLY").strip().lower()
    data["registration_requires_approval"] = os.getenv("REGISTRATION_REQUIRES_APPROVAL", "false").strip().lower() == "true"
    return JSONResponse(content={"success": True, "data": data})


# ─── Internal: key testing (single implementation) ──────────────────────────


def test_provider_key(provider: str, config) -> dict[str, Any]:
    """Test a provider key and return the ``data`` half of the envelope.

    This is the ONE implementation of the key test. It is backed by
    ``services.provider_probe``, whose registry is derived from the ``probe``
    block of ``config/llm-provider-policy.json`` — so every provider the key
    store supports is genuinely reachable, and none of them can answer with a
    fabricated "unknown provider" string.

    ``hf-space/app.py`` imports this function so the HF deployment and the
    FastAPI deployment return byte-identical envelopes.
    """
    from services.provider_probe import probe_provider

    return probe_provider(provider, config)


__all__ = ["router", "test_provider_key"]
