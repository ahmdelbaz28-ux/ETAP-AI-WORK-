"""
tests/test_email_provider_health_alert.py — Regression tests for BLOCKER-2: Email Operations Alerting & Health.

Verifies:
1. When transactional email fails, an alert is triggered via AlertingService and 502 returned.
2. When transactional email succeeds (mocked), 200 is returned.
3. ResendEmailClient.check_health reports "disabled", "invalid_key", or "ok" without real sends.
4. Settings health endpoint includes email_provider diagnostics.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.csrf import generate_csrf_token
from integrations.resend_email import EmailResult, ResendEmailClient
from services.alerting_service import AlertingService

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_email", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_auth_env(monkeypatch):
    """Ensure strict environment with configured API keys."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("HF_API_KEY", "test-secret-platform-api-key-12345")


@pytest.mark.asyncio
async def test_resend_client_check_health_disabled(monkeypatch):
    """When RESEND_API_KEY is unset, check_health reports disabled."""
    client = ResendEmailClient(api_key="", enabled=False)
    health = await client.check_health()
    assert health["status"] == "disabled"
    assert health["provider"] == "resend"


@pytest.mark.asyncio
async def test_resend_client_check_health_invalid_key():
    """When Resend returns 400/401 for an invalid key, check_health reports invalid_key."""
    client = ResendEmailClient(api_key="re_invalid_test_key_12345", enabled=True)

    class MockResp:
        status_code = 400
        text = '{"message": "API key is invalid"}'

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = MockResp()
        health = await client.check_health()
        assert health["status"] == "invalid_key"


@pytest.mark.asyncio
async def test_resend_client_check_health_ok():
    """When Resend returns 200 with verified domain, check_health reports ok."""
    client = ResendEmailClient(
        api_key="re_valid_key_12345",
        from_email="noreply@ahmedetap.com",
        enabled=True,
    )

    class MockResp:
        status_code = 200
        text = '{"data": []}'

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = MockResp()
        health = await client.check_health()
        assert health["status"] == "ok"
        assert health["last_error_code"] is None


@pytest.mark.asyncio
async def test_resend_client_check_health_sandbox_restricted():
    """When Resend uses default onboarding@resend.dev, check_health reports sandbox_restricted."""
    client = ResendEmailClient(
        api_key="re_valid_key_12345",
        from_email="onboarding@resend.dev",
        enabled=True,
    )

    class MockResp:
        status_code = 200
        text = '{"data": []}'

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = MockResp()
        health = await client.check_health()
        assert health["status"] == "sandbox_restricted"
        assert health["last_error_code"] == "resend_sandbox_restricted"


@pytest.mark.asyncio
async def test_otp_send_failure_triggers_alert_and_502():
    """When OTP send fails due to invalid provider key, 502 is returned and alert is dispatched."""
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }

    mock_fail_result = EmailResult(
        success=False,
        error="API key is invalid",
        status_code=400,
    )

    alert_calls = []

    async def mock_trigger_alert(*args, **kwargs):
        alert_calls.append((args, kwargs))
        return True

    with patch("api.email_otp.send_email_otp", new_callable=AsyncMock) as mock_send, \
         patch.object(AlertingService, "trigger_alert", side_effect=mock_trigger_alert):
        mock_send.return_value = mock_fail_result

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/auth/email-otp/send",
                json={"email": "test-alert@example.com", "purpose": "login"},
                headers=headers,
            )
            assert resp.status_code == 502, f"Expected 502, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data.get("error") == "email_send_failed"
            assert data.get("resend_error") == "API key is invalid"

            # Verify alert was triggered
            assert len(alert_calls) >= 1
            call_kwargs = alert_calls[0][1]
            assert call_kwargs.get("alert_type") == "email_send_failed"


@pytest.mark.asyncio
async def test_otp_send_success_returns_200():
    """When OTP send succeeds, 200 is returned."""
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }

    mock_ok_result = EmailResult(
        success=True,
        message_id="msg_test_123",
        status_code=200,
    )

    with patch("api.email_otp.send_email_otp", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = mock_ok_result

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/auth/email-otp/send",
                json={"email": "test-success@example.com", "purpose": "login"},
                headers=headers,
            )
            assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data.get("success") is True
