"""Stage 10 Resilience — Timeout Handling, Reconnect Backoff, Flag Fail-Closed, & Revit Transaction Rollback."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from cad_bim.revit.revit_api import RevitApi
from cad_bim.transport.autocad_bridge import AutoCADBridge
from cad_bim.transport.base_bridge import BridgeFeatureDisabledError
from cad_bim.transport.named_pipe_protocol import (
    PipeCommandRequest,
    PipeCommandResponse,
    PipeTargetSoftware,
    encode_pipe_message,
)
from cad_bim.transport.security import BUILTIN_ADMINISTRATORS_SID, PipeCallerPrincipal

_ADMIN = PipeCallerPrincipal(
    username="resilience_admin",
    sid=BUILTIN_ADMINISTRATORS_SID,
    is_admin=True,
    token_verified=True,
)


@pytest.mark.asyncio
async def test_autocad_timeout_and_backoff_reconnection(monkeypatch):
    """Verify AutoCADBridge retries transient connect failures with backoff and returns BRIDGE_TIMEOUT."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    connect_attempts = {"n": 0}

    def _flaky_probe(_pipe_name: str) -> None:
        connect_attempts["n"] += 1
        if connect_attempts["n"] < 2:
            raise ConnectionError("Simulated transient Named Pipe disconnect")

    def _ok_transport(payload: bytes, timeout_sec: float) -> bytes:
        del payload, timeout_sec
        return encode_pipe_message(
            PipeCommandResponse(request_id="req-ok", success=True, data={"recovered": True})
        )

    bridge = AutoCADBridge(
        connect_probe_fn=_flaky_probe,
        transport_fn=_ok_transport,
        max_retries=3,
        base_backoff_sec=0.01,
    )
    await bridge.connect(principal=_ADMIN)
    resp = await bridge.send_command(
        PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="get_info", params={}),
        principal=_ADMIN,
    )
    assert resp.success is True
    assert resp.data["recovered"] is True
    assert connect_attempts["n"] == 2

    # Timeout enforcement check
    def _slow_transport(payload: bytes, timeout_sec: float) -> bytes:
        del payload, timeout_sec
        time.sleep(0.35)
        return b""

    slow_bridge = AutoCADBridge(transport_fn=_slow_transport, max_retries=1)
    await slow_bridge.connect(principal=_ADMIN)
    timeout_resp = await slow_bridge.send_command(
        PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="get_info",
            params={},
            timeout_sec=0.05,
        ),
        principal=_ADMIN,
    )
    assert timeout_resp.success is False
    assert timeout_resp.error is not None
    assert timeout_resp.error.code == "BRIDGE_TIMEOUT"


@pytest.mark.asyncio
async def test_feature_flags_fail_closed_by_default(monkeypatch):
    """Verify disabled feature flags block AutoCADBridge execution fail-closed."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "false")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "false")

    bridge = AutoCADBridge(transport_fn=lambda p, t: b"")
    with pytest.raises(BridgeFeatureDisabledError):
        await bridge.connect(principal=_ADMIN)


def test_revit_transaction_rolls_back_on_failure():
    """Verify execute_transaction_scope calls RollBack when callback raises an exception."""
    tx_events: list[str] = []

    class _FakeTx:
        def __init__(self, doc, name: str) -> None:
            del doc
            self.name = name

        def Start(self) -> None:
            tx_events.append(f"start:{self.name}")

        def Commit(self) -> None:
            tx_events.append(f"commit:{self.name}")

        def RollBack(self) -> None:
            tx_events.append(f"rollback:{self.name}")

    class _FakeDoc:
        Title = "ResilienceTest.rvt"

        def create_transaction(self, name: str):
            return _FakeTx(self, name)

    revit = RevitApi(uiapp=SimpleNamespace(ActiveUIDocument=SimpleNamespace(Document=_FakeDoc())))
    with pytest.raises(RuntimeError, match="Simulated Revit failure"), revit.transaction("FailTx"):
        raise RuntimeError("Simulated Revit failure")

    assert "start:FailTx" in tx_events
    assert "rollback:FailTx" in tx_events
    assert "commit:FailTx" not in tx_events
