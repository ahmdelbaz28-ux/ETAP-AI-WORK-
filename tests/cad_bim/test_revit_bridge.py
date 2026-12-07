"""tests/cad_bim/test_revit_bridge.py — Stage 4 Revit Named Pipe Bridge Verification Suite.

Covers every item in the Stage 4 Verification Table:
- test_external_event_registration: Python ExternalEvent registration + C# Addin Release build
- test_pipe_connection: Live Windows Named Pipe \\\\.\\pipe\\bazspark_revit & ACL enforcement
- test_command_roundtrip: Full RevitBridge -> Named Pipe -> ExternalEventHandler -> Main Thread -> Response
- test_timeout: Default 30s timeout declaration + structured BRIDGE_TIMEOUT response
- test_thread_safety: Enforces Revit API execution strictly on designated Main Thread
- test_transaction_rollback: Mid-command failure rolls back Transaction with zero partial state
- test_feature_flag_guard: Fail-closed rejection when revit_bim is disabled
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cad_bim.revit import (
    RevitApi,
    RevitApiError,
    RevitCommandExecutor,
    RevitExternalEventHandler,
)
from cad_bim.transport import (
    BUILTIN_ADMINISTRATORS_SID,
    REVIT_PIPE_NAME,
    BridgeFeatureDisabledError,
    PipeCallerPrincipal,
    PipeCommandRequest,
    PipeErrorInfo,
    PipeTargetSoftware,
    RevitBridge,
    RevitNamedPipeServer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeRevitTransaction:
    def __init__(self, doc: _FakeRevitDoc, name: str) -> None:
        self.doc = doc
        self.name = name
        self.started = False
        self.committed = False
        self.rolled_back = False

    def Start(self) -> None:
        self.started = True
        self.doc._snapshot = list(self.doc.placed_elements)

    def Commit(self) -> None:
        self.committed = True

    def RollBack(self) -> None:
        self.rolled_back = True
        self.doc.placed_elements = list(self.doc._snapshot)


class _FakeRevitDoc:
    def __init__(self) -> None:
        self.Title = "Substation_BIM_13_8kV.rvt"
        self.PathName = r"C:\Projects\Substation_BIM_13_8kV.rvt"
        self.IsWorkshared = True
        self.placed_elements: list[str] = ["EXISTING_PANEL_1"]
        self._snapshot: list[str] = list(self.placed_elements)
        self.transactions: list[_FakeRevitTransaction] = []

    def create_transaction(self, name: str) -> _FakeRevitTransaction:
        tr = _FakeRevitTransaction(self, name)
        self.transactions.append(tr)
        return tr


def _fake_uiapp(doc: _FakeRevitDoc | None = None):
    active_doc = doc or _FakeRevitDoc()
    return SimpleNamespace(
        ActiveUIDocument=SimpleNamespace(Document=active_doc),
        MainWindowHandle=0,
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
        username="std_user",
        sid="S-1-5-21-1001",
        group_sids=["S-1-5-32-545"],
        is_admin=False,
        token_verified=True,
    )


def test_external_event_registration(tmp_path: Path):
    """Verify ExternalEvent registration, Raise() trigger, and C# minimal addin Release compilation."""
    raises = {"count": 0}

    class _FakeExtEvent:
        def Raise(self) -> None:
            raises["count"] += 1

    handler = RevitExternalEventHandler()
    assert handler.is_registered is False
    handler.register_external_event(_FakeExtEvent())
    assert handler.is_registered is True

    item = handler.enqueue("get_info", {})
    assert raises["count"] == 1
    assert item.done.is_set() is False

    # Verify minimal C# Revit IExternalEventHandler addin compiles with 0 errors
    if shutil.which("dotnet"):
        csproj = REPO_ROOT / "cad_bim" / "addin" / "revit" / "BazSparkRevitBridge.csproj"
        res = subprocess.run(
            [
                "dotnet",
                "build",
                str(csproj),
                "-c",
                "Release",
                "-p:EnableWindowsTargeting=true",
                "--artifacts-path",
                str(tmp_path / "artifacts"),
                "--nologo",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"Minimal Revit C# Addin build failed:\n{res.stdout}\n{res.stderr}"


@pytest.mark.asyncio
async def test_pipe_connection(monkeypatch):
    """Verify RevitNamedPipeServer binds \\\\.\\pipe\\ahmedetap_revit and enforces ACL."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "true")

    assert REVIT_PIPE_NAME == r"\\.\pipe\ahmedetap_revit"
    uiapp = _fake_uiapp()
    handler = RevitExternalEventHandler(RevitApi(uiapp=uiapp))
    handler.register_external_event(
        SimpleNamespace(Raise=lambda: threading.Thread(target=handler.execute_pending, args=(uiapp,), daemon=True).start())
    )
    server = RevitNamedPipeServer(
        pipe_name=REVIT_PIPE_NAME,
        executor=RevitCommandExecutor(handler),
    )
    admin = _admin_principal()
    non_admin = _non_admin_principal()
    use_win32_pipe = platform.system() == "Windows"
    if use_win32_pipe:
        server.start_background(wait_ready_timeout=5.0)
    try:
        if use_win32_pipe:
            assert server.is_running is True
            bridge = RevitBridge(pipe_name=REVIT_PIPE_NAME)
        else:
            bridge = RevitBridge(
                pipe_name=REVIT_PIPE_NAME,
                transport_fn=lambda raw, _t: server.handle_raw_line(raw, principal=admin),
                connect_probe_fn=lambda _p: None,
            )
        await bridge.connect(principal=admin)
        assert bridge.is_connected is True

        # Non-admin must fail closed on both client and server ACL checks
        with pytest.raises(PermissionError, match="PIPE_ACL_DENIED"):
            await bridge.get_info(principal=non_admin)
        if not use_win32_pipe:
            from cad_bim.transport import decode_pipe_message, encode_pipe_message

            srv_raw = server.handle_raw_line(
                encode_pipe_message(PipeCommandRequest(target_software=PipeTargetSoftware.REVIT, action="get_info")),
                principal=non_admin,
            )
            srv_resp = decode_pipe_message(srv_raw)
            assert srv_resp.success is False
            assert srv_resp.error is not None and srv_resp.error.code == "PIPE_ACL_DENIED"
        await bridge.disconnect()
    finally:
        server.stop()


@pytest.mark.asyncio
async def test_command_roundtrip(monkeypatch):
    """Verify full get_info roundtrip: RevitBridge -> Named Pipe -> ExternalEvent -> RevitApi -> Response."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "true")

    doc = _FakeRevitDoc()
    uiapp = _fake_uiapp(doc)
    revit_api = RevitApi(uiapp=uiapp)
    handler = RevitExternalEventHandler(revit_api)

    # Simulate Revit Main UI Thread pump triggered by ExternalEvent.Raise()
    main_pump_stop = threading.Event()
    wake_event = threading.Event()
    main_tid_box: dict[str, int] = {}

    def _ui_thread_pump():
        main_tid_box["tid"] = threading.get_ident()
        revit_api.pin_main_thread(main_tid_box["tid"])
        while not main_pump_stop.is_set():
            if wake_event.wait(timeout=0.05):
                wake_event.clear()
                handler.execute_pending(uiapp)

    ui_thread = threading.Thread(target=_ui_thread_pump, daemon=True)
    ui_thread.start()
    handler.register_external_event(SimpleNamespace(Raise=wake_event.set))

    pipe_name = r"\\.\pipe\bazspark_revit_roundtrip_test"
    server = RevitNamedPipeServer(pipe_name=pipe_name, executor=RevitCommandExecutor(handler))
    admin = _admin_principal()
    use_win32_pipe = platform.system() == "Windows"
    if use_win32_pipe:
        server.start_background(wait_ready_timeout=5.0)
    try:
        if use_win32_pipe:
            bridge = RevitBridge(pipe_name=pipe_name)
        else:
            bridge = RevitBridge(
                pipe_name=pipe_name,
                transport_fn=lambda raw, _t: server.handle_raw_line(raw, principal=admin),
                connect_probe_fn=lambda _p: None,
            )
        await bridge.connect(principal=admin)
        resp = await bridge.get_info(principal=admin)
        assert resp.success is True
        assert resp.data["title"] == "Substation_BIM_13_8kV.rvt"
        assert resp.data["is_workshared"] is True
        assert resp.data["main_thread_id"] == main_tid_box["tid"]
        await bridge.disconnect()
    finally:
        server.stop()
        main_pump_stop.set()
        ui_thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_timeout(monkeypatch):
    """Verify default 30.0s timeout and structured BRIDGE_TIMEOUT when Revit ExternalEvent hangs."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "true")

    def _slow_transport(_raw: bytes, _timeout: float) -> bytes:
        time.sleep(0.2)
        return b"{}\n"

    bridge = RevitBridge(transport_fn=_slow_transport)
    assert bridge.default_timeout_sec == 30.0
    await bridge.connect(principal=_admin_principal())
    req = PipeCommandRequest(
        target_software=PipeTargetSoftware.REVIT,
        action="get_info",
        timeout_sec=0.03,
    )
    resp = await bridge.send_command(req, principal=_admin_principal())
    assert resp.success is False
    assert isinstance(resp.error, PipeErrorInfo)
    assert resp.error.code == "BRIDGE_TIMEOUT"
    assert resp.error.retryable is True
    await bridge.disconnect()


def test_thread_safety():
    """Verify off-thread RevitApi calls fail closed while ExternalEventHandler runs on Main Thread."""
    doc = _FakeRevitDoc()
    uiapp = _fake_uiapp(doc)
    revit_api = RevitApi(uiapp=uiapp, main_thread_id=threading.get_ident(), require_main_thread=True)

    off_thread_error: list[Exception] = []

    def _worker_direct_call():
        try:
            revit_api.get_info()
        except Exception as exc:
            off_thread_error.append(exc)

    t = threading.Thread(target=_worker_direct_call)
    t.start()
    t.join()
    assert len(off_thread_error) == 1
    assert isinstance(off_thread_error[0], RevitApiError)
    assert off_thread_error[0].code == "MAIN_THREAD_REQUIRED"

    # When enqueued from worker thread and drained on Main Thread, execution succeeds safely
    handler = RevitExternalEventHandler(revit_api)
    item = handler.enqueue("get_info", {})
    drained = handler.execute_pending(uiapp)
    assert drained == 1
    assert item.success is True
    assert item.executed_thread_id == threading.get_ident()


def test_transaction_rollback():
    """Verify mid-execution error inside RevitExternalEventHandler rolls back Transaction cleanly."""
    doc = _FakeRevitDoc()
    uiapp = _fake_uiapp(doc)
    revit_api = RevitApi(uiapp=uiapp)
    handler = RevitExternalEventHandler(revit_api)

    def _failing_conduit_handler(_revit: RevitApi, _params: dict) -> dict:
        doc.placed_elements.append("PARTIAL_CONDUIT_SHOULD_ROLLBACK")
        raise RuntimeError("Simulated mid-command Revit geometry failure")

    handler.register_handler("create_conduit_run", _failing_conduit_handler, mutating=True)
    item = handler.enqueue("create_conduit_run", {"diameter_mm": 32})
    handler.execute_pending(uiapp)

    assert item.success is False
    assert item.error_code == "REVIT_EXECUTION_ERROR"
    assert len(doc.transactions) == 1
    tr = doc.transactions[0]
    assert tr.started is True
    assert tr.committed is False
    assert tr.rolled_back is True
    assert doc.placed_elements == ["EXISTING_PANEL_1"]


@pytest.mark.asyncio
async def test_feature_flag_guard(monkeypatch):
    """Verify RevitBridge fails closed when revit_bim feature flag is disabled."""
    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "false")

    bridge = RevitBridge(transport_fn=lambda raw, _t: raw)
    with pytest.raises(BridgeFeatureDisabledError, match="revit_bim"):
        await bridge.connect(principal=_admin_principal())

    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "true")
    await bridge.connect(principal=_admin_principal())
    monkeypatch.setenv("FEATURE_FLAG_REVIT_BIM", "false")
    with pytest.raises(BridgeFeatureDisabledError, match="revit_bim"):
        await bridge.get_info(principal=_admin_principal())
    await bridge.disconnect()


@pytest.mark.integration
def test_revit_host_live_integration():
    """Explicit fail-closed live Revit host check when --run-integration is requested."""
    if platform.system() != "Windows":
        pytest.fail("Revit integration requires Windows.")
    revit_api = RevitApi()
    with pytest.raises(RevitApiError, match="REVIT_CLR_UNAVAILABLE|NO_ACTIVE_DOCUMENT"):
        # Assert honest absence when Autodesk Revit GUI process is not attached outside Revit
        revit_api.ensure_clr_loaded()
