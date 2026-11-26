"""tests/test_cad_bim_transport.py — Verification of Phase 2 Desktop Transport (Gate B).

Covers:
1. PairingManager: Token generation, TTL expiry, revocation, single-use binding, tenant isolation.
2. WssGateway: Registration handshake, heartbeat ping/pong, envelope validation,
   command dispatch, and offline client ConnectionError (cloud-DXF fallback signal).
"""

from __future__ import annotations

import asyncio
import datetime

import pytest
from pydantic import ValidationError

from cad_bim.cad_models import DesktopCommandEnvelope, DesktopCommandResponse
from cad_bim.transport.pairing_manager import PairingManager
from cad_bim.transport.wss_gateway import WssGateway


class MockWebSocket:
    """Mock WebSocket for testing WssGateway."""

    def __init__(self, host: str = "127.0.0.1"):
        self.sent_messages: list[str] = []
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str | None = None
        self.client = type("Client", (), {"host": host})()

    async def accept(self):
        pass

    async def send_text(self, text: str):
        self.sent_messages.append(text)

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed = True
        self.close_code = code
        self.close_reason = reason


# ─── 1. PairingManager Tests ──────────────────────────────────────────────────


def test_pairing_manager_token_lifecycle():
    """Verify pairing token generation, active validation, and listing."""
    pm = PairingManager()
    token_info = pm.generate_token(
        tenant_id="tenant_substation_01",
        user_id="engineer_01",
        client_software="AutoCAD",
        ttl_hours=12,
    )
    assert token_info.token.startswith("aet_")
    assert token_info.status == "active"
    assert token_info.client_software == "AutoCAD"

    # Validation succeeds on active token
    import hashlib

    expected_hash = hashlib.sha256(token_info.token.encode("utf-8")).hexdigest()
    validated = pm.validate_token(token_info.token)
    assert validated is not None
    assert validated.token == expected_hash
    assert validated.user_id == "engineer_01"

    # Listing returns hashed token digest for tenant (never plaintext)
    tokens = pm.list_tokens("tenant_substation_01")
    assert len(tokens) >= 1
    assert tokens[0].token == expected_hash

    # Other tenant sees no tokens (Tenant isolation)
    other_tokens = pm.list_tokens("tenant_other_99")
    assert len(other_tokens) == 0


def test_pairing_manager_ttl_expiry():
    """Verify that expired pairing tokens are strictly rejected."""
    import hashlib

    pm = PairingManager()
    token_info = pm.generate_token(
        tenant_id="tenant_substation_01",
        user_id="engineer_02",
        ttl_hours=1,
    )
    token_hash = hashlib.sha256(token_info.token.encode("utf-8")).hexdigest()

    # Artificially backdate expiration to 2 hours ago on stored hashed record
    past_expiry = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
    pm._tokens[token_hash].expires_at = past_expiry.isoformat()

    # Validation must reject and mark expired
    validated = pm.validate_token(token_info.token)
    assert validated is None
    assert pm._tokens[token_hash].status == "expired"


def test_pairing_manager_revocation():
    """Verify that revoked tokens cannot be used."""
    import hashlib

    pm = PairingManager()
    token_info = pm.generate_token(
        tenant_id="tenant_substation_01",
        user_id="engineer_03",
    )
    token_hash = hashlib.sha256(token_info.token.encode("utf-8")).hexdigest()

    success = pm.revoke_token(token_info.token, user_id="admin_user")
    assert success is True

    # Validating revoked token returns None
    validated = pm.validate_token(token_info.token)
    assert validated is None
    assert pm._tokens[token_hash].status == "revoked"


def test_pairing_manager_client_binding():
    """Verify single-use client binding behavior."""
    import hashlib

    pm = PairingManager()
    token_info = pm.generate_token(
        tenant_id="tenant_substation_01",
        user_id="engineer_04",
    )
    token_hash = hashlib.sha256(token_info.token.encode("utf-8")).hexdigest()

    # First client binds successfully
    bound = pm.bind_client(token_info.token, client_id="acad_client_001", remote_ip="192.168.1.10")
    assert bound is True
    assert pm._tokens[token_hash].status == "paired"
    assert pm._tokens[token_hash].paired_client_id == "acad_client_001"

    # Second client cannot bind already paired token (Single-use security)
    bound_again = pm.bind_client(token_info.token, client_id="acad_client_002", remote_ip="192.168.1.20")
    assert bound_again is False


# ─── 2. WssGateway Tests ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_wss_gateway_registration_handshake():
    """Verify registration succeeds with valid token and fails with invalid token."""
    pm = PairingManager()
    gw = WssGateway(pairing_mgr=pm)

    token_info = pm.generate_token("tenant_alpha", "user_alpha", "AutoCAD")
    mock_ws = MockWebSocket()

    # Valid token registration
    conn = await gw.register(
        websocket=mock_ws,
        token_str=token_info.token,
        client_id="acad_alpha_1",
        remote_ip="10.0.0.5",
    )
    assert conn is not None
    assert conn.client_id == "acad_alpha_1"
    assert conn.software == "AutoCAD"
    assert conn.tenant_id == "tenant_alpha"

    # Invalid token registration fails closed
    mock_ws_bad = MockWebSocket()
    bad_conn = await gw.register(
        websocket=mock_ws_bad,
        token_str="aet_invalid_token_xyz",
        client_id="acad_bad_1",
    )
    assert bad_conn is None

    # Clean up
    await gw.unregister("acad_alpha_1")


@pytest.mark.asyncio
async def test_wss_gateway_heartbeat_ping_pong():
    """Verify WebSocket heartbeat ping receives timely pong response."""
    pm = PairingManager()
    gw = WssGateway(pairing_mgr=pm)

    token_info = pm.generate_token("tenant_beta", "user_beta", "AutoCAD")
    mock_ws = MockWebSocket()
    await gw.register(mock_ws, token_info.token, "client_beta_1")

    # Plain ping
    res1 = await gw.handle_message("client_beta_1", "ping")
    assert res1 is not None
    assert '"action": "pong"' in res1

    # JSON ping
    res2 = await gw.handle_message("client_beta_1", '{"action": "ping"}')
    assert res2 is not None
    assert '"action": "pong"' in res2
    assert '"client_id": "client_beta_1"' in res2

    await gw.unregister("client_beta_1")


@pytest.mark.asyncio
async def test_wss_gateway_envelope_validation_and_offline_fallback():
    """Verify envelope schema validation and offline fallback error signal."""
    # 1. Schema validation on DesktopCommandEnvelope
    valid_envelope = DesktopCommandEnvelope(
        protocol_version="1.0",
        command_id="cmd_test_001",
        study_run_id="study_lf_01",
        target_software="AutoCAD",
        action="draw_sld",
        idempotency_key="idemp_test_001",
        payload={"buses": []},
    )
    assert valid_envelope.protocol_version == "1.0"

    # Missing mandatory field raises ValidationError
    with pytest.raises(ValidationError):
        DesktopCommandEnvelope(
            # Missing command_id, study_run_id, target_software, action, idempotency_key
            protocol_version="1.0",
        )

    # 2. Dispatching command when desktop client is offline raises ConnectionError
    # (Signaling automatic fallback to Cloud DXF generation per Mitigation B-1 / Section 2.4)
    gw = WssGateway()
    with pytest.raises(ConnectionError) as exc_info:
        await gw.dispatch_command(
            tenant_id="tenant_offline_test",
            envelope=valid_envelope,
            timeout_seconds=2.0,
        )
    assert "No active desktop agent connected" in str(exc_info.value)
    assert "AutoCAD" in str(exc_info.value)


@pytest.mark.asyncio
async def test_wss_gateway_rejects_fake_envelope_approval_id_without_server_validation(monkeypatch):
    """Gate T-A4 (F-17.5): envelope.approval_id='fake' without has_valid_approval=True -> APPROVAL_REQUIRED."""
    from cad_bim.contracts.command_registry import CommandContractError, load_command_registry

    real_reg = load_command_registry()
    patched_reg = {
        **real_reg,
        "commands": {
            **real_reg["commands"],
            "open_document": {**real_reg["commands"]["open_document"], "implemented": True},
        },
    }
    monkeypatch.setattr("cad_bim.contracts.command_registry.load_command_registry", lambda: patched_reg)

    gw = WssGateway()
    env = DesktopCommandEnvelope(
        protocol_version="1.0",
        command_id="cmd_fake_apr",
        study_run_id="study_1",
        target_software="AutoCAD",
        action="open_document",
        idempotency_key="idemp_fake_apr",
        approval_id="fake",
    )
    with pytest.raises(CommandContractError, match="APPROVAL_REQUIRED"):
        await gw.dispatch_command("t1", env, has_valid_approval=False)
