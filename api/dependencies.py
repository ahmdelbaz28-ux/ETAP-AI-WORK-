"""
api/dependencies.py — Shared FastAPI dependencies.

Provides reusable dependency callables for:

* JWT-based current-user resolution (``get_current_user``)
* Role-based access control (``require_role``)
* API-key validation (``get_api_key``)
* Pagination parameter parsing (``PaginationParams``)
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
from typing import Any, Optional

import jwt
from fastapi import Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import MSG_USER_NOT_FOUND
from api.database import get_db
from api.environment import (
    DEV_ENVIRONMENTS,
    auth_disabled_allowed,
    get_environment,
    is_production_environment,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
try:
    from dotenv import load_dotenv

    _existing_env_keys = {
        k: os.environ.get(k) for k in ("ENVIRONMENT", "ENV", "APP_ENV") if k in os.environ
    }
    load_dotenv()
    if _existing_env_keys:
        for k in ("ENVIRONMENT", "ENV", "APP_ENV"):
            if k not in _existing_env_keys and k in os.environ:
                del os.environ[k]
except ImportError:
    pass

_env = get_environment()
_is_dev = _env in DEV_ENVIRONMENTS

_jwt_key = os.getenv("JWT_SECRET_KEY", "")
if not _jwt_key:
    # Explicit opt-in required for ephemeral dev fallback to avoid accidental multi-replica drift
    if _is_dev and (
        os.getenv("ALLOW_EPHEMERAL_JWT_IN_DEV", "").lower() in ("1", "true", "yes")
        or os.getenv("CI", "").lower() == "true"
        or os.getenv("GITHUB_ACTIONS", "").lower() == "true"
        or _env in ("test", "testing", "ci")
    ):
        _jwt_key = secrets.token_hex(32)
        logger.warning(
            "JWT_SECRET_KEY not set. Ephemeral key generated for dev/CI test run. "
            "Tokens will be invalidated on restart and will fail across multiple replicas. DO NOT USE IN PRODUCTION."
        )
    else:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be set in environment (current: '{_env}'). "
            "Refusing to start without an explicit JWT secret key (Fail-Closed Security Guard). "
            "Random fallback keys cause authentication failures across multi-replica deployments "
            "(such as Hugging Face Spaces or container clusters) and invalidate tokens on restart. "
            'Generate with: python -c "import secrets; print(secrets.token_hex(32))"'
        )
JWT_SECRET_KEY: str = _jwt_key
JWT_ALGORITHM: str = "HS256"

# SR-010/SR-011: known-insecure sample values (committed in docker-compose.yml
# history / docs / CI workflow fixtures). Non-empty length checks alone are
# NOT enough — a sample secret must never be accepted for token operations.
# SECURITY (audit 2026-12 HIGH): CI-committed fixture secrets below passed the
# guard because only length was checked — they are now explicitly blocked so
# a leaked CI key can never be reused as a real deployment secret.
_INSECURE_JWT_SAMPLES = {
    "test-secret-32-bytes-long-aaaa-bbbb",
    "super_secret_session_key_minimum_43_characters_long_entropy_12345",
    "your-jwt-secret-key-minimum-32-characters",
    "change-me-to-a-secure-random-32-character-secret",
    # CI workflow fixture values (committed in .github/workflows/*)
    "ci-test-jwt-secret-key-for-github-actions-32-bytes-min",
    "ci-runtime-probe-jwt-secret-key-not-production",
    "schema-generation-test-key-not-for-production",
    # X-ddf9d1055e: agent-contract.yml fixture credential — the workflow
    # publishes ENGINEERING_SERVICE_API_KEY=ci-runtime-probe-not-a-real-secret
    # and its comment claims it is "never accepted in production"; it was
    # absent from this deny-list. Never accept it for token/API-key use.
    "ci-runtime-probe-not-a-real-secret",
    "development",
}
if len(_jwt_key) < 32 or _jwt_key in _INSECURE_JWT_SAMPLES:
    raise RuntimeError(
        "JWT_SECRET_KEY is too weak (<32 bytes) or is a known-insecure sample "
        "value. Refusing to start. "
        'Generate with: python -c "import secrets; print(secrets.token_hex(32))"'
    )

# ---------------------------------------------------------------------------
# API key configuration
# ---------------------------------------------------------------------------

API_KEY: str = os.getenv("ENGINEERING_SERVICE_API_KEY", "")
if not API_KEY:
    if not _is_dev:
        raise RuntimeError(
            f"ENGINEERING_SERVICE_API_KEY must be set in non-development environment '{_env}'. "
            "Refusing to start with no API key (Fail-Closed Security Guard).",
        )
    logger.warning("ENGINEERING_SERVICE_API_KEY not set — API key auth disabled in development")
if API_KEY in _INSECURE_JWT_SAMPLES or API_KEY == "etap_dev_api_key_1234567890":
    raise RuntimeError(
        "ENGINEERING_SERVICE_API_KEY is a known-insecure sample value "
        "(committed in docker-compose.yml history). Refusing to start. "
        'Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
    )


# ---------------------------------------------------------------------------
# Pagination parameters
# ---------------------------------------------------------------------------


class PaginationParams(BaseModel):
    """Parsed pagination parameters for list endpoints.

    Attributes:
        page: 1-based page number (must be >= 1).
        page_size: Number of items per page (1–100, default 20).
    """

    model_config = ConfigDict(frozen=True)

    page: int = Field(default=1, ge=1, description="1-based page number")
    page_size: int = Field(default=20, ge=1, le=100, description="Items per page")

    @property
    def offset(self) -> int:
        """Calculate the SQL ``OFFSET`` value."""
        return (self.page - 1) * self.page_size


def pagination_params(
    page: int = Query(default=1, ge=1, description="1-based page number"),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page"),
) -> PaginationParams:
    """FastAPI dependency that parses pagination query parameters."""
    return PaginationParams(page=page, page_size=page_size)


# ---------------------------------------------------------------------------
# Current-user dependency
# ---------------------------------------------------------------------------


class CurrentUser(BaseModel):
    """Representation of the authenticated user injected into route handlers.

    This is a lightweight DTO; it is **not** an ORM model.

    V-07 (Phase 2): Added ``tenant_id`` to support multi-tenant isolation.
    The tenant_id is extracted from the JWT payload and propagated to
    all downstream handlers, ORM queries, and the PostgreSQL RLS
    session variable.
    """

    model_config = ConfigDict(frozen=True)

    user_id: str
    username: str
    email: str
    role: str
    is_active: bool = True
    account_status: str = "active"
    tenant_id: str = ""


def _decode_jwt(
    token: str,
    secret: Optional[str] = None,
    algorithms: Optional[list[str]] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Canonical raw JWT decoding helper, encapsulated in api/dependencies.py.

    Pinned strictly to HS256 to prevent algorithm confusion/substitution attacks.
    Always decodes with algorithms=["HS256"] — any other algorithm is stripped
    from the caller-supplied list before the call to jwt.decode().
    Effective call: jwt.decode(token, key, algorithms=["HS256"])
    """
    if algorithms and "HS256" not in algorithms:
        raise ValueError("Only HS256 algorithm is supported")
    key = secret or JWT_SECRET_KEY
    # Strictly pin to HS256 to prevent algorithm confusion attacks (CVE-2015-9235 style)
    return jwt.decode(token, key, algorithms=["HS256"], **kwargs)


def _validate_jwt_access_token_sync(
    token: str,
    require_sub: bool = True,
    secret: Optional[str] = None,
    algorithms: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Synchronous JWT access token validation (decoding, signature, expiration, type)."""
    try:
        payload = _decode_jwt(token, secret=secret, algorithms=algorithms)
    except jwt.ExpiredSignatureError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
        ) from err
    except jwt.InvalidTokenError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        ) from err

    user_id = payload.get("sub")
    token_type = payload.get("type")

    if token_type != "access" or (require_sub and (not user_id or not str(user_id).strip())):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    jti = payload.get("jti")
    if jti:
        try:
            from api.auth import _is_token_blacklisted_sync

            if _is_token_blacklisted_sync(jti):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token has been revoked",
                )
        except ImportError:
            pass

    return payload


async def _validate_jwt_access_token(
    token: str,
    require_sub: bool = True,
    secret: Optional[str] = None,
    algorithms: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Canonical JWT access token validator.

    Decodes the JWT, validates expiration/signature, asserts type == 'access',
    checks the JTI blacklist asynchronously, and optionally verifies that 'sub'
    is non-empty.

    Raises HTTPException(401) on failure.
    """
    payload = _validate_jwt_access_token_sync(
        token, require_sub=require_sub, secret=secret, algorithms=algorithms
    )

    jti = payload.get("jti")
    if jti:
        try:
            from api.auth import _is_token_blacklisted

            if await _is_token_blacklisted(jti):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token has been revoked",
                )
        except ImportError:
            from api.environment import is_production_environment

            if is_production_environment():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Authentication service unavailable: revocation check failure",
                )
            logger.warning(
                "token_blacklist_import_failed jti=%s — blacklist check skipped.",
                jti,
            )

    return payload


async def get_current_user(
    db: AsyncSession = Depends(get_db),  # noqa: B008
    authorization: str | None = None,  # injected by FastAPI header param
) -> CurrentUser:
    """Validate the JWT from the ``Authorization: Bearer <token>`` header.

    Returns a :class:`CurrentUser` instance on success, or raises 401.
    """
    # Import here to avoid circular imports at module level
    from api.auth import User  # noqa: WPS433

    if authorization is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
        )

    token = _extract_bearer_token(authorization)
    payload = await _validate_jwt_access_token(token, require_sub=True)
    from api.auth import _is_token_blacklisted

    jti = payload.get("jti")
    if jti and await _is_token_blacklisted(jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
        )
    user_id = str(payload.get("sub", "")).strip()

    # Verify the user still exists and is active
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=MSG_USER_NOT_FOUND,
        )

    if getattr(user, "account_status", "active") == "pending":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_PENDING_APPROVAL",
                "message": "Your account is pending admin approval. Please wait for review.",
                "message_ar": "حسابك في انتظار موافقة المشرف. يرجى الانتظار.",
            },
        )
    if getattr(user, "account_status", "active") == "rejected":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_REJECTED",
                "message": "Your account registration was not approved.",
                "message_ar": "لم تتم الموافقة على تسجيل حسابك.",
            },
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is deactivated",
        )

    # Owner round 2027-01-01 (item 1): the access token carries the role the user HAD at
    # sign-in. A role change (or a password change — same epoch) must stop every older
    # token, not only the refresh token, or a demoted user keeps the old rights until
    # the token expires.
    from api.platform_roles import token_precedes_revocation  # noqa: PLC0415

    if token_precedes_revocation(payload, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "TOKEN_REVOKED",
                "message": "Your session was ended by a recent account change (role or password). Please sign in again.",
                "message_ar": "أُنهيت جلسة دخولك بسبب تغيير حديث في حسابك (الدور أو كلمة المرور). سجّل الدخول مجدداً.",
            },
        )

    # SECURITY (self-critique M-2): After the user is verified from the
    # database, we override the ContextVar tenant_id with the DB-verified
    # value. This prevents a scenario where the JWT contains a different
    # tenant_id (e.g., due to token being issued before a tenant change)
    # and the middleware sets the wrong RLS session variable.
    # The middleware runs BEFORE this dependency, so the RLS variable was
    # initially set from the JWT. Now we correct it from the DB source.
    from api.request_context import set_tenant_id as _set_ctx_tenant_id

    db_tenant_id = str(user.tenant_id) if user.tenant_id else ""
    _set_ctx_tenant_id(db_tenant_id)

    return CurrentUser(
        user_id=str(user.id),
        username=user.username,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        account_status=getattr(user, "account_status", "active"),
        tenant_id=db_tenant_id,
    )


async def get_current_user_from_header(
    db: AsyncSession = Depends(get_db),  # noqa: B008
    authorization: str = Header(default="", alias="Authorization"),
) -> CurrentUser:
    """Convenience dependency that reads the ``Authorization`` header automatically."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
        )
    return await get_current_user(db=db, authorization=authorization)


async def get_optional_current_user_from_header(
    request: Request,
    db: AsyncSession = Depends(get_db),  # noqa: B008
    authorization: str = Header(default="", alias="Authorization"),
) -> Optional[CurrentUser]:
    """Best-effort :class:`CurrentUser` resolution — ``None`` instead of 401.

    Used by endpoints that accept BOTH service-to-service API-key clients
    (no user identity exists) and JWT-authenticated user clients. When a
    ``Authorization: Bearer`` header is present AND valid, the authenticated
    :class:`CurrentUser` is returned; otherwise ``None`` is returned.

    This NEVER fabricates an identity (no ``"system"``/``"default"`` user)
    and NEVER reads identity from a request body — audit attribution fields
    such as ``ResultStore.created_by`` must originate from the validated JWT
    context only. Auth enforcement itself stays with ``get_api_key``: an
    invalid Bearer plus a valid API key keeps working exactly as before
    (the endpoint is still gated), the caller simply has no user identity.
    """
    if not authorization:
        return None
    try:
        return await get_current_user(db=db, authorization=authorization)
    except HTTPException as exc:
        # Invalid/expired/revoked token — record error on request state so downstream
        # endpoints know an invalid user token was attempted.
        if hasattr(request, "state"):
            request.state.bearer_auth_error = exc
        return None


# ---------------------------------------------------------------------------
# Role-based access control
# ---------------------------------------------------------------------------


def require_role(*roles: str):
    """Dependency factory that restricts access to users with the given roles.

    Usage::

        admin_only = require_role("admin")
        editor_or_admin = require_role("editor", "admin")

        @router.delete("/users/{user_id}", dependencies=[Depends(admin_only)])
        async def delete_user(user_id: str, ...):
            ...

    Returns a dependency callable suitable for ``Depends()``.
    """

    async def _check_role(  # NOSONAR async function uses sync I/O for compatibility reasons
        user: CurrentUser = Depends(get_current_user_from_header),  # noqa: B008
    ) -> CurrentUser:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions.",
            )
        return user

    return _check_role


# ---------------------------------------------------------------------------
# API-key dependency
# ---------------------------------------------------------------------------


async def get_api_key(  # NOSONAR async function uses sync I/O for compatibility reasons
    request: Request,
    x_api_key: str = Header(default="", alias="X-API-Key"),
) -> str:
    """Validate the ``X-API-Key`` header against the configured API key.

    Raises 401 if the key is missing or does not match. If no
    ``ENGINEERING_SERVICE_API_KEY`` is configured, the check is skipped
    (useful for local development).

    JWT bypass: if the request carries a VALID ``Authorization: Bearer``
    header (JWT), the X-API-Key check is skipped. This allows the React
    frontend — which authenticates users via JWT from /api/v1/auth/login —
    to access asset/project endpoints without also sending an X-API-Key
    header. The JWT is validated here to prevent bypass with arbitrary
    "Bearer <anything>" strings.
    """
    if auth_disabled_allowed():
        return ""

    expected_key = os.getenv("ENGINEERING_SERVICE_API_KEY", API_KEY)
    if not expected_key:
        # SECURITY AUDIT 2026-08-02 (DEP-2 fix):
        # Previously, when ENGINEERING_SERVICE_API_KEY was not set, the
        # function returned "" — meaning ALL endpoints using
        # Depends(get_api_key) had ZERO authentication.
        # Fix: In production, this is a hard error (raised at startup above).
        # In development, we still allow it but log a prominent warning.
        if not is_production_environment():
            logger.debug(
                "API key auth disabled in development — no ENGINEERING_SERVICE_API_KEY set"
            )
            return ""
        # Should never reach here (startup raises RuntimeError), but just in case:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key not configured. Set ENGINEERING_SERVICE_API_KEY.",
        )

    # JWT bypass: if a VALID Bearer token is present, skip the API key check.
    # SECURITY AUDIT 2026-07-25 — Fix S-09: Now checks token type, expiry, and blacklist.
    # Previously only validated JWT signature — now also verifies:
    # 1. Token type must be 'access' (not 'refresh')
    # 2. Token is not expired
    # 3. Token JTI is not in the blacklist (revoked via logout)
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = _extract_bearer_token(auth_header)
        try:
            from api.auth import _is_token_blacklisted  # noqa: F401, I001  # NOSONAR lazy import to avoid circular dependency

            payload = await _validate_jwt_access_token(token, require_sub=False)
            user_id = str(payload.get("sub", "")).strip()
            if user_id:
                from api.auth import User
                from api.database import async_session

                async with async_session() as db_session:
                    res = await db_session.execute(select(User).where(User.id == user_id))
                    db_user = res.scalar_one_or_none()
                    if db_user is not None and not db_user.is_active:
                        raise HTTPException(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="User account is deactivated",
                        )
            return ""
        except HTTPException as exc:
            if (
                exc.status_code == status.HTTP_401_UNAUTHORIZED
                and "deactivated" in str(exc.detail).lower()
            ):
                raise
            # Invalid/expired/revoked JWT — fall through to API key validation

    if not x_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header",
        )

    expected_key = os.getenv("ENGINEERING_SERVICE_API_KEY", API_KEY)
    if not expected_key or not hmac.compare_digest(x_api_key, expected_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    return x_api_key


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _extract_bearer_token(authorization: str) -> str:
    """Extract the token from an ``Authorization: Bearer <token>`` value.

    Raises:
        HTTPException: If the header value is malformed.
    """
    parts = authorization.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected: Bearer <token>",
        )
    return parts[1]


async def set_session_tenant_context(session: AsyncSession, tenant_id: str) -> None:
    """Set transaction-local tenant context (SET LOCAL) to prevent cross-tenant pool contamination."""
    from sqlalchemy import text

    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": tenant_id},
    )
