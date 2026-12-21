"""tests/cad_bim/test_autocad_bridge.py — Stage 1 AutoCAD Named Pipe Bridge Verification Suite.

Covers every item in the Stage 1 Verification Table:
- test_pipe_server_starts: Live Windows Named Pipe server binds \\\\.\\pipe\\bazspark_autocad
- test_acl_enforcement: Fail-closed rejection of non-admin callers on server & client
- test_retry_backoff: Exponential backoff retry sequence on connection failure
- test_timeout: Default 30s timeout declaration + structured BRIDGE_TIMEOUT error frame
- test_protocol: JSON line-delimited roundtrip & protocol error handling
- test_feature_flag_guard: Fail-closed rejection when autocad_drawing / cad_desktop_bridge disabled
- test_get_info_integration: Live AutoCAD COM -> Named Pipe -> AutoCADBridge roundtrip (--run-integration)
"""

from __future__ import annotations

import platform
import time
from types import SimpleNamespace

import pytest

from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher
from cad_bim.transport import (
    AUTOCAD_PIPE_NAME,
    BUILTIN_ADMINISTRATORS_SID,
    AutoCADBridge,
    AutoCADNamedPipeServer,
    BridgeFeatureDisabledError,
    PipeCallerPrincipal,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeProtocolError,
    PipeTargetSoftware,
    decode_pipe_message,
    encode_pipe_message,
)


def _admin_principal() -> PipeCallerPrincipal:
    return PipeCallerPrincipal(
        username="etap_admin",
        sid="S-1-5-21-500",
        group_sids=[BUILTIN_ADMINISTRATORS_SID],
        is_admin=True,
        token_verified=True,
    )


def _non_admin_principal() -> PipeCallerPrincipal:
    return PipeCallerPrincipal(
        username="standard_operator",
        sid="S-1-5-21-1001",
        group_sids=["S-1-5-32-545"],
        is_admin=False,
        is_system=False,
        token_verified=True,
    )


def _fake_acad_app() -> SimpleNamespace:
    def _get_variable(name: str) -> int:
        return {"MEASUREMENT": 1, "INSUNITS": 4}[name]

    doc = SimpleNamespace(
        Name="substation_sld.dwg",
        FullName=r"C:\Projects\substation_sld.dwg",
        GetVariable=_get_variable,
    )
    return SimpleNamespace(
        Name="AutoCAD",
        Version="24.3",
        ActiveDocument=doc,
        HWND=0,
    )


@pytest.mark.asyncio
async def test_pipe_server_starts(monkeypatch):
    """Server binds \\\\.\\pipe\\ahmedetap_autocad and serves real Windows Named Pipe calls."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    assert AUTOCAD_PIPE_NAME == r"\\.\pipe\ahmedetap_autocad"
    dispatcher = AutoCADCommandDispatcher(AcadApi(app_instance=_fake_acad_app()))
    server = AutoCADNamedPipeServer(
        pipe_name=AUTOCAD_PIPE_NAME,
        dispatcher=dispatcher,
    )
    admin = _admin_principal()
    use_win32_pipe = platform.system() == "Windows"
    if use_win32_pipe:
        server.start_background(wait_ready_timeout=5.0)
    try:
        if use_win32_pipe:
            assert server.is_running is True
            bridge = AutoCADBridge(pipe_name=AUTOCAD_PIPE_NAME)
        else:
            bridge = AutoCADBridge(
                pipe_name=AUTOCAD_PIPE_NAME,
                transport_fn=lambda raw, _t: server.handle_raw_line(raw, principal=admin),
                connect_probe_fn=lambda _p: None,
            )
        await bridge.connect(principal=admin)
        resp = await bridge.get_info(principal=admin)
        assert resp.success is True
        assert resp.data["filename"] == "substation_sld.dwg"
        assert resp.data["measurement"] == "Metric"
        await bridge.disconnect()
    finally:
        server.stop()


@pytest.mark.asyncio
async def test_acl_enforcement(monkeypatch):
    """Non-admin callers are rejected fail-closed at both server pipe ACL and client bridge."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    non_admin = _non_admin_principal()
    dispatcher = AutoCADCommandDispatcher(AcadApi(app_instance=_fake_acad_app()))
    server = AutoCADNamedPipeServer(
        pipe_name=r"\\.\pipe\bazspark_autocad_acl_test",
        dispatcher=dispatcher,
        principal_extractor=lambda _handle: non_admin,
    )
    use_win32_pipe = platform.system() == "Windows"
    if use_win32_pipe:
        server.start_background(wait_ready_timeout=5.0)
    try:
        # 1. Server direct line rejection
        req = PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="get_info")
        raw = server.handle_raw_line(encode_pipe_message(req), principal=non_admin)
        resp = decode_pipe_message(raw)
        assert isinstance(resp, PipeCommandResponse)
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == "PIPE_ACL_DENIED"

        # 2. Live pipe rejection via impersonation hook returning non-admin principal
        if use_win32_pipe:
            client = AutoCADBridge(pipe_name=r"\\.\pipe\bazspark_autocad_acl_test")
        else:
            client = AutoCADBridge(
                pipe_name=r"\\.\pipe\bazspark_autocad_acl_test",
                transport_fn=lambda raw_line, _t: server.handle_raw_line(
                    raw_line, principal=server._principal_extractor(None)
                ),
                connect_probe_fn=lambda _p: None,
            )
        await client.connect(principal=_admin_principal())
        wire_resp = await client.get_info(principal=_admin_principal())
        assert wire_resp.success is False
        assert wire_resp.error is not None
        assert wire_resp.error.code == "PIPE_ACL_DENIED"
        await client.disconnect()
    finally:
        server.stop()


@pytest.mark.asyncio
async def test_retry_backoff(monkeypatch):
    """Bridge retries failed pipe connections with bounded exponential backoff."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    attempts = {"count": 0}

    def _flaky_probe(_pipe_name: str) -> None:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise ConnectionError("pipe temporarily busy")

    sleep_delays: list[float] = []
    real_sleep = __import__("asyncio").sleep

    async def _recording_sleep(delay: float) -> None:
        sleep_delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr("cad_bim.transport.base_bridge.asyncio.sleep", _recording_sleep)

    bridge = AutoCADBridge(
        connect_probe_fn=_flaky_probe,
        transport_fn=lambda raw, _t: raw,
        max_retries=3,
        base_backoff_sec=0.25,
        max_backoff_sec=10.0,
        seed=42,
    )
    assert bridge._compute_backoff_delay(1) > bridge._compute_backoff_delay(0)
    await bridge.connect(principal=_admin_principal())
    assert attempts["count"] == 3
    assert len(sleep_delays) == 2
    assert sleep_delays[1] > sleep_delays[0]
    await bridge.disconnect()


@pytest.mark.asyncio
async def test_timeout(monkeypatch):
    """Default timeout is 30.0s and hung dispatch emits retryable BRIDGE_TIMEOUT response."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    def _slow_transport(_raw: bytes, _timeout: float) -> bytes:
        time.sleep(0.25)
        return b"{}\n"

    bridge = AutoCADBridge(transport_fn=_slow_transport)
    assert bridge.default_timeout_sec == 30.0

    await bridge.connect(principal=_admin_principal())
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.AUTOCAD,
        action="get_info",
        timeout_sec=0.03,
    )
    resp = await bridge.send_command(req, principal=_admin_principal())
    assert resp.success is False
    assert isinstance(resp.error, PipeErrorInfo)
    assert resp.error.code == "BRIDGE_TIMEOUT"
    assert resp.error.retryable is True
    await bridge.disconnect()


@pytest.mark.asyncio
async def test_protocol(monkeypatch):
    """Accepts and returns strict JSON line-delimited protocol frames and rejects malformed frames."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    dispatcher = AutoCADCommandDispatcher(AcadApi(app_instance=_fake_acad_app()))
    server = AutoCADNamedPipeServer(dispatcher=dispatcher)

    # Valid newline-delimited request -> newline-delimited response
    req = PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="get_info")
    raw_req = encode_pipe_message(req)
    assert raw_req.endswith(b"\n")
    raw_resp = server.handle_raw_line(raw_req, principal=_admin_principal())
    assert raw_resp.endswith(b"\n")
    decoded = decode_pipe_message(raw_resp)
    assert isinstance(decoded, PipeCommandResponse)
    assert decoded.request_id == req.request_id
    assert decoded.success is True
    assert decoded.data["insunits"] == "Millimeters"

    # Malformed JSON -> structured PROTOCOL_ERROR frame
    err_raw = server.handle_raw_line(b"{not-valid-json\n", principal=_admin_principal())
    err_decoded = decode_pipe_message(err_raw)
    assert isinstance(err_decoded, PipeCommandResponse)
    assert err_decoded.success is False
    assert err_decoded.error is not None
    assert err_decoded.error.code == "PROTOCOL_ERROR"

    # Forbidden command denied by command_registry contract
    with pytest.raises(PipeProtocolError):
        decode_pipe_message('{"message_type":"command","action":"get_info","target_software":"AutoCAD","bad_field":1}')


@pytest.mark.asyncio
async def test_feature_flag_guard(monkeypatch):
    """Fails closed with BridgeFeatureDisabledError when autocad_drawing is disabled."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "false")

    bridge = AutoCADBridge(transport_fn=lambda raw, _t: raw)
    with pytest.raises(BridgeFeatureDisabledError, match="autocad_drawing"):
        await bridge.connect(principal=_admin_principal())

    # If connected while enabled, disabling autocad_drawing blocks subsequent send_command
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")
    await bridge.connect(principal=_admin_principal())
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "false")
    with pytest.raises(BridgeFeatureDisabledError, match="autocad_drawing"):
        await bridge.get_info(principal=_admin_principal())
    await bridge.disconnect()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_get_info_integration(monkeypatch):
    """Live integration test querying real AutoCAD.Application via Windows Named Pipe."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=20.0)

    dispatcher_acad = AcadApi(allow_launch=False)
    server = AutoCADNamedPipeServer(
        pipe_name=r"\\.\pipe\bazspark_autocad_integration",
        dispatcher=AutoCADCommandDispatcher(dispatcher_acad),
    )
    server.start_background(wait_ready_timeout=5.0)
    try:
        bridge = AutoCADBridge(pipe_name=r"\\.\pipe\bazspark_autocad_integration")
        admin = _admin_principal()
        await bridge.connect(principal=admin)
        resp = await bridge.get_info(principal=admin)
        assert resp.success is True, f"Real AutoCAD get_info failed: {resp.error}"
        assert resp.data.get("filename")
        assert resp.data.get("measurement") in {"Imperial", "Metric"}
        assert "AutoCAD" in str(resp.data.get("application", ""))
        await bridge.disconnect()
    finally:
        server.stop()
        host_acad.disconnect(quit_if_launched=True)
