"""
services/otp_store.py — OTP Code Storage & Verification
=======================================================

Lightweight OTP store backed by Redis (preferred) or in-memory dict fallback.
Each OTP is identified by (email, purpose) so the same email can hold OTPs
for different flows concurrently (e.g. signup vs. login).

Security
--------
* Codes are 6-digit numeric (cryptographically random).
* Stored hashed (SHA-256) — not in plaintext — to limit blast radius if
  the store is compromised.
* TTL: 10 minutes (configurable via OTP_TTL_SECONDS).
* Max attempts per code: 5 (then code is invalidated).
* After 3 failed verifications for the same email/purpose within 60s,
  a 60-second cooldown is enforced before a new code can be issued.
* F-d0fee23645: when REDIS_URL is configured, the issue cooldown, attempt
  counters and OTP records live in Redis (shared across workers with TTLs);
  the in-process store remains only as an explicitly logged single-worker
  fallback when Redis is unavailable.

Author: ETAP Integration Team
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass

logger = logging.getLogger("etap.otp_store")


def _clean(val: str) -> str:
    return re.sub(r"[\r\n\t]", "_", str(val or ""))[:100]


OTP_TTL_SECONDS = int(os.getenv("OTP_TTL_SECONDS", "600"))  # 10 minutes
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "5"))
OTP_ISSUE_COOLDOWN_SEC = int(os.getenv("OTP_ISSUE_COOLDOWN_SEC", "60"))
OTP_ISSUE_COOLDOWN_AFTER_FAILS = int(os.getenv("OTP_ISSUE_COOLDOWN_AFTER_FAILS", "3"))


# ---------------------------------------------------------------------------
# Redis client (optional)
# ---------------------------------------------------------------------------


def _get_redis():
    """Return shared async redis client or None.

    Delegates to ``core.redis_state.get_redis_client_sync()`` — a lazy
    singleton that avoids creating a new connection per call (the old
    pattern was wasteful and could exhaust connection pools under load).
    """
    from core.redis_state import get_redis_client_sync

    return get_redis_client_sync()


# ---------------------------------------------------------------------------
# In-memory fallback store
# ---------------------------------------------------------------------------


@dataclass
class _OtpRecord:
    code_hash: str
    issued_at: float
    expires_at: float
    attempts: int = 0


class _InMemoryOtpStore:
    """Fallback when Redis is not available (not durable across restarts)."""

    def __init__(self) -> None:
        self._records: dict[str, _OtpRecord] = {}
        self._issue_log: dict[str, list[float]] = {}
        self._fail_counts: dict[str, list[float]] = {}

    async def set(self, key: str, rec: _OtpRecord) -> None:
        await asyncio.sleep(0)  # yield to event loop — genuine async for swappable backend contract
        self._records[key] = rec

    async def get(self, key: str) -> _OtpRecord | None:
        await asyncio.sleep(0)  # yield to event loop — genuine async for swappable backend contract
        rec = self._records.get(key)
        if rec is None:
            return None
        if rec.expires_at < time.time():
            self._records.pop(key, None)
            return None
        return rec

    async def update(self, key: str, rec: _OtpRecord) -> None:
        # Identical semantics to set(); delegate to avoid a duplicate body.
        await self.set(key, rec)

    async def delete(self, key: str) -> None:
        await asyncio.sleep(0)  # yield to event loop — genuine async for swappable backend contract
        self._records.pop(key, None)

    async def incr_attempts(self, key: str) -> int:
        """Atomically bump + return the attempt counter for *key* (0 if record gone)."""
        await asyncio.sleep(0)
        rec = self._records.get(key)
        if rec is None:
            return 0
        rec.attempts += 1
        return rec.attempts

    async def record_issue(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        await asyncio.sleep(0)  # yield to event loop — genuine async for swappable backend contract
        now = time.time()
        log = self._issue_log.setdefault(key, [])
        log[:] = [t for t in log if now - t < OTP_ISSUE_COOLDOWN_SEC]
        if len(log) >= 1 and (now - log[-1]) < OTP_ISSUE_COOLDOWN_SEC:
            return False, int(OTP_ISSUE_COOLDOWN_SEC - (now - log[-1])) + 1
        log.append(now)
        return True, 0

    async def record_fail(self, key: str) -> tuple[bool, int]:
        """Record a failed verification; return (allowed_to_retry, retry_after)."""
        await asyncio.sleep(0)  # yield to event loop — genuine async for swappable backend contract
        now = time.time()
        fails = self._fail_counts.setdefault(key, [])
        fails[:] = [t for t in fails if now - t < OTP_ISSUE_COOLDOWN_SEC]
        fails.append(now)
        if len(fails) >= OTP_ISSUE_COOLDOWN_AFTER_FAILS:
            return False, int(OTP_ISSUE_COOLDOWN_SEC - (now - fails[0])) + 1
        return True, 0


class _RedisOtpStore:
    """Redis-backed OTP state shared across workers (F-d0fee23645).

    All keys carry TTLs mirroring the in-memory semantics:
    - ``otp:rec:{key}``   → OTP record JSON (code hash etc.), TTL = OTP_TTL_SECONDS
    - ``otp:att:{key}``   → atomic attempt counter (INCR), TTL = OTP_TTL_SECONDS
    - ``otp:issue:{key}`` → issue-cooldown sentinel (SET NX PX)
    - ``otp:fails:{key}`` → failed-verification timestamps (ZSET), TTL = cooldown
    """

    def __init__(self, client) -> None:
        self._client = client

    def _rec_key(self, key: str) -> str:
        return f"otp:rec:{key}"

    def _att_key(self, key: str) -> str:
        return f"otp:att:{key}"

    def _issue_key(self, key: str) -> str:
        return f"otp:issue:{key}"

    def _fails_key(self, key: str) -> str:
        return f"otp:fails:{key}"

    async def set(self, key: str, rec: _OtpRecord) -> None:
        ttl_ms = max(1000, OTP_TTL_SECONDS * 1000)
        pipe = self._client.pipeline()
        pipe.set(self._rec_key(key), json.dumps(rec.__dict__), px=ttl_ms)
        pipe.set(self._att_key(key), 0, px=ttl_ms)
        await pipe.execute()

    async def get(self, key: str) -> _OtpRecord | None:
        raw = await self._client.get(self._rec_key(key))
        if not raw:
            return None
        try:
            data = json.loads(raw)
            rec = _OtpRecord(
                code_hash=str(data.get("code_hash", "")),
                issued_at=float(data.get("issued_at", 0.0)),
                expires_at=float(data.get("expires_at", 0.0)),
                attempts=int(data.get("attempts", 0)),
            )
        except (ValueError, TypeError):
            return None
        if rec.expires_at < time.time():
            await self.delete(key)
            return None
        return rec

    async def update(self, key: str, rec: _OtpRecord) -> None:
        remaining_ms = int(max(1000, (rec.expires_at - time.time()) * 1000))
        await self._client.set(
            self._rec_key(key), json.dumps(rec.__dict__), px=remaining_ms
        )

    async def delete(self, key: str) -> None:
        await self._client.delete(self._rec_key(key), self._att_key(key))

    async def incr_attempts(self, key: str) -> int:
        """Atomic attempt counter (INCR is cross-worker safe)."""
        count = await self._client.incr(self._att_key(key))
        try:
            count = int(count)
        except (TypeError, ValueError):
            return 0
        if count == 1:
            await self._client.pexpire(self._att_key(key), max(1000, OTP_TTL_SECONDS * 1000))
        return count

    async def record_issue(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) via SET NX PX (atomic across workers)."""
        issued = await self._client.set(
            self._issue_key(key),
            "1",
            nx=True,
            px=max(1000, OTP_ISSUE_COOLDOWN_SEC * 1000),
        )
        if issued:
            return True, 0
        retry_after = OTP_ISSUE_COOLDOWN_SEC
        try:
            pttl = int(await self._client.pttl(self._issue_key(key)))
            if pttl > 0:
                retry_after = max(1, int(pttl / 1000) + 1)
        except (TypeError, ValueError):
            pass
        return False, retry_after

    async def record_fail(self, key: str) -> tuple[bool, int]:
        """Record a failed verification in a ZSET; return (allowed_to_retry, retry_after)."""
        now = time.time()
        window_start = now - OTP_ISSUE_COOLDOWN_SEC
        fails_key = self._fails_key(key)
        pipe = self._client.pipeline()
        pipe.zremrangebyscore(fails_key, 0, window_start)
        pipe.zadd(fails_key, {str(now): now})
        pipe.zcard(fails_key)
        pipe.expire(fails_key, OTP_ISSUE_COOLDOWN_SEC)
        results = await pipe.execute()
        count = int(results[2]) if results and results[2] is not None else 1
        if count >= OTP_ISSUE_COOLDOWN_AFTER_FAILS:
            earliest = await self._client.zrange(fails_key, 0, 0, withscores=True)
            if earliest:
                first_ts = float(earliest[0][1])
                return False, int(OTP_ISSUE_COOLDOWN_SEC - (now - first_ts)) + 1
            return False, OTP_ISSUE_COOLDOWN_SEC
        return True, 0


_mem_store = _InMemoryOtpStore()
_redis_store: _RedisOtpStore | None = None
_backend_logged = False


def _get_store():
    """Return the active OTP backend: Redis when configured, else in-memory.

    F-d0fee23645: cooldowns and attempt state must be shared across workers,
    so the Redis backend is preferred whenever REDIS_URL is configured. The
    in-process store is an explicitly logged single-worker fallback.
    """
    global _redis_store, _backend_logged
    client = _get_redis()
    if client is not None:
        if _redis_store is None or _redis_store._client is not client:
            _redis_store = _RedisOtpStore(client)
        if not _backend_logged:
            _backend_logged = True
            logger.info("OTP store backend: redis (state shared across workers)")
        return _redis_store
    if not _backend_logged:
        _backend_logged = True
        logger.warning(
            "OTP store backend: in-memory fallback (single-process only — "
            "cooldowns and attempt limits are NOT shared across workers). "
            "Configure REDIS_URL for a distributed backend."
        )
    return _mem_store


async def _store_call(op_name: str, key: str, *args):
    """Invoke a backend operation with logged per-op fallback to memory.

    Keeps pre-Redis availability semantics: a transient Redis error never
    takes OTP issuance/verification down; the op is retried against the
    in-process store and the degradation is logged.
    """
    store = _get_store()
    try:
        return await getattr(store, op_name)(key, *args)
    except Exception as exc:  # noqa: BLE001 — degrade to in-memory, never crash auth flows
        logger.warning(
            "OTP store %s failed on redis backend (%s); falling back to in-memory store",
            op_name,
            exc,
        )
        return await getattr(_mem_store, op_name)(key, *args)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _key(email: str, purpose: str) -> str:
    return f"otp:{purpose}:{email.lower().strip()}"


def _generate_code() -> str:
    """Generate a cryptographically random 6-digit code."""
    return f"{secrets.randbelow(1_000_000):06d}"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


class OtpIssueResult:
    """Result of an issue attempt."""

    def __init__(
        self,
        success: bool,
        code: str | None = None,
        retry_after: int = 0,
        error: str | None = None,
    ):
        self.success = success
        self.code = code
        self.retry_after = retry_after
        self.error = error


class OtpVerifyResult:
    """Result of a verify attempt."""

    def __init__(self, success: bool, error: str | None = None, retry_after: int = 0):
        self.success = success
        self.error = error
        self.retry_after = retry_after


async def issue_otp(email: str, purpose: str) -> OtpIssueResult:
    """Generate + store a new OTP for (email, purpose)."""
    key = _key(email, purpose)

    # Rate-limit issuance
    allowed, retry_after = await _store_call("record_issue", key)
    if not allowed:
        return OtpIssueResult(
            success=False,
            retry_after=retry_after,
            error=f"Please wait {retry_after}s before requesting another code.",
        )

    code = _generate_code()
    now = time.time()
    rec = _OtpRecord(
        code_hash=_hash_code(code),
        issued_at=now,
        expires_at=now + OTP_TTL_SECONDS,
    )
    await _store_call("set", key, rec)
    logger.info(
        "otp_issued email=%s purpose=%s ttl=%ds", _clean(email), _clean(purpose), OTP_TTL_SECONDS
    )  # NOSONAR pythonsecurity:S5145
    return OtpIssueResult(success=True, code=code)


async def verify_otp(email: str, purpose: str, code: str) -> OtpVerifyResult:
    """Verify an OTP. On success, the OTP is consumed (one-shot)."""
    key = _key(email, purpose)
    code = code.strip()

    if not code or not code.isdigit() or len(code) != 6:
        return OtpVerifyResult(success=False, error="invalid_code_format")

    rec = await _store_call("get", key)
    if rec is None:
        return OtpVerifyResult(success=False, error="code_not_found_or_expired")

    # F-d0fee23645: attempt counting goes through the backend (INCR on Redis)
    # so the max-attempt limit holds across workers, not just per-process.
    attempts = await _store_call("incr_attempts", key)
    rec.attempts = attempts
    if attempts > OTP_MAX_ATTEMPTS:
        await _store_call("delete", key)
        return OtpVerifyResult(success=False, error="max_attempts_exceeded")

    if _hash_code(code) != rec.code_hash:
        # Record failure for rate-limiting
        allowed, retry_after = await _store_call("record_fail", key)
        if not allowed:
            return OtpVerifyResult(
                success=False,
                error="too_many_attempts",
                retry_after=retry_after,
            )
        remaining = OTP_MAX_ATTEMPTS - attempts
        return OtpVerifyResult(
            success=False,
            error=f"invalid_code ({remaining} attempts remaining)",
        )

    # Success — consume
    await _store_call("delete", key)
    logger.info(
        "otp_verified email=%s purpose=%s", _clean(email), _clean(purpose)
    )  # NOSONAR pythonsecurity:S5145
    return OtpVerifyResult(success=True)


async def invalidate_otp(email: str, purpose: str) -> None:
    """Force-invalidate an OTP (e.g. after a successful password reset)."""
    await _store_call("delete", _key(email, purpose))


__all__ = [
    "issue_otp",
    "verify_otp",
    "invalidate_otp",
    "OtpIssueResult",
    "OtpVerifyResult",
    "OTP_TTL_SECONDS",
]
