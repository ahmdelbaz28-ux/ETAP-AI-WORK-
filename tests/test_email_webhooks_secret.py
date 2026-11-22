"""
tests/test_email_webhooks_secret.py — Regression tests for P0-3: Webhook header override elimination.

Verifies:
1. Attacker-supplied `webhook-secret` request header does NOT influence verification.
2. Forged signature matching the header secret is rejected when env secret is unset or different.
3. Genuine signature matching RESEND_WEBHOOK_SECRET is accepted.
"""

import base64
import hashlib
import hmac
import importlib.util
import json
import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_webhook", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


def _generate_svix_signature(secret: str, msg_id: str, timestamp: int, payload: str) -> str:
    """Generate a Svix-compliant signature header value."""
    # Svix secrets start with "whsec_"
    raw_secret = secret[6:] if secret.startswith("whsec_") else secret
    try:
        key = base64.b64decode(raw_secret)
    except Exception:
        key = raw_secret.encode("utf-8")

    to_sign = f"{msg_id}.{timestamp}.{payload}".encode()
    sig = hmac.new(key, to_sign, hashlib.sha256).digest()
    sig_b64 = base64.b64encode(sig).decode("utf-8")
    return f"v1,{sig_b64}"


@pytest.mark.asyncio
async def test_caller_supplied_webhook_secret_header_is_ignored(monkeypatch):
    """An attacker passing 'webhook-secret' header with matching signature must be rejected."""
    # Set the server secret to a known genuine secret
    server_secret = "whsec_" + base64.b64encode(b"server-authentic-secret-key-32b").decode("utf-8")
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", server_secret)
    monkeypatch.setenv("ENVIRONMENT", "staging")

    attacker_secret = "whsec_" + base64.b64encode(b"attacker-chosen-secret-key-32b").decode("utf-8")
    payload = json.dumps({"type": "email.delivered", "data": {"email_id": "attack-1"}})
    msg_id = "msg_attack_001"
    now_ts = int(time.time())
    attacker_sig = _generate_svix_signature(attacker_secret, msg_id, now_ts, payload)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Attacker supplies their own secret in header + their own signature
        resp = await client.post(
            "/api/v1/email/webhooks/resend",
            content=payload,
            headers={
                "Content-Type": "application/json",
                "svix-id": msg_id,
                "svix-timestamp": str(now_ts),
                "svix-signature": attacker_sig,
                "webhook-secret": attacker_secret,  # Header override attempt
            },
        )
        # MUST be rejected with 401 or 403 (invalid signature against server secret)
        assert resp.status_code in (401, 403), f"Expected 401/403 rejection, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_genuine_env_secret_webhook_is_accepted(monkeypatch):
    """A genuine webhook signed with RESEND_WEBHOOK_SECRET is accepted."""
    server_secret = "whsec_" + base64.b64encode(b"genuine-platform-secret-key-32b").decode("utf-8")
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", server_secret)
    monkeypatch.setenv("ENVIRONMENT", "staging")

    payload = json.dumps({"type": "email.delivered", "data": {"email_id": "genuine-1"}})
    msg_id = "msg_genuine_001"
    now_ts = int(time.time())
    genuine_sig = _generate_svix_signature(server_secret, msg_id, now_ts, payload)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/email/webhooks/resend",
            content=payload,
            headers={
                "Content-Type": "application/json",
                "svix-id": msg_id,
                "svix-timestamp": str(now_ts),
                "svix-signature": genuine_sig,
            },
        )
        assert resp.status_code == 200, f"Expected 200 for genuine webhook, got {resp.status_code}: {resp.text}"
        assert resp.json().get("success") is True
