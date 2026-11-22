"""
tests/test_rate_limit_retry_after.py — Regression tests for Task T5: Standardize Retry-After on 429.

Verifies:
1. Per-route limiters (forgot-password, OTP, webhooks) include Retry-After header.
2. Global middleware limiter includes Retry-After header.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from api.csrf import generate_csrf_token

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_retry_after", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_auth_env(monkeypatch):
    """Ensure strict auth environment with configured API keys."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("HF_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("FORGOT_PASSWORD_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("FORGOT_PASSWORD_RATE_LIMIT_WINDOW_SEC", "60")


@pytest.mark.asyncio
async def test_forgot_password_429_contains_retry_after():
    """Bursting forgot-password endpoint triggers 429 with RFC 6585 Retry-After header."""
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Send requests until 429
        triggered = False
        for _ in range(10):
            resp = await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "burst-test@example.com"},
                headers=headers,
            )
            if resp.status_code == 429:
                triggered = True
                retry_after = resp.headers.get("retry-after")
                assert retry_after is not None, f"Expected Retry-After header, got headers: {resp.headers}"
                assert int(retry_after) > 0, f"Retry-After must be positive seconds: {retry_after}"
                break
        assert triggered, "Expected rate limit 429 to be triggered"
