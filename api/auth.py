"""
api/auth.py — Authentication & user-management router.

Exposes the following endpoints under the ``/api/v1/auth`` prefix:

* ``POST /register``           — Create a new user account
* ``POST /login``              — Authenticate and receive JWT tokens
* ``POST /refresh``            — Exchange a refresh token for new access token
* ``POST /logout``             — Revoke the current session
* ``GET  /me``                 — Retrieve the authenticated user's profile
* ``PUT  /me``                 — Update the authenticated user's profile
* ``PUT  /me/password``        — Change password (requires current password)
* ``POST /forgot-password``    — Request a password-reset token
* ``POST /reset-password``     — Reset password using a valid token
* ``GET  /users``              — List all users (admin only)
* ``DELETE /users/{user_id}``  — Soft-delete a user (admin only)

Security features
-----------------
* bcrypt password hashing (14 rounds)
* JWT access + refresh token pair
* Password strength validation (8+ chars, not common, not username)
* Login rate limiting (5 attempts / 15 min)
* Opaque error messages on login failure (no user-enumeration leak)
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import logging as _logging
import os
import secrets
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from api._log_sanitize import sanitize_for_log
from api._messages import (
    MSG_PASSWORD_MIN_LENGTH,
    MSG_PASSWORD_TOO_COMMON,
    MSG_USER_NOT_FOUND,
    MSG_USER_NOT_FOUND_OR_DEACTIVATED,
)
from api.environment import is_dev_environment
from api.rate_limit import (
    get_authenticated_or_ip_key,
    get_login_rate_limit_key,
    get_remote_address_proxy_aware,
    limiter,
)

UTC = timezone.utc  # noqa: UP017
# Module-level constants
_AUTH_LOGGER_NAME = "etap.auth"
_logger = _logging.getLogger(_AUTH_LOGGER_NAME)
_MSG_RESET_TOKEN_SENT = "If the email exists, a reset token has been sent"

# Controlled Beta Registration Mode: 'INVITE_ONLY' (default) or 'PUBLIC'
REGISTRATION_MODE = os.getenv("REGISTRATION_MODE", "INVITE_ONLY").strip().upper()


def _validate_password_strength(v: str) -> str:
    """Validate password meets strength requirements.

    Enforces:
      - Minimum 8 characters
      - Maximum 128 characters (prevents bcrypt hash DoS)
      - Not a common password
      - Contains at least one digit and one letter (V-47: basic complexity)
      - No whitespace-only password
    """
    if len(v) < 8:
        raise ValueError(MSG_PASSWORD_MIN_LENGTH)
    if len(v) > 128:
        raise ValueError("Password must not exceed 128 characters")
    if v.lower() in _COMMON_PASSWORDS:
        raise ValueError(MSG_PASSWORD_TOO_COMMON)
    if not v.strip():
        raise ValueError("Password must not be whitespace-only")
    # V-47: Basic complexity — at least one letter and one digit
    has_letter = any(c.isalpha() for c in v)
    has_digit = any(c.isdigit() for c in v)
    if not (has_letter and has_digit):
        raise ValueError("Password must contain at least one letter and one digit")
    return v


try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

import bcrypt
import jwt
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, get_db
from api.dependencies import (
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
    CurrentUser,
    get_current_user_from_header,
    get_optional_current_user_from_header,
    pagination_params,
    require_role,
)
from api.rbac import Role, UserRole

# ---------------------------------------------------------------------------
# JWT configuration
# ---------------------------------------------------------------------------

ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("JWT_ACCESS_EXPIRE_MINUTES", "30"))
REFRESH_TOKEN_EXPIRE_DAYS: int = int(os.getenv("JWT_REFRESH_EXPIRE_DAYS", "7"))
RESET_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("RESET_TOKEN_EXPIRE_MINUTES", "30"))

# V-07 (Phase 2): Default tenant ID for new user registrations.
# This must match the value in migrations/versions/008_add_tenant_id_and_rls.py (fits String(36)).
_DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000000"

# ---------------------------------------------------------------------------
# Rate-limiting (Redis-backed, per username, with in-memory fallback)
# ---------------------------------------------------------------------------

import threading
from collections import OrderedDict

_LOGIN_ATTEMPTS: OrderedDict[str, list[float]] = OrderedDict()
_LOGIN_ATTEMPTS_LOCK = threading.Lock()
_MAX_LOGIN_ATTEMPTS_ENTRIES: int = 10000  # Prevent unbounded growth
_RATE_LIMIT_MAX_ATTEMPTS: int = int(os.getenv("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "5"))
_RATE_LIMIT_WINDOW_SEC: int = int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SEC", "900"))  # 15 minutes

# Number of replicas (for replica-aware rate limiting when Redis unavailable)
_REPLICA_COUNT: int = max(1, int(os.getenv("REPLICA_COUNT", "1")))

# ---------------------------------------------------------------------------
# Token blacklist (Redis-backed with in-memory fallback)
# ---------------------------------------------------------------------------

try:
    import redis.asyncio as redis_async  # type: ignore

    REDIS_AVAILABLE = True
    _RedisError: type[BaseException] = redis_async.RedisError
except ImportError:
    redis_async = None
    REDIS_AVAILABLE = False
    _RedisError = Exception

_REDIS_URL = os.getenv("REDIS_URL", "").strip()
_TOKEN_BLACKLIST_PREFIX = os.getenv("TOKEN_BLACKLIST_PREFIX", "auth:blacklist:")

# In-memory token blacklist fallback (with TTL cleanup)
_token_blacklist_memory: dict[str, float] = {}  # jti -> expiry timestamp
_token_blacklist_lock = threading.RLock()

# Redis async client singleton. NOTE: this client binds to the event loop
# that is current when first created. In tests with TestClient, each test
# gets a new event loop — so the singleton from a previous test becomes
# stale and raises 'RuntimeError: Event loop is closed' on the next use.
# The client fixture in tests/conftest.py resets this to None before each
# test to force a fresh client on the new event loop. As defense-in-depth,
# _get_redis_client also detects a loop change at call time and recreates.
_redis_client: Any = None
_redis_client_loop: Any = None


def _get_redis_client() -> Any:
    """Return the shared async Redis client, or None if Redis is unavailable."""
    if os.getenv("ENGINEERING_SERVICE_CACHE_DISABLED", "").lower() in ("true", "1", "yes"):
        return None
    redis_url = os.getenv("REDIS_URL", "").strip()
    if (
        not redis_url
        or not REDIS_AVAILABLE
        or redis_async is None
        or not redis_url.startswith(("redis://", "rediss://"))
    ):
        return None
    global _redis_client, _redis_client_loop
    try:
        current_loop: Any = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None  # called outside an async context — keep prior behavior
    if (
        _redis_client is not None
        and current_loop is not None
        and _redis_client_loop is not current_loop
    ):
        _logger.debug("Redis client bound to a different event loop — recreating")
        _redis_client = None
    if _redis_client is None:
        _redis_client = redis_async.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )
        _redis_client_loop = current_loop
    return _redis_client


def _cleanup_expired_blacklist() -> None:
    """Remove expired entries from in-memory token blacklist."""
    now = time.time()
    with _token_blacklist_lock:
        expired = [jti for jti, exp in _token_blacklist_memory.items() if exp < now]
        for jti in expired:
            del _token_blacklist_memory[jti]


async def _blacklist_token(
    jti: str,
    ttl_seconds: Optional[int] = None,
    session: Optional[AsyncSession] = None,
) -> None:
    """Blacklist a token JTI using Redis (with TTL), with in-memory and database persistence fallback.

    Enforces confirmed durable persistence in the database before reporting success.
    Duplicate JTIs are handled idempotently via safe conflict handling.
    """
    expiry = time.time() + (
        ttl_seconds if ttl_seconds and ttl_seconds > 0 else REFRESH_TOKEN_EXPIRE_DAYS * 86400
    )
    with _token_blacklist_lock:
        _cleanup_expired_blacklist()
        _token_blacklist_memory[jti] = expiry

    r = _get_redis_client()
    if r is not None:
        key = f"{_TOKEN_BLACKLIST_PREFIX}{jti}"
        try:
            if ttl_seconds and ttl_seconds > 0:
                await r.set(key, "1", ex=ttl_seconds)
            else:
                await r.set(key, "1")
        except (OSError, _RedisError):
            _logger.warning("Redis unavailable for token blacklist, using in-memory fallback")

    # Durable persistence in database so blacklisted tokens survive restarts
    from sqlalchemy.exc import IntegrityError

    exp_dt = datetime.fromtimestamp(expiry, tz=UTC)
    rec = RevokedToken(jti=jti, expires_at=exp_dt)
    if session is not None:
        try:
            session.add(rec)
            await session.commit()
        except IntegrityError:
            # Safe idempotent handling: JTI already persisted in DB
            await session.rollback()
        except Exception as exc:
            await session.rollback()
            _logger.error("Database token blacklist persistence failed: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Token revocation could not be persisted safely.",
            ) from exc
    else:
        try:
            from api.database import async_session

            async with async_session() as s:
                try:
                    s.add(rec)
                    await s.commit()
                except IntegrityError:
                    # Safe idempotent handling: JTI already persisted in DB
                    await s.rollback()
                except Exception as exc:
                    await s.rollback()
                    _logger.error("Database token blacklist persistence failed: %s", exc)
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Token revocation could not be persisted safely.",
                    ) from exc
        except HTTPException:
            raise
        except Exception as exc:
            _logger.error("Database session creation failed for token blacklist: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Token revocation could not be persisted safely.",
            ) from exc


async def _is_token_blacklisted(jti: str, session: Optional[AsyncSession] = None) -> bool:
    """Check if token JTI is blacklisted in Redis, in-memory, or persistent database.

    Fail-closed: database unavailability during persistent check is not interpreted as proof that a token is valid.
    """
    r = _get_redis_client()
    if r is not None:
        key = f"{_TOKEN_BLACKLIST_PREFIX}{jti}"
        try:
            val = await r.get(key)
            if val is not None:
                return True
        except (OSError, _RedisError):
            pass

    # In-memory fallback check
    _cleanup_expired_blacklist()
    with _token_blacklist_lock:
        expiry = _token_blacklist_memory.get(jti)
        if expiry is not None and expiry > time.time():
            return True

    # Database check fallback for restart safety
    now = datetime.now(UTC)
    if session is not None:
        try:
            res = await session.execute(
                select(RevokedToken).where(
                    RevokedToken.jti == jti,
                    RevokedToken.expires_at > now,
                )
            )
            if res.scalar_one_or_none() is not None:
                with _token_blacklist_lock:
                    _token_blacklist_memory[jti] = time.time() + 3600
                return True
        except Exception as exc:
            _logger.warning("Database unavailable during token blacklist check: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication verification service temporarily unavailable",
            ) from exc
    else:
        try:
            from api.database import async_session

            async with async_session() as s:
                res = await s.execute(
                    select(RevokedToken).where(
                        RevokedToken.jti == jti,
                        RevokedToken.expires_at > now,
                    )
                )
                if res.scalar_one_or_none() is not None:
                    with _token_blacklist_lock:
                        _token_blacklist_memory[jti] = time.time() + 3600
                    return True
        except Exception as exc:
            _logger.warning("Database unavailable during token blacklist check: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication verification service temporarily unavailable",
            ) from exc

    return False


async def _load_revoked_tokens(session: AsyncSession) -> int:
    """Load unexpired revoked tokens from database into in-memory blacklist at startup."""
    try:
        now = datetime.now(UTC)
        stmt = select(RevokedToken).where(RevokedToken.expires_at > now)
        res = await session.execute(stmt)
        records = res.scalars().all()
        count = 0
        with _token_blacklist_lock:
            for rec in records:
                exp_ts = rec.expires_at.timestamp() if rec.expires_at.tzinfo else rec.expires_at.replace(tzinfo=UTC).timestamp()
                _token_blacklist_memory[rec.jti] = exp_ts
                count += 1
        _logger.info("Loaded %d revoked token(s) from persistent storage.", count)
        return count
    except Exception as exc:
        _logger.warning("Could not load revoked tokens from database: %s", exc)
        return 0


def _is_token_blacklisted_sync(jti: str) -> bool:
    """Synchronous check if token JTI is in in-memory blacklist.

    Checks the in-memory blacklist with thread-safety and cleanup.
    Note: for async endpoints with Redis configured, use `_is_token_blacklisted(jti)`.
    """
    _cleanup_expired_blacklist()
    with _token_blacklist_lock:
        expiry = _token_blacklist_memory.get(jti)
        if expiry is not None and expiry > time.time():
            return True
    return False


# ---------------------------------------------------------------------------
# Host Header Poisoning Protection (Fix 20)
# ---------------------------------------------------------------------------

_ALLOWED_EMAIL_APP_DOMAINS: set[str] = {
    "localhost",
    "127.0.0.1",
    "testserver",
    "etap-ai-work.vercel.app",
    "etap.vercel.app",
    "ahmedetap.com",
    "etap.com",
    "hf.space",
    "huggingface.co",
}


def validate_email_app_url(raw_url: str | None = None) -> str:
    """Validate EMAIL_APP_URL against trusted domains to prevent host header poisoning (Fix 20).

    Raises:
        RuntimeError: If scheme is invalid or hostname is not in the allowlist.
    """
    url = (raw_url or os.getenv("EMAIL_APP_URL", "http://localhost:3000")).strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError(f"Invalid EMAIL_APP_URL scheme or netloc: '{url}'")

    hostname = (parsed.hostname or "").lower()

    # Extra allowed domains from environment (comma-separated)
    env_allowed = os.getenv("ALLOWED_APP_URL_DOMAINS", "")
    allowed_domains = set(_ALLOWED_EMAIL_APP_DOMAINS)
    if env_allowed:
        allowed_domains.update(d.strip().lower() for d in env_allowed.split(",") if d.strip())

    # Hostname matching
    is_allowed = False
    if hostname in allowed_domains:
        is_allowed = True
    elif hostname.endswith(".localhost") or hostname.endswith(".vercel.app") or hostname.endswith(".hf.space"):
        is_allowed = True
    else:
        for domain in allowed_domains:
            if hostname == domain or hostname.endswith(f".{domain}"):
                is_allowed = True
                break

    if not is_allowed:
        raise RuntimeError(
            f"EMAIL_APP_URL host '{hostname}' is not in the allowlist. "
            "Host header poisoning / untrusted domain rejected."
        )

    return url.rstrip("/")

# Common-password blocklist (small sample — extend as needed)
# ---------------------------------------------------------------------------

_COMMON_PASSWORDS: set[str] = {
    # Top 50 most common passwords (2024)
    "password",
    "12345678",
    "qwerty12",
    "abc12345",
    "password1",
    "iloveyou",
    "admin123",
    "welcome1",
    "123456789",
    "password123",
    "Passw0rd",
    "monkey12",
    "dragon12",
    "sunshine1",
    "princess1",
    "football1",
    "shadow12",
    "master12",
    "login123",
    "hello123",
    "123456",
    "1234567890",
    "1234567",
    "12345678910",
    "qwerty123",
    "letmein",
    "11111111",
    "00000000",
    "trustno1",
    "passw0rd",
    "password!",
    "qwerty12345",
    "changeme",
    "Password1",
    "password12",
    "Password123",
    "letmein123",
    "welcome123",
    "admin2025",
    "admin2024",
    "test1234",
    "test12345",
    "demo1234",
    "default1",
    "temp1234",
    "secret123",
    "pass12345",
    "P@ssw0rd",
    "P@ssword1",
    "Password!23",
    # Application-specific
    "etap12345",
    "etapadmin",
    "ahmedetap",
    "power123",
    "engineer1",
    "etap1234",
    "etap2025",
    "etap2024",
    "ahmed123",
    "elbaz123",
}


# ---------------------------------------------------------------------------
# SQLAlchemy ORM model
# ---------------------------------------------------------------------------

# Type aliases for FastAPI dependencies (SonarCloud S8410: use Annotated)
DbDep = Annotated[AsyncSession, Depends(get_db)]
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user_from_header)]


class User(Base):
    """Persisted user account."""

    __tablename__ = "users"

    __table_args__ = (
        # Composite index for login queries (username + password_hash)
        # and for reset-password flow (reset_token + expires)
        Index("ix_users_username_password", "username", "password_hash"),
        Index("ix_users_reset_token", "reset_token", "reset_token_expires"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="engineer")
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
    last_login: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    account_status: Mapped[str] = mapped_column(
        String(32),
        default="active",
        index=True,
        nullable=False,
        server_default="active",
    )
    reset_token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reset_token_expires: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    # Fix 15: Persist TOTP secret in DB so it survives across stateless API requests.
    # Previously TOTPProvider stored secrets in-memory per-instance which meant every
    # request got an empty store and verification always failed.
    totp_secret: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # SECURITY (audit 2026-12 HIGH): set when the password changes or is reset
    # — refresh tokens issued BEFORE this instant are rejected. Closes the
    # attacker-persistence window where stolen refresh tokens survived a
    # password change/reset for up to 7 days.
    tokens_revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class RevokedToken(Base):
    """Persisted revoked JWT token identifiers (JTIs) for durable restart safety."""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )


class Invitation(Base):
    """Server-side beta customer invitation record."""

    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="engineer", nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # set by the administrator who cancels the invitation; the record is kept (audit)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# Pydantic v2 schemas
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    """Payload for ``POST /register``."""

    model_config = ConfigDict(strict=False)

    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    # Controlled Beta Invitation Token: required when REGISTRATION_MODE == "INVITE_ONLY"
    invite_token: Optional[str] = None
    # SECURITY AUDIT 2026-07-25 — Fix S-02: role field removed from registration.
    # Previously allowed self-assigned "admin" role → privilege escalation.
    # New users always get "viewer" or "engineer" role assigned strictly via trusted server invite.

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, v: str, info) -> str:
        """Enforce password policy: length, not common, not same as username.

        F-a44d7c742a: reuse the shared validator so registration enforces the
        same V-47 complexity (letter+digit) and whitespace-only rules that the
        password change/reset paths enforce.
        """
        v = _validate_password_strength(v)
        # Check if password contains the username (if available in validation context)
        if info.data and "username" in info.data and info.data["username"].lower() in v.lower():
            raise ValueError("Password must not contain the username")
        return v


class InviteCreateRequest(BaseModel):
    """Payload for admin invite creation."""

    model_config = ConfigDict(strict=False)

    email: EmailStr
    role: str = Field(default="engineer", pattern=r"^(engineer|viewer)$")
    company_name: Optional[str] = None
    tenant_id: Optional[str] = None


class InviteResponse(BaseModel):
    """Public invite representation (plaintext tokens are never exposed in listings)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    token_preview: str = ""
    email: str
    tenant_id: str
    role: str
    expires_at: datetime
    created_at: datetime
    used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    @model_validator(mode="before")
    @classmethod
    def _populate_preview(cls, data: Any) -> Any:
        if hasattr(data, "token_hash"):
            th = str(data.token_hash or "")
            return {
                "id": str(data.id),
                "token_preview": f"{th[:8]}..." if th else "",
                "email": data.email,
                "tenant_id": str(data.tenant_id),
                "role": data.role,
                "expires_at": data.expires_at,
                "created_at": data.created_at,
                "used_at": data.used_at,
                "revoked_at": data.revoked_at,
            }
        if isinstance(data, dict):
            th = str(data.get("token_hash", ""))
            if th and not data.get("token_preview"):
                d = dict(data)
                d["token_preview"] = f"{th[:8]}..."
                return d
        return data


class InviteCreateResponse(InviteResponse):
    """One-time creation response containing plaintext invitation token and link."""

    token: str
    invite_url: str


class ProvisionCustomerRequest(BaseModel):
    """Payload for admin-provisioned customer accounts."""

    model_config = ConfigDict(strict=False)

    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    company_name: str = Field(min_length=1, max_length=255)
    role: str = Field(default="engineer", pattern=r"^(engineer|viewer)$")

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, v: str) -> str:
        """F-a44d7c742a: provisioning must enforce the same shared password
        policy (length, common-password, whitespace, letter+digit) as the
        change/reset paths — accounts must not be created with passwords that
        a later change would reject."""
        return _validate_password_strength(v)


class LoginRequest(BaseModel):
    """Payload for ``POST /login``.

    SECURITY AUDIT 2026-08-02 (F-06 fix):
    Added optional `mfa_code` field. When the user has MFA enabled, the
    login endpoint returns HTTP 200 with `mfa_required: true` and a short-
    lived `mfa_challenge_token` instead of access+refresh JWTs. The client
    must resubmit login with the same credentials plus `mfa_code` populated;
    the challenge token proves the password was already verified so the
    second leg doesn't re-hash bcrypt.

    The challenge token is a signed JWT with `type: "mfa_challenge"`,
    lifetime 5 minutes, and bound to the user_id. It is NOT a session
    token — it can only be used to complete the MFA leg of login.
    """

    model_config = ConfigDict(strict=False)

    @model_validator(mode="before")
    @classmethod
    def _accept_email_as_username(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("username") and data.get("email"):
                data = dict(data)
                data["username"] = data["email"]
        return data

    username: str
    # password is required for leg-1 (normal login) but optional for leg-2
    # (MFA completion), where mfa_challenge_token proves password was already
    # verified.  A model validator below ensures at least one is present.
    password: Optional[str] = None
    mfa_code: Optional[str] = None
    mfa_challenge_token: Optional[str] = None

    @model_validator(mode="after")
    def _require_password_or_challenge_token(self) -> LoginRequest:
        """Enforce: leg-1 needs password; leg-2 can omit password if challenge token present."""
        if not self.password and not self.mfa_challenge_token:
            raise ValueError("Either 'password' or 'mfa_challenge_token' is required.")
        return self


class LoginResponse(BaseModel):
    """Response for ``POST /login``.

    On successful password auth WITHOUT MFA enabled, returns access+refresh.
    On successful password auth WITH MFA enabled and no `mfa_code`, returns
    `mfa_required: true` + `mfa_challenge_token`.
    On successful MFA verification, returns access+refresh.
    """

    model_config = ConfigDict(strict=False)

    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    expires_in: Optional[int] = None
    mfa_required: bool = False
    mfa_challenge_token: Optional[str] = None


class TokenResponse(BaseModel):
    """JWT token pair returned on login / refresh."""

    model_config = ConfigDict(from_attributes=True)

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds until access token expires


class RefreshRequest(BaseModel):
    """Payload for ``POST /refresh`` and ``POST /logout``."""

    model_config = ConfigDict(strict=False)

    refresh_token: Optional[str] = None
    mfa_challenge_token: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    """Payload for ``PUT /me/password``."""

    model_config = ConfigDict(strict=False)

    current_password: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        """Validate password meets strength requirements."""
        return _validate_password_strength(v)


class ForgotPasswordRequest(BaseModel):
    """Payload for ``POST /forgot-password``."""

    model_config = ConfigDict(strict=False)

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Payload for ``POST /reset-password``."""

    model_config = ConfigDict(strict=False)

    token: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        """Validate the new password meets strength requirements."""
        return _validate_password_strength(v)


class UpdateProfileRequest(BaseModel):
    """Payload for ``PUT /me``.

    V-7 FIX: When disabling MFA, the user must provide either their current
    password or a valid TOTP code. This prevents an attacker who steals a
    session token from completely disabling MFA protection.
    """

    model_config = ConfigDict(strict=False)

    email: Optional[EmailStr] = None
    mfa_enabled: Optional[bool] = None
    # V-7: Required when mfa_enabled is set to False
    current_password: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Current password (required when disabling MFA)",
    )
    mfa_code: Optional[str] = Field(
        default=None,
        min_length=4,
        max_length=20,
        description="TOTP code (required when disabling MFA if no password provided)",
    )


class UserResponse(BaseModel):
    """Public user representation returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str
    role: str
    mfa_enabled: bool
    is_active: bool
    account_status: str = "active"
    message: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    last_login: Optional[datetime] = None
    tenant_id: Optional[str] = None


class UserListResponse(BaseModel):
    """Paginated user list response."""

    model_config = ConfigDict(from_attributes=True)

    users: list[UserResponse]
    total: int
    page: int
    page_size: int


class UserReviewRequest(BaseModel):
    """Admin review decision for a pending user registration."""

    action: str = Field(pattern="^(approve|reject)$")
    role: Optional[str] = Field(default="viewer", pattern="^(viewer|engineer)$")
    reason: Optional[str] = Field(default=None, max_length=500)


class UserRoleChangeRequest(BaseModel):
    """Admin change of a user's platform role (owner round 2027-01-01, item 1)."""

    role: str = Field(pattern="^(viewer|engineer|admin)$")
    reason: Optional[str] = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


# ---------------------------------------------------------------------------
# V-1 FIX: CSRF Protection — Origin header validation
# ---------------------------------------------------------------------------
# Validates that state-changing requests (POST, PUT, DELETE) originate from
# the same application. This prevents cross-origin form submissions and
# CSRF attacks where an attacker crafts a page that submits requests to
# our API using the victim's browser credentials.
#
# For JWT-based APIs, the primary CSRF vector is cross-origin requests that
# include credentials (cookies). If the app uses cookies for auth, this is
# critical. Even with Bearer tokens, this provides defense-in-depth.

_ALLOWED_ORIGINS: set[str] = {
    origin.strip() for origin in os.getenv("CSRF_ALLOWED_ORIGINS", "").split(",") if origin.strip()
}


def _validate_csrf_origin(request: Request) -> None:
    """V-1: Validate Origin header on state-changing requests.

    For POST/PUT/DELETE requests, checks that the Origin header
    matches the allowed origins. If no CSRF_ALLOWED_ORIGINS is
    configured, allows requests from the same Host (same-origin).
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    origin = request.headers.get("origin", "")
    host = request.headers.get("host", "")

    # If no Origin header (e.g., API clients, mobile apps), check for
    # custom header presence as CSRF mitigation (X-Requested-With)
    if not origin:
        # API clients should send X-Requested-With or Authorization header
        # This is the "custom header" CSRF mitigation strategy
        if request.headers.get("x-requested-with") or request.headers.get("authorization"):
            return
        # No origin and no custom header — potentially suspicious but
        # don't block to maintain backward compatibility with simple clients
        _logger.debug("csrf_check_no_origin method=%s path=%s", request.method, request.url.path)
        return

    # If CSRF_ALLOWED_ORIGINS is configured, check against it
    if _ALLOWED_ORIGINS:
        if origin not in _ALLOWED_ORIGINS:
            _logger.warning("csrf_blocked origin=%s host=%s", origin, host)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-origin request blocked",
            )
    else:
        # Default: same-origin check — Origin must match Host
        # e.g., Origin: https://example.com matches Host: example.com
        try:
            from urllib.parse import urlparse

            parsed = urlparse(origin)
            origin_host = parsed.hostname
            if origin_host and host:
                # Extract host without port
                host_only = host.split(":")[0]
                if origin_host != host_only:
                    _logger.warning("csrf_blocked origin=%s host=%s", origin, host)
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Cross-origin request blocked",
                    )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_utc(dt: datetime) -> datetime:
    """Return *dt* as a UTC-aware datetime.

    SQLite stores datetimes as strings without timezone information.
    When SQLAlchemy reads them back, they arrive as naive datetimes.
    This helper ensures they are treated as UTC so that comparisons
    with ``datetime.now(timezone.utc)`` never fail.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _hash_password(password: str) -> str:
    """Hash *password* with bcrypt (14 rounds)."""
    salt = bcrypt.gensalt(rounds=14)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def _verify_password(plain: str, hashed: str) -> bool:
    """Return ``True`` if *plain* matches *hashed*."""
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


@functools.lru_cache(maxsize=1)
def _get_dummy_bcrypt_hash() -> str:
    """Return a process-cached runtime 14-round bcrypt hash for constant-cost timing."""
    return _hash_password(secrets.token_urlsafe(32))



def _create_access_token(user_id: str, role: str, tenant_id: str = "") -> str:
    """Create a short-lived JWT access token.

    V-07 (Phase 2): Added ``tenant_id`` to the JWT payload so that
    the TenantMiddleware can extract it from the token (not from
    the untrusted X-Tenant-ID header) and set the PostgreSQL RLS
    session variable.
    """
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "role": role,
        "tenant_id": tenant_id,
        "type": "access",
        "jti": str(uuid.uuid4()),  # V-60 FIX: Add jti for individual token revocation
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def _create_refresh_token(user_id: str) -> str:
    """Create a longer-lived JWT refresh token."""
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "type": "refresh",
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


# SECURITY AUDIT 2026-08-02 (F-06 fix):
# MFA challenge token — short-lived (5 min) JWT issued after password
# verification when the user has MFA enabled. The client must present
# this token + a valid TOTP code in the second leg of login to receive
# access+refresh tokens. The token is NOT a session token: it can only
# be used to complete the MFA leg, and only for the user_id it was
# issued to.
_MFA_CHALLENGE_EXPIRE_MINUTES: int = int(os.getenv("MFA_CHALLENGE_EXPIRE_MINUTES", "5"))


def _create_mfa_challenge_token(user_id: str) -> str:
    """Create a short-lived JWT authorising the bearer to complete MFA login."""
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "type": "mfa_challenge",
        "jti": str(
            uuid.uuid4()
        ),  # HIGH-4 FIX: Add unique jti so challenge tokens can be blacklisted
        "iat": now,
        "exp": now + timedelta(minutes=_MFA_CHALLENGE_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def _verify_mfa_challenge_token(token: str) -> Optional[str]:
    """Verify an MFA challenge token. Returns user_id or None.

    NOTE: this checks only the process-local blacklist for speed. The shared
    (Redis/DB-backed) single-use check is performed by
    ``_is_mfa_challenge_token_blacklisted`` in the login path (F-a3b52177af)
    so a used challenge token cannot be replayed on another replica.
    """
    from api.dependencies import _decode_jwt

    try:
        payload = _decode_jwt(token)
    except jwt.InvalidTokenError:
        return None
    if payload.get("type") != "mfa_challenge":
        return None
    jti = payload.get("jti")
    if jti:
        # HIGH-4 FIX: check blacklist
        with _token_blacklist_lock:
            if _token_blacklist_memory.get(jti, 0) > time.time():
                return None
    user_id = payload.get("sub")
    if not user_id or not str(user_id).strip():
        return None
    return str(user_id).strip()


async def _is_mfa_challenge_token_blacklisted(
    token: str, db: Optional[AsyncSession] = None
) -> bool:
    """Return True when the challenge token's jti is in the SHARED blacklist.

    F-a3b52177af: ``_verify_mfa_challenge_token`` consults only the process-
    local in-memory blacklist, so a consumed challenge token could be replayed
    against a different replica (or after a restart). This helper consults the
    shared Redis/DB-backed blacklist (``_is_token_blacklisted``) so the
    single-use property spans replicas. Fail-closed: shared-store
    unavailability raises 503 (same contract as access-token verification).
    """
    from api.dependencies import _decode_jwt

    try:
        payload = _decode_jwt(token)
    except jwt.InvalidTokenError:
        return False
    jti = payload.get("jti")
    if not jti:
        return False
    return await _is_token_blacklisted(str(jti), db)


async def _check_rate_limit(username: str) -> None:
    """Raise 429 if *username* has exceeded the login attempt threshold.

    Uses Redis when available (distributed rate limiting across replicas).
    Falls back to in-memory store with replica-aware limits.
    """
    r = _get_redis_client()
    if r is not None:
        key = f"auth:ratelimit:{username}"
        try:
            current = await r.incr(key)
            if current == 1:
                await r.expire(key, _RATE_LIMIT_WINDOW_SEC)
            if current > _RATE_LIMIT_MAX_ATTEMPTS:
                from api._rate_limit import rate_limit_http_exception

                raise rate_limit_http_exception(
                    detail="Too many login attempts. Please try again later.",
                    retry_after=_RATE_LIMIT_WINDOW_SEC,
                )
            return
        except (OSError, _RedisError):
            # Redis is configured but unreachable — fall through to
            # in-memory rate limiting so login still works.
            _logger.warning("Redis unavailable for rate limiting, using in-memory fallback")

    from api._rate_limit import RateLimiter, rate_limit_http_exception

    effective_limit = max(1, _RATE_LIMIT_MAX_ATTEMPTS // _REPLICA_COUNT)
    if (
        not hasattr(_check_rate_limit, "_limiter")
        or _check_rate_limit._limiter.max_requests != effective_limit
    ):
        _check_rate_limit._limiter = RateLimiter(
            max_requests=effective_limit,
            window_seconds=_RATE_LIMIT_WINDOW_SEC,
        )

    if not _check_rate_limit._limiter.is_allowed(username):
        raise rate_limit_http_exception(
            detail="Too many login attempts. Please try again later.",
            retry_after=_RATE_LIMIT_WINDOW_SEC,
        )


# ---------------------------------------------------------------------------
# Forgot-password per-email rate limit
# ---------------------------------------------------------------------------
#
# SECURITY AUDIT 2026-07-29 (self-critique pass, HB-04):
# Forgot-password had no per-email rate limit. An attacker could spam a
# victim's inbox with reset emails and trigger Resend SMTP throttling.
# This limit is enforced per-normalised-email (lowercase) so case-variants
# share a bucket. We use the same Redis backend (when available) with
# in-memory fallback, mirroring _check_rate_limit. The limit is generous
# (3 per 5 minutes) so legitimate retries after a missed email still work,
# without imposing a hostile 1-hour lockout on legitimate users behind shared IPs (P1-1).

_FORGOT_PASSWORD_RATE_LIMIT_MAX: int = int(
    os.getenv("FORGOT_PASSWORD_RATE_LIMIT_MAX", "3")
)
_FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC: int = int(
    os.getenv("FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC", "300")
)  # 5 minutes
_forgot_password_attempts: OrderedDict[str, list[float]] = OrderedDict()
_forgot_password_lock = threading.Lock()
_FORGOT_PASSWORD_MAX_ENTRIES: int = int(
    os.getenv("FORGOT_PASSWORD_MAX_ENTRIES", "1000")
)  # bounded to prevent memory growth


async def _check_forgot_password_rate_limit(email: str) -> None:
    """Raise 429 if *email* has exceeded the forgot-password threshold.

    Uses Redis when available (distributed across replicas). Falls back to
    an in-memory OrderedDict with FIFO eviction when Redis is unreachable.
    """
    r = _get_redis_client()
    if r is not None:
        key = f"auth:forgot-rate:{email}"
        try:
            current = await r.incr(key)
            if current == 1:
                await r.expire(key, _FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC)
            if current > _FORGOT_PASSWORD_RATE_LIMIT_MAX:
                from api._rate_limit import rate_limit_http_exception

                raise rate_limit_http_exception(
                    detail="Too many password-reset requests for this email. Please try again later.",
                    retry_after=_FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC,
                )
            return
        except (OSError, _RedisError):
            # Redis configured but unreachable — fall through to in-memory.
            # (We only enter this branch when REDIS_AVAILABLE is True and
            # _REDIS_URL is set, so redis_async.RedisError is a valid class.)
            _logger.warning(
                "Redis unavailable for forgot-password rate limit, using in-memory fallback"
            )

    # In-memory fallback (FIFO eviction).
    now = time.monotonic()
    with _forgot_password_lock:
        while len(_forgot_password_attempts) > _FORGOT_PASSWORD_MAX_ENTRIES:
            _forgot_password_attempts.popitem(last=False)

        attempts = _forgot_password_attempts.get(email, [])
        attempts = [t for t in attempts if now - t < _FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC]
        if len(attempts) >= _FORGOT_PASSWORD_RATE_LIMIT_MAX:
            _forgot_password_attempts[email] = attempts
            from api._rate_limit import rate_limit_http_exception

            raise rate_limit_http_exception(
                detail="Too many password-reset requests for this email. Please try again later.",
                retry_after=_FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC,
            )
        attempts.append(now)
        _forgot_password_attempts[email] = attempts


def _record_failed_attempt(username: str) -> None:
    """Record a failed login attempt for rate-limiting (in-memory fallback).

    When Redis is active, the counter is managed by INCR/EXPIRE in _check_rate_limit,
    so this function only records for the in-memory fallback path.

    SECURITY AUDIT 2026-07-29 (self-critique pass, NEW DISCOVERY):
    Previous version did NOT acquire `_LOGIN_ATTEMPTS_LOCK` while mutating
    the shared `_LOGIN_ATTEMPTS` dict. Under concurrent failed logins (e.g.
    distributed brute force, or load-test harness), two threads could
    `setdefault(..., [])` simultaneously, both observe an empty list, both
    `.append(now)`, and one append would be lost — silently UNDER-counting
    attempts and letting attackers exceed the rate limit. Fix: hold the
    lock for the entire read-modify-write.
    """
    now = time.monotonic()
    with _LOGIN_ATTEMPTS_LOCK:
        # F-610b3df036: enforce the declared _MAX_LOGIN_ATTEMPTS_ENTRIES bound
        # (evict oldest entries FIFO) and drop entries older than the rate-limit
        # window so the store cannot grow without bound under failed-login
        # traffic — mirroring the bounded sibling stores (_ip_attempts,
        # _forgot_password_attempts).
        while len(_LOGIN_ATTEMPTS) > _MAX_LOGIN_ATTEMPTS_ENTRIES:
            _LOGIN_ATTEMPTS.popitem(last=False)
        attempts = _LOGIN_ATTEMPTS.get(username, [])
        attempts = [t for t in attempts if now - t < _RATE_LIMIT_WINDOW_SEC]
        attempts.append(now)
        _LOGIN_ATTEMPTS[username] = attempts


# SECURITY AUDIT 2026-08-02 (F-10, F-11 fix):
# F-10: Previous rate limit was per-username only. An attacker rotating
#   usernames (or trying a fixed password against many usernames — credential
#   stuffing) bypassed the limit entirely. Add a per-IP rate limit so that
#   a single source IP cannot exceed (10 * REPLICA_COUNT) attempts / 15 min
#   regardless of how many usernames it tries.
# F-11: On a successful login, the per-username rate-limit counter was NOT
#   reset. A user who failed 4 times then succeeded, then failed once more
#   within 15 minutes, was locked out. Reset the counter on success.
_IP_RATE_LIMIT_MAX_ATTEMPTS: int = int(os.getenv("LOGIN_IP_RATE_LIMIT_MAX", "50"))
_IP_RATE_LIMIT_WINDOW_SEC: int = int(os.getenv("LOGIN_IP_RATE_LIMIT_WINDOW_SEC", "900"))
_ip_attempts: OrderedDict[str, list[float]] = OrderedDict()
_ip_attempts_lock = threading.Lock()
_IP_MAX_ENTRIES: int = 10000


def _client_ip(request: Request) -> str:
    """Extract the client IP, honouring X-Forwarded-For when behind a trusted proxy.

    SECURITY: X-Forwarded-For is only honoured if TRUSTED_PROXY_HOPS env var
    is set (default 0 = don't trust any proxy header). Setting this to the
    number of reverse proxies in front of the API (e.g. 1 for Vercel→HF,
    2 for Cloudflare→Vercel→HF) allows the rate limit to see the real
    client IP. Without it, all requests appear to come from the proxy's IP
    and the per-IP limit becomes a per-proxy limit (useless).
    """
    trusted_hops = int(os.getenv("TRUSTED_PROXY_HOPS", "0"))
    if trusted_hops > 0:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if len(parts) >= trusted_hops:
                # The client IP is the (len - trusted_hops)-th from the right
                return parts[-trusted_hops]
            return parts[0] if parts else ""
    # Fallback to the connection peer
    return request.client.host if request.client else "unknown"


async def _check_ip_rate_limit(ip: str) -> None:
    """Raise 429 if a single IP has exceeded the login attempt threshold.

    This is IN ADDITION to the per-username limit — both must pass for
    login to proceed. Uses Redis when available, in-memory fallback otherwise.
    """
    r = _get_redis_client()
    if r is not None:
        key = f"auth:ratelimit:ip:{ip}"
        try:
            current = await r.incr(key)
            if current == 1:
                await r.expire(key, _IP_RATE_LIMIT_WINDOW_SEC)
            if current > _IP_RATE_LIMIT_MAX_ATTEMPTS:
                from api._rate_limit import rate_limit_http_exception

                raise rate_limit_http_exception(
                    detail="Too many login attempts from this IP. Please try again later.",
                    retry_after=_IP_RATE_LIMIT_WINDOW_SEC,
                )
            return
        except (OSError, RuntimeError, _RedisError):
            # RuntimeError covers cross-event-loop staleness ("Event loop is
            # closed") that can survive the loop check above when a pooled
            # connection was created on a since-closed loop.
            _logger.warning("Redis unavailable for IP rate limit, using in-memory fallback")

    # In-memory fallback
    effective_limit = max(1, _IP_RATE_LIMIT_MAX_ATTEMPTS // _REPLICA_COUNT)
    now = time.monotonic()
    with _ip_attempts_lock:
        if len(_ip_attempts) > _IP_MAX_ENTRIES:
            remove_count = _IP_MAX_ENTRIES // 5
            for _ in range(remove_count):
                _ip_attempts.popitem(last=False)
        attempts = _ip_attempts.get(ip, [])
        attempts = [t for t in attempts if now - t < _IP_RATE_LIMIT_WINDOW_SEC]
        _ip_attempts[ip] = attempts
    if len(attempts) >= effective_limit:
        from api._rate_limit import rate_limit_http_exception

        raise rate_limit_http_exception(
            detail="Too many login attempts from this IP. Please try again later.",
            retry_after=_IP_RATE_LIMIT_WINDOW_SEC,
        )


def _record_ip_failed_attempt(ip: str) -> None:
    """Record a failed login attempt for IP-based rate limiting (in-memory fallback)."""
    now = time.monotonic()
    with _ip_attempts_lock:
        attempts = _ip_attempts.setdefault(ip, [])
        attempts.append(now)


# ---------------------------------------------------------------------------
# Step-up credential-check attempt limit (F-5e4f4ad78a)
# ---------------------------------------------------------------------------
#
# PUT /me (MFA-disable TOTP / current-password re-auth) and PUT /me/password
# verify secrets against a bearer of a stolen session token. Without an
# attempt limit the 6-digit TOTP code and the current password can be
# brute-forced over time, defeating the V-7 re-auth control. The login
# endpoints have 5/15min per username via _check_rate_limit; these handlers
# get the same bound keyed by the authenticated user id (the attacker acts
# as the victim user, so a per-user lockout cannot be bypassed by rotating
# source IPs). Bounded store: FIFO eviction + window pruning, mirroring
# _record_failed_attempt.

_STEP_UP_CREDENTIAL_MAX_ATTEMPTS: int = int(
    os.getenv("STEP_UP_CREDENTIAL_MAX_ATTEMPTS", "5")
)
_STEP_UP_CREDENTIAL_WINDOW_SEC: int = int(
    os.getenv("STEP_UP_CREDENTIAL_WINDOW_SEC", "900")
)  # 15 minutes
_STEP_UP_CREDENTIAL_MAX_ENTRIES: int = 10000  # Prevent unbounded growth
_step_up_attempts: OrderedDict[str, list[float]] = OrderedDict()
_step_up_attempts_lock = threading.Lock()


def _check_step_up_credential_rate_limit(user_id: str) -> None:
    """Raise 429 if *user_id* has exceeded the step-up verification threshold."""
    now = time.monotonic()
    with _step_up_attempts_lock:
        while len(_step_up_attempts) > _STEP_UP_CREDENTIAL_MAX_ENTRIES:
            _step_up_attempts.popitem(last=False)
        attempts = [
            t
            for t in _step_up_attempts.get(user_id, [])
            if now - t < _STEP_UP_CREDENTIAL_WINDOW_SEC
        ]
        _step_up_attempts[user_id] = attempts
    if len(attempts) >= _STEP_UP_CREDENTIAL_MAX_ATTEMPTS:
        from api._rate_limit import rate_limit_http_exception

        raise rate_limit_http_exception(
            detail="Too many verification attempts. Please try again later.",
            retry_after=_STEP_UP_CREDENTIAL_WINDOW_SEC,
        )


def _record_step_up_credential_failed_attempt(user_id: str) -> None:
    """Record a failed step-up credential verification for *user_id*."""
    now = time.monotonic()
    with _step_up_attempts_lock:
        while len(_step_up_attempts) > _STEP_UP_CREDENTIAL_MAX_ENTRIES:
            _step_up_attempts.popitem(last=False)
        _step_up_attempts.setdefault(user_id, []).append(now)


def _reset_step_up_credential_attempts(user_id: str) -> None:
    """Clear the step-up counter after a fully successful verification."""
    with _step_up_attempts_lock:
        _step_up_attempts.pop(user_id, None)


async def _reset_rate_limit(username: str) -> None:
    """Reset the per-username rate-limit counter on successful login (F-11 fix).

    Without this, a user who fails 4 times then succeeds, then fails once
    more within 15 minutes is locked out — bad UX with no security benefit
    (the successful login proves the legitimate user regained access).
    """
    r = _get_redis_client()
    if r is not None:
        try:
            await r.delete(f"auth:ratelimit:{username}")
        except (OSError, _RedisError):
            pass
    with _LOGIN_ATTEMPTS_LOCK:
        _LOGIN_ATTEMPTS.pop(username, None)
    if hasattr(_check_rate_limit, "_limiter"):
        _check_rate_limit._limiter.reset_key(username)



# ---------------------------------------------------------------------------
# Domain Services (UserService, AuthService, MfaService)
# ---------------------------------------------------------------------------


class MfaService:
    """Service handling MFA challenge issuance and verification."""

    @staticmethod
    def issue_challenge(user_id: str) -> str:
        return _create_mfa_challenge_token(user_id)

    @staticmethod
    def verify_challenge(token: str) -> Optional[str]:
        return _verify_mfa_challenge_token(token)

    @staticmethod
    async def verify_and_issue_tokens(
        user: User,
        mfa_code: str,
        rate_limit_username: str,
        db: AsyncSession,
    ) -> LoginResponse:
        return await _verify_mfa_and_issue_tokens(user, mfa_code, rate_limit_username, db)


class AuthService:
    """Service handling credential verification and token creation."""

    @staticmethod
    def hash_password(password: str) -> str:
        return _hash_password(password)

    @staticmethod
    def verify_password(plain: str, hashed: str) -> bool:
        return _verify_password(plain, hashed)

    @staticmethod
    def create_access_token(user_id: str, role: str, tenant_id: str = "") -> str:
        return _create_access_token(user_id, role, tenant_id)

    @staticmethod
    def create_refresh_token(user_id: str) -> str:
        return _create_refresh_token(user_id)

    @staticmethod
    async def verify_credentials(
        db: AsyncSession,
        identifier: str,
        plain_password: str,
    ) -> Optional[User]:
        result = await db.execute(
            select(User).where((User.username == identifier) | (User.email == identifier))
        )
        user = result.scalar_one_or_none()
        # Constant-cost timing shield: always evaluate bcrypt checkpw with cost 14
        target_hash = (
            user.password_hash
            if user is not None and user.password_hash
            else _get_dummy_bcrypt_hash()
        )
        password_valid = _verify_password(plain_password, target_hash)
        if user is None or not password_valid:
            return None
        return user


class UserService:
    """Service handling user account lifecycle operations."""

    @staticmethod
    def _handle_create_integrity_error(
        exc: Exception,
        username: str,
        normalised_email: str,
        tenant_id: Optional[str],
    ) -> None:
        """Translate SQLAlchemy IntegrityError during user creation into an HTTPException."""
        orig = getattr(exc, "orig", None)
        sqlstate = str(getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None) or "")
        err_msg = str(exc).lower()
        orig_msg = str(orig).lower() if orig else ""

        is_fk = (
            sqlstate == "23503"
            or "foreign key" in err_msg
            or "foreign key" in orig_msg
            or "foreignkeyviolation" in err_msg
            or "foreignkeyviolation" in orig_msg
            or "fk_" in err_msg
        )
        is_tenant_fk = is_fk and ("tenant" in err_msg or "tenant" in orig_msg)

        if is_tenant_fk:
            _logger.error(
                "register_tenant_fk_error username=%s email=%s tenant_id=%s err=%s",
                username,
                normalised_email,
                tenant_id,
                exc,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Default tenant not initialized in database. System configuration error.",
            ) from exc

        if is_fk:
            _logger.error(
                "register_fk_violation username=%s email=%s err=%s",
                username,
                normalised_email,
                exc,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database foreign key constraint violation during user registration.",
            ) from exc

        _logger.info(
            "register_integrity_conflict username=%s email=%s err=%s",
            username,
            normalised_email,
            exc.__class__.__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email already registered (concurrent request). Please retry.",
        ) from exc

    @staticmethod
    async def create(
        db: AsyncSession,
        username: str,
        email: str,
        password: str,
        tenant_id: Optional[str] = _DEFAULT_TENANT_ID,
        role: str = "viewer",
        account_status: str = "active",
    ) -> User:
        from sqlalchemy.exc import IntegrityError as _SAIntegrityError

        normalised_email = email.strip().lower()

        # Check username uniqueness
        existing = await db.execute(select(User).where(User.username == username))
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Username already registered",
            )

        # Check email uniqueness (case-insensitive)
        existing = await db.execute(select(User).where(func.lower(User.email) == normalised_email))
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email already registered",
            )

        # Strict RBAC: No implicit elevation. Caller must pass explicit role.
        user = User(
            id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            username=username,
            email=normalised_email,
            password_hash=_hash_password(password),
            role=role,
            account_status=account_status,
        )
        db.add(user)
        try:
            await db.flush()
        except _SAIntegrityError as exc:
            UserService._handle_create_integrity_error(exc, username, normalised_email, tenant_id)

        # M4-B: Bind the explicit role to RBAC user_roles so require_permission()
        # works immediately for invited engineers and public viewers.
        from scripts.seed_rbac import ensure_default_role_with_permissions

        role_res = await db.execute(select(Role).where(Role.name == role))
        role_obj = role_res.scalar_one_or_none()
        if role_obj is None:
            role_obj = await ensure_default_role_with_permissions(db, role)

        existing_ur = await db.execute(
            select(UserRole).where(
                UserRole.user_id == user.id,
                UserRole.role_id == role_obj.id,
            )
        )
        if existing_ur.scalar_one_or_none() is None:
            db.add(
                UserRole(
                    id=str(uuid.uuid4()),
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    role_id=role_obj.id,
                    assigned_by="system",
                )
            )
            await db.flush()

        await db.refresh(user)
        return user


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — registration is invite-only or invalid invitation"},
        409: {"description": "Conflict — username or email already registered"},
    },
)
@limiter.limit("5/minute", key_func=get_remote_address_proxy_aware)
async def register(
    body: RegisterRequest,
    request: Request,
    db: DbDep,
) -> Any:
    """Create a new user account.

    In INVITE_ONLY mode (default): Requires a valid server-side invitation token
    bound to the recipient's email address and pre-authorized tenant.
    In PUBLIC mode: Provisions an isolated customer tenant with role 'viewer'.
    """
    # V-1: CSRF origin validation
    _validate_csrf_origin(request)

    invite_token = (body.invite_token or "").strip()
    assigned_tenant_id: Optional[str] = None
    assigned_role: str = "engineer"

    norm_email = body.email.strip().lower()
    initial_admin_email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip().lower()
    initial_admin_token = os.getenv("INITIAL_ADMIN_TOKEN", "").strip()
    is_initial_admin = bool(initial_admin_email and norm_email == initial_admin_email)

    reg_mode = os.getenv("REGISTRATION_MODE", REGISTRATION_MODE).strip().upper()
    if is_initial_admin and not invite_token:
        if not initial_admin_token:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Initial admin bootstrap is disabled: INITIAL_ADMIN_TOKEN is not configured on the server.",
            )
        req_token = request.headers.get("x-initial-admin-token", "").strip()
        if not (req_token and hmac.compare_digest(req_token, initial_admin_token)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Initial admin bootstrap requires valid X-Initial-Admin-Token header.",
            )
        existing_admin = (
            await db.execute(select(User).where(User.role == "admin").limit(1))
        ).scalar_one_or_none()
        if existing_admin is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Initial admin bootstrap is disabled: an administrator already exists.",
            )

        from api.tenants import Tenant

        tenant_slug = f"admin-{uuid.uuid4().hex[:8]}"
        admin_tenant = Tenant(
            id=str(uuid.uuid4()),
            name=f"Platform Administration ({norm_email})",
            slug=tenant_slug,
            plan="enterprise",
            max_projects=100,
            max_users=20,
        )
        db.add(admin_tenant)
        await db.flush()
        assigned_tenant_id = admin_tenant.id
        assigned_role = "admin"
    elif reg_mode == "INVITE_ONLY" and not invite_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is restricted to invited beta customers. Please provide a valid invitation token.",
        )
    elif invite_token:
        token_digest = hashlib.sha256(invite_token.encode("utf-8")).hexdigest()
        now_utc = datetime.now(UTC)

        # Atomic conditional claim: only claims if token matches, email matches, unused, unexpired
        claim_stmt = (
            update(Invitation)
            .where(
                Invitation.token_hash == token_digest,
                func.lower(Invitation.email) == norm_email,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now_utc,
            )
            .values(used_at=now_utc)
            .returning(Invitation.id, Invitation.tenant_id, Invitation.role)
        )
        claim_res = await db.execute(claim_stmt)
        claimed_row = claim_res.fetchone()
        if claimed_row is None:
            # Query non-atomically to provide clear failure reason
            chk_res = await db.execute(select(Invitation).where(Invitation.token_hash == token_digest))
            inv_chk = chk_res.scalar_one_or_none()
            if inv_chk is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid invitation token.",
                )
            if inv_chk.used_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This invitation token has already been used.",
                )
            if inv_chk.revoked_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This invitation has been revoked by an administrator.",
                )
            if _ensure_utc(inv_chk.expires_at) < now_utc:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This invitation token has expired.",
                )
            if inv_chk.email.strip().lower() != norm_email:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invitation token was issued for a different email address.",
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invitation claim failed: token cannot be consumed.",
            )

        assigned_tenant_id = claimed_row[1]
        assigned_role = claimed_row[2]
        if assigned_role not in ("engineer", "viewer"):
            assigned_role = "engineer"
    else:
        # Public registration allowed in non-invite mode.
        # P1-J (launch remediation): public signups get a DEDICATED per-user
        # tenant — the previous shared _DEFAULT_TENANT_ID assignment made every
        # unscoped user's data mutually visible (verified co-mingling defect:
        # api/projects.py effective_tenant fallback + resolve_trusted_identity).
        # Invited users and the initial admin keep their explicit assignments.
        # Compact format: "t_" + 32 hex = 34 chars — fits tenant_id varchar(36)
        # (verified CI Postgres failure: "value too long for varchar(36)").
        assigned_tenant_id = f"t_{uuid.uuid4().hex}"
        # S-02 follow-up (2026-12 readiness review): the role remains
        # fail-closed "viewer" by default. Deployments running an open beta
        # may opt into full engineering access via configuration ONLY —
        # the request body can never influence this (S-02 stays enforced).
        _public_role = os.getenv("ETAP_PUBLIC_SIGNUP_ROLE", "viewer").strip().lower()
        if _public_role not in ("engineer", "viewer"):
            _public_role = "viewer"  # fail closed on unexpected values
        assigned_role = _public_role
        # The per-user tenant needs its own row: PostgreSQL enforces
        # users.tenant_id -> tenants.id (incident 2026-12-29, registration 500).
        from api.tenants import (
            ensure_personal_tenant,  # noqa: PLC0415 — avoids a circular import at module load
        )

        await ensure_personal_tenant(db, assigned_tenant_id, f"{body.username}'s workspace")

    # Determine initial account_status based on REGISTRATION_REQUIRES_APPROVAL
    reg_requires_approval = (
        os.getenv("REGISTRATION_REQUIRES_APPROVAL", "false").strip().lower() == "true"
    )
    is_public_registration = bool(not invite_token and not is_initial_admin)
    initial_account_status = (
        "pending" if (is_public_registration and reg_requires_approval) else "active"
    )

    try:
        user = await UserService.create(
            db=db,
            username=body.username,
            email=body.email,
            password=body.password,
            tenant_id=assigned_tenant_id,
            role=assigned_role,
            account_status=initial_account_status,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    # Send welcome email via Resend (additive, best-effort, toggleable)
    if initial_account_status == "active" and os.getenv("RESEND_WELCOME_EMAIL_ENABLED", "true").lower() == "true":
        try:
            from services.email_send_log import log_email_send
            from services.email_service import send_welcome

            result = await send_welcome(
                email=user.email,
                user_name=getattr(user, "full_name", None) or user.username,
            )
            await log_email_send(
                recipient=user.email,
                subject="Welcome to AhmedETAP!",
                flow="welcome",
                success=result.success,
                message_id=result.message_id,
                error=result.error,
                status_code=result.status_code,
                elapsed_ms=result.elapsed_ms,
            )
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(_AUTH_LOGGER_NAME).warning(
                "welcome_email_failed email=%s err=%s", user.email, exc
            )

    resp_msg = (
        "Your registration is under review. You will be notified once approved."
        if initial_account_status == "pending"
        else None
    )

    return UserResponse(
        id=str(user.id),
        username=user.username,
        email=user.email,
        role=user.role,
        mfa_enabled=user.mfa_enabled,
        is_active=user.is_active,
        account_status=getattr(user, "account_status", "active"),
        message=resp_msg,
        created_at=user.created_at,
        updated_at=user.updated_at,
        last_login=user.last_login,
        tenant_id=str(user.tenant_id) if getattr(user, "tenant_id", None) else None,
    )


@router.post(
    "/invites",
    response_model=InviteCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a beta customer invitation (admin only)",
)
async def create_invite(
    body: InviteCreateRequest,
    db: DbDep,
    admin_user: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """Issue a server-validated invitation token bound to a dedicated or specified tenant."""
    from api.tenants import Tenant

    target_tenant_id = body.tenant_id
    if target_tenant_id:
        t_res = await db.execute(select(Tenant).where(Tenant.id == target_tenant_id))
        tenant = t_res.scalar_one_or_none()
        if tenant is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Tenant not found: {target_tenant_id}",
            )
    else:
        # Provision isolated tenant for this beta customer
        t_name = body.company_name or f"Beta Organization ({body.email})"
        slug_base = body.company_name.lower().replace(" ", "-") if body.company_name else "beta"
        slug_clean = "".join(c for c in slug_base if c.isalnum() or c in "-_")[:40] or "beta"
        tenant_slug = f"{slug_clean}-{uuid.uuid4().hex[:6]}"
        new_tenant = Tenant(
            id=str(uuid.uuid4()),
            name=t_name,
            slug=tenant_slug,
            plan="beta",
            max_projects=10,
            max_users=5,
        )
        db.add(new_tenant)
        await db.flush()
        target_tenant_id = new_tenant.id

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(UTC) + timedelta(days=7)
    invitation = Invitation(
        id=str(uuid.uuid4()),
        token_hash=token_hash,
        email=body.email.strip().lower(),
        tenant_id=target_tenant_id,
        role=body.role,
        created_by=str(admin_user.user_id),
        expires_at=expires_at,
    )
    db.add(invitation)
    await db.commit()
    await db.refresh(invitation)

    # Owner round 2027-01-01 (item 1): every administrative action leaves an audit line.
    _logger.info(
        "ADMIN_INVITE_CREATED admin=%s invite=%s role=%s tenant=%s email_domain=%s",
        sanitize_for_log(str(admin_user.user_id)),
        sanitize_for_log(str(invitation.id)),
        sanitize_for_log(str(invitation.role)),
        sanitize_for_log(str(target_tenant_id)),
        sanitize_for_log(invitation.email.rsplit("@", 1)[-1]),
    )

    # Construct one-time customer invitation URL using fragment transport (prevents token leakage to HTTP request line/logs)
    frontend_base = os.getenv("FRONTEND_URL", "https://etap-ai-work-staging.vercel.app").rstrip("/")
    invite_url = f"{frontend_base}/register#invite_token={raw_token}&email={urllib.parse.quote(invitation.email)}"

    # If email service is configured, attempt delivery (never claim sent if not)
    if os.getenv("RESEND_API_KEY"):
        try:
            from services.email_service import send_email

            await send_email(
                to=invitation.email,
                subject="Your AhmedETAP Beta Invitation",
                html=f"<p>You have been invited to AhmedETAP Beta.</p><p><a href='{invite_url}'>Click here to register</a></p>",
            )
        except Exception as exc:
            _logger.warning("Failed to send invitation email via provider: %s", exc)

    return InviteCreateResponse(
        id=invitation.id,
        token=raw_token,
        token_preview=f"{token_hash[:8]}...",
        invite_url=invite_url,
        email=invitation.email,
        tenant_id=invitation.tenant_id,
        role=invitation.role,
        expires_at=invitation.expires_at,
        created_at=invitation.created_at,
        used_at=invitation.used_at,
    )


@router.get(
    "/invites",
    response_model=list[InviteResponse],
    summary="List beta customer invitations (admin only)",
)
async def list_invites(
    db: DbDep,
    admin_user: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """List all invitations (admin only). Plaintext tokens are NEVER returned."""
    res = await db.execute(select(Invitation).order_by(Invitation.created_at.desc()))
    invites = res.scalars().all()
    return [InviteResponse.model_validate(inv) for inv in invites]


@router.delete(
    "/invites/{invite_id}",
    response_model=InviteResponse,
    summary="Cancel (revoke) a pending invitation (admin only)",
)
async def revoke_invite(
    invite_id: str,
    db: DbDep,
    admin_user: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """Cancel a pending invitation. The record stays (who, when); its token registers nobody."""
    res = await db.execute(select(Invitation).where(Invitation.id == invite_id))
    invitation = res.scalar_one_or_none()
    if invitation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    if invitation.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This invitation has already been used and cannot be cancelled.",
        )
    if invitation.revoked_at is None:
        invitation.revoked_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(invitation)
        _logger.info(
            "Invitation %s revoked by admin %s (role %s, domain %s)",
            sanitize_for_log(str(invitation.id)),
            sanitize_for_log(str(admin_user.user_id)),
            sanitize_for_log(str(invitation.role)),
            sanitize_for_log(invitation.email.rsplit("@", 1)[-1]),
        )
    return InviteResponse.model_validate(invitation)


@router.post(
    "/provision-customer",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Directly provision an isolated customer account (admin only)",
)
async def provision_customer(
    body: ProvisionCustomerRequest,
    db: DbDep,
    admin_user: CurrentUser = Depends(require_role("admin")),
) -> Any:
    """Provision a customer account with an isolated tenant in a single transaction."""
    from api.tenants import Tenant

    slug_base = body.company_name.lower().replace(" ", "-")
    slug_clean = "".join(c for c in slug_base if c.isalnum() or c in "-_")[:40] or "beta"
    tenant_slug = f"{slug_clean}-{uuid.uuid4().hex[:6]}"

    try:
        new_tenant = Tenant(
            id=str(uuid.uuid4()),
            name=body.company_name,
            slug=tenant_slug,
            plan="beta",
            max_projects=10,
            max_users=5,
        )
        db.add(new_tenant)
        await db.flush()

        user = await UserService.create(
            db=db,
            username=body.username,
            email=body.email,
            password=body.password,
            tenant_id=new_tenant.id,
            role=body.role,
        )
        await db.commit()
        await db.refresh(user)
    except Exception:
        await db.rollback()
        raise

    return UserResponse(
        id=str(user.id),
        username=user.username,
        email=user.email,
        role=user.role,
        mfa_enabled=user.mfa_enabled,
        is_active=user.is_active,
        created_at=user.created_at,
        updated_at=user.updated_at,
        last_login=user.last_login,
        tenant_id=str(user.tenant_id) if getattr(user, "tenant_id", None) else None,
    )


async def _verify_mfa_and_issue_tokens(
    user: User,
    mfa_code: str,
    rate_limit_username: str,
    db: AsyncSession,
) -> LoginResponse:
    try:
        from security.mfa import _totp_code
    except ImportError:
        # MFA subsystem unavailable — fail closed (no login).
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MFA subsystem unavailable",
        ) from None
    # Fix 15: Use the persisted User.totp_secret instead of in-memory TOTPProvider.
    totp_secret = getattr(user, "totp_secret", None)
    if not totp_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MFA not configured for this account",
        )
    try:
        expected = _totp_code(totp_secret)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="MFA subsystem error",
        )
    if mfa_code != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid MFA code",
        )
    return await _issue_login_tokens_response(user, rate_limit_username, db)


def _ensure_login_account_not_pending_or_rejected(
    user: User, username: str, *, log_failure: bool = False
) -> None:
    """Reject pending or rejected user accounts with consistent 403 error payloads."""
    account_status = getattr(user, "account_status", "active")
    if account_status == "pending":
        if log_failure:
            _logger.warning(
                "auth_failed_pending_account user_id=%s username=%s",
                sanitize_for_log(user.id),
                sanitize_for_log(username),
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_PENDING_APPROVAL",
                "message": "Your account is pending admin approval. Please wait for review.",
                "message_ar": "حسابك في انتظار موافقة المشرف. يرجى الانتظار.",
            },
        )
    if account_status == "rejected":
        if log_failure:
            _logger.warning(
                "auth_failed_rejected_account user_id=%s username=%s",
                sanitize_for_log(user.id),
                sanitize_for_log(username),
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_REJECTED",
                "message": "Your account registration was not approved.",
                "message_ar": "لم تتم الموافقة على تسجيل حسابك.",
            },
        )


async def _issue_login_tokens_response(
    user: User, rate_limit_username: str, db: AsyncSession
) -> LoginResponse:
    """Persist last_login, reset rate limits, and issue an access/refresh token pair."""
    user.last_login = datetime.now(UTC)
    db.add(user)
    await db.flush()
    # F-11 fix: reset rate-limit counter on successful login.
    await _reset_rate_limit(rate_limit_username)
    access_token = _create_access_token(
        str(user.id), user.role, str(user.tenant_id) if user.tenant_id else ""
    )
    refresh_token = _create_refresh_token(str(user.id))
    return LoginResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        mfa_required=False,
    )


async def _complete_mfa_challenge_login(body: LoginRequest, db: AsyncSession) -> LoginResponse:
    """Complete Leg 2 login using an MFA challenge token and TOTP code."""
    challenge_user_id = MfaService.verify_challenge(body.mfa_challenge_token)
    if challenge_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA challenge token",
        )
    # F-a3b52177af: consult the shared (Redis/DB) blacklist so a challenge
    # token consumed on one replica cannot be replayed on another. Fail-closed.
    if await _is_mfa_challenge_token_blacklisted(body.mfa_challenge_token, db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA challenge token",
        )
    # Look up the user by the challenge token's subject (NOT by
    # body.username — the token is authoritative).
    result = await db.execute(select(User).where(User.id == challenge_user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=MSG_USER_NOT_FOUND_OR_DEACTIVATED,
        )
    _ensure_login_account_not_pending_or_rejected(user, body.username, log_failure=False)
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=MSG_USER_NOT_FOUND_OR_DEACTIVATED,
        )
    login_response = await MfaService.verify_and_issue_tokens(
        user, body.mfa_code, body.username, db
    )
    try:
        from api.dependencies import _decode_jwt

        ch_payload = _decode_jwt(body.mfa_challenge_token)
        ch_jti = ch_payload.get("jti")
        if ch_jti:
            await _blacklist_token(ch_jti, ttl_seconds=_MFA_CHALLENGE_EXPIRE_MINUTES * 60)
    except Exception:
        pass
    return login_response


async def _complete_password_login(
    body: LoginRequest, ip: str, db: AsyncSession
) -> LoginResponse:
    """Complete Leg 1 password verification and enforce MFA when enabled."""
    user = await AuthService.verify_credentials(db, body.username, body.password)
    if user is None:
        _record_failed_attempt(body.username)
        _record_ip_failed_attempt(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    _ensure_login_account_not_pending_or_rejected(user, body.username, log_failure=True)

    if not user.is_active:
        _logger.warning(
            "auth_failed_inactive_account user_id=%s username=%s",
            sanitize_for_log(user.id),
            sanitize_for_log(body.username),
        )
        _record_failed_attempt(body.username)
        _record_ip_failed_attempt(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    # F-06 fix: enforce MFA if enabled.
    if user.mfa_enabled:
        if body.mfa_code:
            return await _verify_mfa_and_issue_tokens(user, body.mfa_code, body.username, db)
        return LoginResponse(
            mfa_required=True,
            mfa_challenge_token=_create_mfa_challenge_token(str(user.id)),
            token_type="bearer",
        )

    return await _issue_login_tokens_response(user, body.username, db)


@router.post(
    "/login",
    summary="Authenticate and receive JWT tokens",
    responses={
        400: {"description": "Bad request"},
        401: {"description": "Unauthorized — invalid credentials or inactive account"},
        429: {"description": "Too many login attempts"},
    },
)
@router.post(
    "/token",
    summary="Authenticate and receive JWT tokens (token alias)",
    responses={
        400: {"description": "Bad request"},
        401: {"description": "Unauthorized — invalid credentials or inactive account"},
        429: {"description": "Too many login attempts"},
    },
)
@limiter.limit("10/minute", key_func=get_login_rate_limit_key)
async def login(
    request: Request,
    body: LoginRequest,
    db: DbDep,
) -> Any:
    """Authenticate with username + password (and MFA if enabled).

    SECURITY AUDIT 2026-08-02 (F-06 fix — CRITICAL):
    The previous version returned access+refresh JWTs immediately after
    password verification, completely ignoring `user.mfa_enabled`. Users
    who set up TOTP MFA received ZERO protection from it.

    New flow (two-leg login when MFA is enabled):
      1. Client sends `{username, password}`.
      2. If password valid AND user.mfa_enabled is True:
         - Server returns HTTP 200 with `mfa_required: true` and an
           `mfa_challenge_token` (5-minute JWT, type="mfa_challenge").
         - Client prompts user for TOTP code.
      3. Client resubmits `{username, password, mfa_code, mfa_challenge_token}`.
      4. Server verifies the challenge token (not the password again —
         bcrypt is slow), verifies the TOTP code against `security.mfa`,
         and returns access+refresh JWTs.

    If the user does NOT have MFA enabled, the response is the classic
    access+refresh pair (unchanged behaviour).

    SECURITY AUDIT 2026-08-02 (F-10 fix): per-IP rate limit added in
    addition to per-username. Both must pass for login to proceed.

    On any failure, returns 401 with a generic message (no user-enumeration
    leak). Rate-limit counter is reset on a fully successful login (F-11 fix).
    """
    # F-10 fix: per-IP rate limit (in addition to per-username).
    ip = _client_ip(request)
    await _check_ip_rate_limit(ip)
    await _check_rate_limit(body.username)

    # V-1: CSRF origin validation
    _validate_csrf_origin(request)

    if body.mfa_challenge_token and body.mfa_code:
        return await _complete_mfa_challenge_login(body, db)
    return await _complete_password_login(body, ip, db)


def _revoke_all_user_tokens(user: User, db: AsyncSession) -> None:
    """Revoke every outstanding refresh token for the user.

    SECURITY (audit 2026-12 HIGH): password change/reset must invalidate ALL
    previously issued refresh tokens, not just the caller's access token —
    otherwise an attacker holding a stolen refresh token keeps a valid
    session for up to REFRESH_TOKEN_EXPIRE_DAYS after the credential change.
    Implemented as a per-user revocation epoch (``tokens_revoked_at``):
    refresh tokens whose ``iat`` precedes it are rejected at /refresh.
    """
    user.tokens_revoked_at = datetime.now(UTC)
    db.add(user)


def _refresh_token_precedes_revocation(payload: dict[str, Any], user: User) -> bool:
    """True when a refresh token was issued before the user's revocation epoch."""
    revoked_at = getattr(user, "tokens_revoked_at", None)
    if revoked_at is None:
        return False
    iat = payload.get("iat")
    if not isinstance(iat, (int, float)):
        # Tokens without iat cannot prove they post-date the revocation —
        # fail closed.
        return True
    try:
        issued_at = datetime.fromtimestamp(iat, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return True
    revoked_utc = _ensure_utc(revoked_at)
    return issued_at < revoked_utc


@router.post(
    "/refresh",
    summary="Refresh JWT access token",
    responses={
        400: {"description": "Bad request"},
        401: {"description": "Unauthorized — invalid or expired refresh token"},
    },
)
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)
async def refresh(
    request: Request,
    db: DbDep,
    body: Optional[RefreshRequest] = None,
) -> Any:
    """Exchange a valid refresh token for a new access + refresh pair."""
    from api.dependencies import _decode_jwt, _extract_bearer_token

    raw_token = body.refresh_token if (body and body.refresh_token) else None
    if not raw_token:
        auth_hdr = request.headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            try:
                raw_token = _extract_bearer_token(auth_hdr)
            except Exception:
                raw_token = None

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing refresh token",
        )

    try:
        payload = _decode_jwt(raw_token)
    except jwt.ExpiredSignatureError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired",
        ) from err
    except jwt.InvalidTokenError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        ) from err

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
        )

    # Check if the refresh token has been blacklisted (logged out)
    jti = payload.get("jti")
    if jti and await _is_token_blacklisted(jti, session=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    user_id: Optional[str] = payload.get("sub")
    # V-61 FIX: Also reject empty string sub (consistent with dependencies.py)
    if not user_id or not user_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )
    user_id = user_id.strip()

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=MSG_USER_NOT_FOUND_OR_DEACTIVATED,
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

    # SECURITY (audit 2026-12 HIGH): refresh tokens issued before a password
    # change/reset are revoked — an attacker holding a stolen refresh token
    # cannot persist across a credential change.
    if _refresh_token_precedes_revocation(payload, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked (credentials changed). Please log in again.",
        )

    access_token = _create_access_token(
        str(user.id), user.role, str(user.tenant_id) if user.tenant_id else ""
    )
    new_refresh = _create_refresh_token(str(user.id))

    # V-3 FIX: Blacklist the old refresh token to prevent reuse.
    # Without this, an attacker who steals a refresh token can use it
    # indefinitely even after the legitimate user refreshes.
    if jti:
        old_exp = payload.get("exp")
        old_ttl = None
        if isinstance(old_exp, (int, float)):
            old_ttl = int(old_exp - datetime.now(tz=UTC).timestamp())
        await _blacklist_token(jti, ttl_seconds=old_ttl, session=db)

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


async def _blacklist_raw_jwt(token: str, *, swallow_all_errors: bool = False) -> bool:
    """Decode an arbitrary JWT (ignoring expiry) and blacklist its ``jti`` if present."""
    from api.dependencies import _decode_jwt

    try:
        payload = _decode_jwt(token, options={"verify_exp": False})
        jti = payload.get("jti")
        exp = payload.get("exp")
        ttl_seconds: Optional[int] = (
            int(exp - datetime.now(tz=UTC).timestamp())
            if isinstance(exp, (int, float))
            else None
        )
        if jti:
            await _blacklist_token(jti, ttl_seconds=ttl_seconds)
            return True
    except HTTPException:
        raise
    except jwt.InvalidTokenError:
        return False
    except Exception:
        if not swallow_all_errors:
            raise
    return False


async def _revoke_logout_bearer_header(auth_header: str) -> bool:
    """Extract and blacklist a Bearer token from an Authorization header if valid."""
    if not auth_header.lower().startswith("bearer "):
        return False
    from api.dependencies import _extract_bearer_token

    try:
        tok = _extract_bearer_token(auth_header)
    except HTTPException:
        raise
    except Exception:
        return False
    return await _blacklist_raw_jwt(tok, swallow_all_errors=True)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Revoke session",
    responses={
        401: {"description": "Unauthorized — missing or invalid credentials"},
    },
)
async def logout(
    request: Request,
    user: Optional[CurrentUser] = Depends(get_optional_current_user_from_header),
    body: Optional[RefreshRequest] = Body(None),  # NOSONAR  # S8410
) -> Response:
    """Log the current user out by blacklisting the access/challenge token and provided refresh token."""
    auth_header = request.headers.get("authorization") or ""
    has_credentials = await _revoke_logout_bearer_header(auth_header)

    body_tokens = (body.refresh_token, body.mfa_challenge_token) if body else ()
    for token in body_tokens:
        if token and await _blacklist_raw_jwt(token):
            has_credentials = True

    if not has_credentials and not auth_header and not any(body_tokens):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing credentials",
        )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user profile",
    responses={
        404: {"description": "User not found"},
    },
)
async def get_me(
    user: CurrentUserDep,
    db: DbDep,
) -> Any:
    """Return the authenticated user's full profile."""
    result = await db.execute(select(User).where(User.id == user.user_id))
    db_user = result.scalar_one_or_none()

    if db_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    return UserResponse(
        id=str(db_user.id),
        username=db_user.username,
        email=db_user.email,
        role=db_user.role,
        mfa_enabled=db_user.mfa_enabled,
        is_active=db_user.is_active,
        created_at=db_user.created_at,
        updated_at=db_user.updated_at,
        last_login=db_user.last_login,
        tenant_id=str(db_user.tenant_id) if getattr(db_user, "tenant_id", None) else None,
    )


@router.put(
    "/me",
    response_model=UserResponse,
    summary="Update current user profile",
    responses={
        403: {"description": "Forbidden — cannot disable MFA without verification"},
        404: {"description": "User not found"},
        409: {"description": "Email already in use"},
    },
)
async def update_me(
    body: UpdateProfileRequest,
    user: CurrentUserDep,
    db: DbDep,
) -> Any:
    """Update the authenticated user's email and/or MFA preference."""
    result = await db.execute(select(User).where(User.id == user.user_id))
    db_user = result.scalar_one_or_none()

    if db_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    if body.email is not None:
        # Normalise to lowercase for case-insensitive uniqueness check
        new_email = body.email.strip().lower()
        # SECURITY (audit 2026-12 HIGH): email changes require step-up
        # re-authentication. Without it, an attacker who steals a session
        # token can silently take over the account permanently by changing
        # the email and then walking the forgot-password flow.
        if new_email != str(db_user.email or "").strip().lower():
            # F-5e4f4ad78a: current-password re-auth is a credential check —
            # bound its attempts like the MFA-disable branch.
            _check_step_up_credential_rate_limit(str(db_user.id))
            if not body.current_password:
                # No re-auth material supplied — nothing guessed, no attempt recorded.
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "code": "EMAIL_CHANGE_REAUTH_REQUIRED",
                        "message": "Changing the account email requires the current password.",
                    },
                )
            if not _verify_password(body.current_password, db_user.password_hash):
                _record_step_up_credential_failed_attempt(str(db_user.id))
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "code": "EMAIL_CHANGE_REAUTH_REQUIRED",
                        "message": "Changing the account email requires the current password.",
                    },
                )
            _reset_step_up_credential_attempts(str(db_user.id))
        # Check email uniqueness (case-insensitive)
        existing = await db.execute(
            select(User).where(
                func.lower(User.email) == new_email,
                User.id != user.user_id,
            ),
        )
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email already in use",
            )
        db_user.email = new_email

    if body.mfa_enabled is not None:
        # V-7 FIX: Require verification when DISABLING MFA
        # An attacker who steals a session token could disable MFA
        # without this check, completely removing the second factor.
        if body.mfa_enabled is False and db_user.mfa_enabled is True:
            # F-5e4f4ad78a: bound the verification attempts (5/15min) so the
            # TOTP code / current password cannot be brute-forced by a
            # stolen-session holder.
            _check_step_up_credential_rate_limit(str(db_user.id))
            verified = False
            # Option 1: Verify current password
            if body.current_password:
                verified = _verify_password(body.current_password, db_user.password_hash)
            # Option 2: Verify TOTP code
            if not verified and body.mfa_code:
                try:
                    from security.mfa import _totp_code

                    _ts = getattr(db_user, "totp_secret", None)
                    if _ts:
                        verified = hmac.compare_digest(
                            str(body.mfa_code), str(_totp_code(_ts))
                        )
                except Exception:
                    verified = False
            if not verified:
                if body.current_password or body.mfa_code:
                    _record_step_up_credential_failed_attempt(str(db_user.id))
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Cannot disable MFA without verification. Provide current_password or mfa_code.",
                )
            _reset_step_up_credential_attempts(str(db_user.id))
        db_user.mfa_enabled = body.mfa_enabled

    db_user.updated_at = datetime.now(UTC)
    db.add(db_user)
    await db.flush()
    await db.refresh(db_user)

    return UserResponse(
        id=str(db_user.id),
        username=db_user.username,
        email=db_user.email,
        role=db_user.role,
        mfa_enabled=db_user.mfa_enabled,
        is_active=db_user.is_active,
        created_at=db_user.created_at,
        updated_at=db_user.updated_at,
        last_login=db_user.last_login,
        tenant_id=str(db_user.tenant_id) if getattr(db_user, "tenant_id", None) else None,
    )


@router.put(
    "/me/password",
    response_model=UserResponse,
    summary="Change password",
    responses={
        400: {"description": "Bad request — incorrect current password or invalid new password"},
        404: {"description": "User not found"},
    },
)
async def change_password(
    request: Request,
    body: ChangePasswordRequest,
    user: CurrentUserDep,
    db: DbDep,
) -> Any:
    """Change the authenticated user's password.

    The current password must be supplied for verification. The new
    password must satisfy the strength policy.
    """
    result = await db.execute(select(User).where(User.id == user.user_id))
    db_user = result.scalar_one_or_none()

    if db_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    # F-5e4f4ad78a: current-password verification is a credential check —
    # bound its attempts (5/15min per user) so a stolen-session holder cannot
    # brute-force the current password (credential-reuse oracle).
    _check_step_up_credential_rate_limit(str(db_user.id))
    if not _verify_password(body.current_password, db_user.password_hash):
        _record_step_up_credential_failed_attempt(str(db_user.id))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )
    _reset_step_up_credential_attempts(str(db_user.id))

    # Check new password is not same as current
    if _verify_password(body.new_password, db_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password",
        )

    # Check new password doesn't contain username
    if db_user.username.lower() in body.new_password.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must not contain the username",
        )

    db_user.password_hash = _hash_password(body.new_password)
    db_user.updated_at = datetime.now(UTC)
    # SECURITY (audit 2026-12 HIGH): revoke ALL refresh tokens issued before
    # this credential change — an attacker holding a stolen refresh token
    # must not survive the password change.
    _revoke_all_user_tokens(db_user, db)
    db.add(db_user)
    await db.flush()
    await db.refresh(db_user)

    # Invalidate current access token on password change
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        try:
            from api.dependencies import _decode_jwt, _extract_bearer_token

            acc_token = _extract_bearer_token(auth_header)
            acc_payload = _decode_jwt(acc_token, options={"verify_exp": False})
            acc_jti = acc_payload.get("jti")
            acc_exp = acc_payload.get("exp")
            acc_ttl: Optional[int] = None
            if isinstance(acc_exp, (int, float)):
                acc_ttl = int(acc_exp - datetime.now(tz=UTC).timestamp())
            if acc_jti:
                await _blacklist_token(acc_jti, ttl_seconds=acc_ttl)
        except Exception:
            pass

    # Send password-change confirmation email via Resend
    try:
        from services.email_send_log import log_email_send
        from services.email_service import send_password_change_email

        result = await send_password_change_email(
            email=db_user.email,
            user_name=getattr(db_user, "full_name", None) or db_user.username,
        )
        await log_email_send(
            recipient=db_user.email,
            subject="AhmedETAP — Your Password Was Changed",
            flow="password_change",
            success=result.success,
            message_id=result.message_id,
            error=result.error,
            status_code=result.status_code,
            elapsed_ms=result.elapsed_ms,
        )
    except Exception as exc:
        import logging as _logging

        _logging.getLogger(_AUTH_LOGGER_NAME).warning(
            "password_change_email_failed email=%s err=%s", db_user.email, exc
        )

    return UserResponse(
        id=str(db_user.id),
        username=db_user.username,
        email=db_user.email,
        role=db_user.role,
        mfa_enabled=db_user.mfa_enabled,
        is_active=db_user.is_active,
        created_at=db_user.created_at,
        updated_at=db_user.updated_at,
        last_login=db_user.last_login,
        tenant_id=str(db_user.tenant_id) if getattr(db_user, "tenant_id", None) else None,
    )


@router.post(
    "/forgot-password",
    status_code=status.HTTP_200_OK,
    summary="Request a password reset",
    responses={
        400: {"description": "Bad request — validation error"},
        429: {"description": "Too many password reset attempts"},
    },
)
@limiter.limit("5/minute", key_func=get_remote_address_proxy_aware)
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    db: DbDep,
    response: Response,
) -> dict[str, str]:
    """Generate a password-reset token for the given email.

    Always returns a success message to prevent email-enumeration attacks,
    even if the email does not exist.

    SECURITY: Email lookup is case-insensitive to match the registration
    flow (emails are stored lowercased).

    SECURITY AUDIT 2026-07-29 (self-critique pass, HB-04):
    Previous version had NO per-email rate limit. An attacker could
    bombard a victim's inbox with password-reset emails, causing Resend
    to throttle the platform's legitimate transactional email (welcome,
    password-change, magic-link) and possibly getting the platform's
    sending domain flagged as a spam source.
    Fix: enforce a per-email rate limit (default 1 request / 60s) using
    the same Redis + in-memory fallback pattern as the login rate limiter.
    The limit is per-normalised-email (lowercase), so `User@x.com` and
    `user@x.com` share a bucket. Failed lookups (email not in DB) are
    ALSO rate-limited so the limit cannot be used to enumerate accounts.
    """
    response.headers["Referrer-Policy"] = "no-referrer"
    normalised_email = body.email.strip().lower()

    # Fix 20: Validate EMAIL_APP_URL against allowlist (prevents host header poisoning)
    raw_url = os.getenv("EMAIL_APP_URL", "http://localhost:3000").strip()
    validated_url = validate_email_app_url(raw_url)

    # Per-email rate limit (prevents email-bombing via forgot-password).
    await _check_forgot_password_rate_limit(normalised_email)

    result = await db.execute(select(User).where(func.lower(User.email) == normalised_email))
    user = result.scalar_one_or_none()

    if user is not None and user.is_active:
        reset_token = str(uuid.uuid4())
        token_hash = hashlib.sha256(reset_token.encode()).hexdigest()
        user.reset_token = token_hash
        user.reset_token_expires = datetime.now(UTC) + timedelta(minutes=RESET_TOKEN_EXPIRE_MINUTES)
        user.updated_at = datetime.now(UTC)
        db.add(user)
        await db.flush()

        # Send password-reset email via Resend (additive, best-effort)
        try:
            from services.email_send_log import log_email_send
            from services.email_service import send_password_reset

            reset_link = (
                f"{validated_url}"
                f"/reset-password?token={urllib.parse.quote(reset_token, safe='')}"
            )
            result = await send_password_reset(
                email=user.email,
                reset_link=reset_link,
                user_name=getattr(user, "full_name", None) or getattr(user, "username", None),
                ttl_minutes=RESET_TOKEN_EXPIRE_MINUTES,
            )
            await log_email_send(
                recipient=user.email,
                subject="AhmedETAP — Reset Your Password",
                flow="password_reset",
                success=result.success,
                message_id=result.message_id,
                error=result.error,
                status_code=result.status_code,
                elapsed_ms=result.elapsed_ms,
            )
            if not result.success:
                import logging as _logging

                _logging.getLogger(_AUTH_LOGGER_NAME).exception(
                    "password_reset_email_send_failed err=%s", result.error
                )
                try:
                    from services.alerting_service import get_alerting_service

                    await get_alerting_service().trigger_alert(
                        alert_type="email_send_failed",
                        message=f"Password reset email send failed: {result.error}",
                        severity="WARNING",
                        details={"flow": "password_reset", "error": result.error},
                    )
                except Exception:
                    pass
        except Exception as exc:
            # Don't fail the request — token is in DB, user can retry.
            import logging as _logging

            _logging.getLogger(_AUTH_LOGGER_NAME).exception(
                "password_reset_email_failed err=%s", exc
            )
            try:
                from services.alerting_service import get_alerting_service

                await get_alerting_service().trigger_alert(
                    alert_type="email_send_failed",
                    message=f"Password reset email exception: {type(exc).__name__}",
                    severity="WARNING",
                    details={"flow": "password_reset", "error": str(exc)},
                )
            except Exception:
                pass

        # In production, the reset token is sent via email (above) and NEVER
        # returned in the response. The default is FALSE to prevent token
        # leakage through proxies, APM tools, browser extensions, etc.
        # Restricted strictly to explicit development/test environments.
        if (
            is_dev_environment()
            and os.getenv("AUTH_RETURN_RESET_TOKEN", "false").lower() == "true"
        ):
            return {
                "message": _MSG_RESET_TOKEN_SENT,
                "reset_token": reset_token,
            }
        return {"message": _MSG_RESET_TOKEN_SENT}

    # Deliberately return the identical message to prevent email enumeration (LOW-1 fix)
    return {"message": _MSG_RESET_TOKEN_SENT}


@router.post(
    "/reset-password",
    status_code=status.HTTP_200_OK,
    summary="Reset password using token",
    responses={
        400: {"description": "Bad request — invalid or expired reset token"},
    },
)
@limiter.limit("10/minute", key_func=get_remote_address_proxy_aware)
async def reset_password(
    request: Request,
    body: ResetPasswordRequest,
    db: DbDep,
    response: Response,
) -> dict[str, str]:
    """Set a new password using a valid reset token."""
    response.headers["Referrer-Policy"] = "no-referrer"

    token_hash = hashlib.sha256(body.token.encode()).hexdigest()
    result = await db.execute(select(User).where(User.reset_token == token_hash))
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token",
        )

    now = datetime.now(UTC)
    expires = _ensure_utc(user.reset_token_expires) if user.reset_token_expires else None
    if expires is None or expires < now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset token has expired",
        )

    # Validate new password doesn't contain username
    if user.username.lower() in body.new_password.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must not contain the username",
        )

    user.password_hash = _hash_password(body.new_password)
    user.reset_token = None
    user.reset_token_expires = None
    user.updated_at = now
    # SECURITY (audit 2026-12 HIGH): revoke ALL refresh tokens issued before
    # this password reset — the reset flow is the attacker-recovery path and
    # must terminate any session an attacker kept via a stolen refresh token.
    _revoke_all_user_tokens(user, db)
    db.add(user)
    await db.flush()

    return {"message": "Password has been reset successfully"}


@router.get(
    "/users",
    response_model=UserListResponse,
    summary="List all users (admin only)",
    responses={
        403: {"description": "Forbidden — admin role required"},
    },
)
async def list_users(
    db: DbDep,
    user: CurrentUser = Depends(require_role("admin")),  # NOSONAR
    pagination=Depends(pagination_params),  # NOSONAR
) -> Any:
    """Return a paginated list of all users. Requires the ``admin`` role."""
    # Total count (scoped to caller's tenant if user has tenant_id)
    count_stmt = select(func.count()).select_from(User)
    query_stmt = (
        select(User)
        .order_by(User.created_at.desc())
        .offset(pagination.offset)
        .limit(pagination.page_size)
    )
    if user.tenant_id and getattr(user, "role", "") != "admin":
        count_stmt = count_stmt.where(User.tenant_id == user.tenant_id)
        query_stmt = query_stmt.where(User.tenant_id == user.tenant_id)

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    # Paginated query
    result = await db.execute(query_stmt)
    users = result.scalars().all()

    return UserListResponse(
        users=[
            UserResponse(
                id=str(u.id),
                username=u.username,
                email=u.email,
                role=u.role,
                mfa_enabled=u.mfa_enabled,
                is_active=u.is_active,
                account_status=getattr(u, "account_status", "active"),
                created_at=u.created_at,
                updated_at=u.updated_at,
                last_login=u.last_login,
                tenant_id=str(u.tenant_id) if getattr(u, "tenant_id", None) else None,
            )
            for u in users
        ],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.delete(
    "/users/{user_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a user (admin only)",
)
async def delete_user(
    user_id: str,
    db: DbDep,
    user: CurrentUser = Depends(require_role("admin")),  # NOSONAR
) -> dict[str, str]:
    """Soft-delete a user by setting ``is_active = False``.

    Admins cannot delete themselves, and cannot delete users in another tenant.
    """
    if user_id == user.user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account",
        )

    query = select(User).where(User.id == user_id)
    # Launch remediation P1-J follow-up: platform ADMINISTRATORS manage users
    # across tenants (standard RBAC admin plane) — required because public
    # signups now receive dedicated per-user tenants. Non-admin roles keep
    # strict tenant scoping (ABAC default-deny unchanged for them).
    if user.tenant_id and getattr(user, "role", "") != "admin":
        query = query.where(User.tenant_id == user.tenant_id)
    result = await db.execute(query)
    target = result.scalar_one_or_none()

    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    target.is_active = False
    target.updated_at = datetime.now(UTC)
    db.add(target)
    await db.flush()

    return {"message": "User has been deactivated"}


@router.get(
    "/admin/users/pending",
    response_model=UserListResponse,
    summary="List pending user registrations (admin only)",
    responses={
        403: {"description": "Forbidden — admin role required"},
    },
)
async def list_pending_users(
    db: DbDep,
    user: CurrentUser = Depends(require_role("admin")),  # NOSONAR
    pagination=Depends(pagination_params),  # NOSONAR
) -> Any:
    """Return a paginated list of users with account_status == 'pending'. Requires the admin role."""
    count_stmt = select(func.count()).select_from(User).where(User.account_status == "pending")
    query_stmt = (
        select(User)
        .where(User.account_status == "pending")
        .order_by(User.created_at.desc())
        .offset(pagination.offset)
        .limit(pagination.page_size)
    )
    if user.tenant_id and getattr(user, "role", "") != "admin":
        count_stmt = count_stmt.where(User.tenant_id == user.tenant_id)
        query_stmt = query_stmt.where(User.tenant_id == user.tenant_id)

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    result = await db.execute(query_stmt)
    users = result.scalars().all()

    return UserListResponse(
        users=[
            UserResponse(
                id=str(u.id),
                username=u.username,
                email=u.email,
                role=u.role,
                mfa_enabled=u.mfa_enabled,
                is_active=u.is_active,
                account_status=getattr(u, "account_status", "pending"),
                created_at=u.created_at,
                updated_at=u.updated_at,
                last_login=u.last_login,
                tenant_id=str(u.tenant_id) if getattr(u, "tenant_id", None) else None,
            )
            for u in users
        ],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.patch(
    "/admin/users/{user_id}/review",
    status_code=status.HTTP_200_OK,
    summary="Review pending user registration (admin only)",
    responses={
        400: {"description": "Bad request — user not pending"},
        403: {"description": "Forbidden — admin role required or self-review"},
        404: {"description": "User not found"},
    },
)
async def review_user_registration(
    user_id: str,
    body: UserReviewRequest,
    db: DbDep,
    user: CurrentUser = Depends(require_role("admin")),  # NOSONAR
) -> dict[str, Any]:
    """Approve or reject a pending user registration.

    Admins cannot review their own account (HTTP 403).
    """
    if user_id == user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot review your own account",
        )

    query = select(User).where(User.id == user_id)
    # Launch remediation P1-J follow-up: platform ADMINISTRATORS manage users
    # across tenants (standard RBAC admin plane) — required because public
    # signups now receive dedicated per-user tenants. Non-admin roles keep
    # strict tenant scoping (ABAC default-deny unchanged for them).
    if user.tenant_id and getattr(user, "role", "") != "admin":
        query = query.where(User.tenant_id == user.tenant_id)
    result = await db.execute(query)
    target = result.scalar_one_or_none()

    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    if getattr(target, "account_status", "active") != "pending":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User is not pending review",
        )

    now = datetime.now(UTC)
    if body.action == "approve":
        target.account_status = "active"
        target.is_active = True
        target.updated_at = now
        # Owner round 2027-01-01 (item 1): the effective role has ONE writer — it keeps
        # users.role and the RBAC binding in step and revokes outstanding tokens.
        from api.platform_roles import set_platform_role  # noqa: PLC0415

        await set_platform_role(
            db,
            target=target,
            role=body.role or "viewer",
            actor_user_id=str(user.user_id),
            reason="registration approved",
        )
        msg = "User approved successfully"
    else:  # reject
        target.account_status = "rejected"
        target.is_active = False
        msg = "User rejected successfully"

    if body.action != "approve":
        target.updated_at = now
    db.add(target)
    await db.flush()

    _logger.info(
        "ADMIN_USER_REVIEW: admin=%s target=%s action=%s role=%s reason=%s",
        sanitize_for_log(user.user_id),
        sanitize_for_log(user_id),
        sanitize_for_log(body.action),
        sanitize_for_log(target.role),
        sanitize_for_log(body.reason),
    )

    return {
        "message": msg,
        "user_id": str(target.id),
        "account_status": target.account_status,
        "role": target.role,
    }


@router.patch(
    "/admin/users/{user_id}/role",
    status_code=status.HTTP_200_OK,
    summary="Change a user's platform role (admin only)",
    responses={
        403: {"description": "Forbidden — admin role required, or change to the caller's own account"},
        404: {"description": "User not found"},
        422: {"description": "Validation error — role must be viewer, engineer or admin"},
    },
)
async def change_user_role(
    user_id: str,
    body: UserRoleChangeRequest,
    db: DbDep,
    user: CurrentUser = Depends(require_role("admin")),  # NOSONAR
) -> dict[str, Any]:
    """Make ``role`` the effective platform role of an ACTIVE user.

    Owner round 2027-01-01, item 1. The effective role is ``users.role`` (the claim every
    access token carries and the ABAC layer evaluates); ``api.platform_roles.set_platform_role``
    is its only writer: it keeps the RBAC binding in step, revokes every token issued
    before the change and writes an audit line. Public registration stays ``viewer``; this
    endpoint is how an administrator unlocks a user. An administrator cannot change their
    own role.
    """
    if str(user_id) == str(user.user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot change your own role",
        )

    result = await db.execute(select(User).where(User.id == user_id))
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=MSG_USER_NOT_FOUND,
        )

    # Platform administrators manage users across tenants (the admin plane); the
    # target's tenant is recorded with the audit line, never changed.
    from api.platform_roles import set_platform_role  # noqa: PLC0415

    change = await set_platform_role(
        db,
        target=target,
        role=body.role,
        actor_user_id=str(user.user_id),
        reason=body.reason or "",
    )
    _logger.info(
        "ADMIN_USER_ROLE_CHANGE: admin=%s target=%s tenant=%s from=%s to=%s",
        sanitize_for_log(str(user.user_id)),
        sanitize_for_log(str(user_id)),
        sanitize_for_log(str(getattr(target, "tenant_id", "") or "")),
        sanitize_for_log(str(change["previous_role"])),
        sanitize_for_log(str(change["role"])),
    )
    return {
        "message": "User role updated" if change["changed"] else "User role unchanged",
        "user_id": change["user_id"],
        "previous_role": change["previous_role"],
        "role": change["role"],
        "changed": change["changed"],
        "tokens_revoked": bool(change["changed"]),
    }
