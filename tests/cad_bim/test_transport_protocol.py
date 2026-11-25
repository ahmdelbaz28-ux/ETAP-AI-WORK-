"""tests/cad_bim/test_transport_protocol.py — Stage 0 Mandatory Verification Suite.

Covers every item in the Stage 0 Verification Table:
- Protocol Schemas (`test_schemas`)
- Pipe ACL Security (`test_pipe_acl`)
- Feature Flags Governance (`test_feature_flags_stage0`)
- Command Registry Parity (`test_command_registry_stage0`)
- Payload Sanitization, Rate Limiting, and BaseDesktopBridge Fail-Closed Guards
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from api.feature_flags import DEFAULT_FEATURE_FLAGS, is_strict_feature_enabled
from cad_bim.cad_models import STAMP_INCOMPLETE
from cad_bim.contracts.command_registry import load_command_registry
from cad_bim.feature_flags import CAD_BIM_FEATURE_FLAGS, is_cad_feature_enabled
from cad_bim.transport import (
    AUTOCAD_PIPE_NAME,
    BUILTIN_ADMINISTRATORS_SID,
    MAX_PIPE_MESSAGE_BYTES,
    BaseDesktopBridge,
    BridgeFeatureDisabledError,
    PipeCallerPrincipal,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeHeartbeat,
    PipeProtocolError,
    PipeRateLimiter,
    PipeSecurityError,
    PipeTargetSoftware,
    decode_pipe_message,
    encode_pipe_message,
    sanitize_pipe_payload,
    validate_pipe_acl,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_schemas():
    """Verify Pydantic validation and JSON-line encode/decode across all pipe frames."""
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.AUTOCAD,
        action="draw_sld",
        params={"buses": [{"name": "B1", "x": 0, "y": 0}]},
        timeout_sec=30.0,
    )
    raw = encode_pipe_message(req)
    assert raw.endswith(b"\n")
    decoded = decode_pipe_message(raw)
    assert isinstance(decoded, PipeCommandRequest)
    assert decoded.action == "draw_sld"
    assert decoded.target_software == PipeTargetSoftware.AUTOCAD

    resp = PipeCommandResponse(
        request_id=req.request_id,
        success=True,
        data={"handles": ["H1"]},
        duration_ms=12.5,
    )
    assert isinstance(decode_pipe_message(encode_pipe_message(resp)), PipeCommandResponse)

    hb = PipeHeartbeat(
        pipe_name=AUTOCAD_PIPE_NAME,
        target_software=PipeTargetSoftware.AUTOCAD,
        pid=1234,
    )
    assert isinstance(decode_pipe_message(encode_pipe_message(hb)), PipeHeartbeat)

    # Extra unknown fields and invalid actions must fail closed
    with pytest.raises(PipeProtocolError):
        decode_pipe_message('{"message_type":"command","action":"draw_sld","target_software":"AutoCAD","evil":1}')
    with pytest.raises(PipeProtocolError):
        decode_pipe_message("not valid json\n")
    with pytest.raises(PipeProtocolError):
        decode_pipe_message(b"x" * (MAX_PIPE_MESSAGE_BYTES + 1))


def test_pipe_acl():
    """Verify Pipe ACL strictly rejects non-admin/unverified callers fail-closed."""
    with pytest.raises(PipeSecurityError, match="PIPE_ACL_DENIED"):
        validate_pipe_acl(None)

    non_admin = PipeCallerPrincipal(
        username="standard_user",
        sid="S-1-5-21-1001",
        group_sids=["S-1-5-32-545"],
        is_admin=False,
        is_system=False,
        token_verified=True,
    )
    with pytest.raises(PipeSecurityError, match="PIPE_ACL_DENIED"):
        validate_pipe_acl(non_admin)

    unverified = PipeCallerPrincipal(
        username="admin_unverified",
        sid=BUILTIN_ADMINISTRATORS_SID,
        is_admin=True,
        token_verified=False,
    )
    with pytest.raises(PipeSecurityError, match="PIPE_ACL_DENIED"):
        validate_pipe_acl(unverified)

    admin_user = PipeCallerPrincipal(
        username="etap_admin",
        sid="S-1-5-21-500",
        group_sids=[BUILTIN_ADMINISTRATORS_SID],
        is_admin=True,
        token_verified=True,
    )
    checked = validate_pipe_acl(admin_user)
    assert checked.username == "etap_admin"


def test_feature_flags_stage0(monkeypatch):
    """Verify all 4 Stage 0 CAD/BIM flags are registered and default fail-closed."""
    assert set(CAD_BIM_FEATURE_FLAGS) == {
        "cad_desktop_bridge",
        "autocad_drawing",
        "revit_bim",
        "revit_sync",
    }
    for flag in CAD_BIM_FEATURE_FLAGS:
        assert flag in DEFAULT_FEATURE_FLAGS
        cfg = DEFAULT_FEATURE_FLAGS[flag]
        assert cfg["enabled"] is False
        assert cfg["status"] == "pilot"
        assert cfg["rollout_percentage"] == 0
        # Calling is_strict_feature_enabled resolves cleanly (bool) without error
        assert isinstance(is_strict_feature_enabled(flag), bool)
        assert isinstance(is_cad_feature_enabled(flag), bool)

    # Explicit disable via env override fails closed even in dev/test
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "false")
    assert is_strict_feature_enabled("cad_desktop_bridge") is False


def test_command_registry_stage0():
    """Verify Gate N2 implemented commands match Stage 0 contract with zero drift."""
    reg_path = REPO_ROOT / "cad_bim" / "contracts" / "command_registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg == load_command_registry()
    implemented = set(k for k, v in reg["commands"].items() if v.get("implemented"))
    assert {
        "add_title_block",
        "draw_network",
        "draw_sld",
        "route_conduits",
        "sync_bim",
    }.issubset(implemented)
    assert "execute_ai_command" in reg["forbidden_commands"]


def test_sanitization_and_rate_limiter():
    """Verify payload sanitization, forbidden command blocking, and rate limiting."""
    clean = sanitize_pipe_payload(
        "draw_sld",
        {"buses": [{"name": "BUS-1"}]},
        target_software="AutoCAD",
    )
    assert clean["buses"][0]["name"] == "BUS-1"

    with pytest.raises(PipeSecurityError, match="COMMAND_CONTRACT_VIOLATION"):
        sanitize_pipe_payload(
            "execute_ai_command",
            {},
            target_software="AutoCAD",
            approved=True,
        )

    with pytest.raises(PipeSecurityError, match="UNSAFE_INPUT"):
        sanitize_pipe_payload(
            "draw_sld",
            {"label": "bad\x00null"},
            target_software="AutoCAD",
        )

    limiter = PipeRateLimiter(max_requests=2, window_seconds=10.0)
    limiter.check_and_record("sid-1:sess-1")
    limiter.check_and_record("sid-1:sess-1")
    with pytest.raises(PipeSecurityError, match="PIPE_RATE_LIMIT_EXCEEDED"):
        limiter.check_and_record("sid-1:sess-1")


class _StubBridge(BaseDesktopBridge):
    target_software = PipeTargetSoftware.AUTOCAD
    feature_flag_key = "cad_desktop_bridge"
    command_feature_flag_key = "autocad_drawing"

    def __init__(self, *, sleep_sec: float = 0.0) -> None:
        super().__init__(pipe_name=AUTOCAD_PIPE_NAME)
        self.sleep_sec = sleep_sec

    async def _open_connection(self) -> None:
        return None

    async def _close_connection(self) -> None:
        return None

    async def _dispatch_raw(self, request: PipeCommandRequest) -> PipeCommandResponse:
        if self.sleep_sec > 0:
            await asyncio.sleep(self.sleep_sec)
        return PipeCommandResponse(
            request_id=request.request_id,
            success=True,
            data={"ok": True},
        )


@pytest.mark.asyncio
async def test_base_bridge_lifecycle_flag_guard_and_timeout(monkeypatch):
    """Verify BaseDesktopBridge feature guard, ACL enforcement, and timeout failure response."""
    admin = PipeCallerPrincipal(
        username="admin",
        sid=BUILTIN_ADMINISTRATORS_SID,
        is_admin=True,
        token_verified=True,
    )

    bridge = _StubBridge()
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "false")
    with pytest.raises(BridgeFeatureDisabledError):
        await bridge.connect(principal=admin)

    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")
    await bridge.connect(principal=admin)
    assert bridge.is_connected is True

    slow_bridge = _StubBridge(sleep_sec=0.2)
    await slow_bridge.connect(principal=admin)
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.AUTOCAD,
        action="draw_sld",
        timeout_sec=0.02,
    )
    resp = await slow_bridge.send_command(req, principal=admin)
    assert resp.success is False
    assert isinstance(resp.error, PipeErrorInfo)
    assert resp.error.code == "BRIDGE_TIMEOUT"
    await slow_bridge.disconnect()
    await bridge.disconnect()
    assert bridge.is_connected is False
    assert "INCOMPLETE" in STAMP_INCOMPLETE
