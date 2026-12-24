"""Stage 10 Performance Benchmarks — Pipe Latency < 100ms, DXF/PNG SLD < 2s, Capture < 500ms."""

from __future__ import annotations

import os

import platform
import time

import pytest

from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.transport.autocad_bridge import AutoCADBridge
from cad_bim.transport.autocad_named_pipe_server import AutoCADNamedPipeServer
from cad_bim.transport.named_pipe_protocol import PipeCommandRequest, PipeTargetSoftware
from cad_bim.transport.screen_capture import ScreenCapture
from cad_bim.transport.security import BUILTIN_ADMINISTRATORS_SID, PipeCallerPrincipal

_ADMIN = PipeCallerPrincipal(
    username="perf_admin",
    sid=BUILTIN_ADMINISTRATORS_SID,
    is_admin=True,
    token_verified=True,
)


def test_performance_sld_dxf_and_preview_generation_under_2s():
    """Verify full SldTranslator + DxfCloudGenerator + ServerPreviewRenderer takes < 2.0s."""
    study_data = {
        "buses": [
            {"id": f"BUS-{i}", "name": f"Bus {i}", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0}
            for i in range(1, 6)
        ],
        "branches": [
            {"id": f"FDR-{i}", "from_bus": "BUS-1", "to_bus": f"BUS-{i + 1}", "length_km": 0.4, "current_ka": 0.25}
            for i in range(1, 5)
        ],
    }

    started = time.perf_counter()
    sld_req = SldTranslator.translate_study_to_sld(
        study_run_id="PERF_SLD_01",
        study_data=study_data,
        project_name="Performance Substation",
    )
    gen = DxfCloudGenerator(dxf_version="R2018")
    dxf_bytes, _meta = gen.generate_sld_dxf_with_metadata(sld_req)
    png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes)
    elapsed_sec = time.perf_counter() - started

    assert len(dxf_bytes) > 500
    assert len(png_bytes) > 500
    assert elapsed_sec < 2.0, f"Cloud SLD pipeline took {elapsed_sec:.2f}s (>= 2.0s)"


_X_DISPLAY_AVAILABLE = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
@pytest.mark.skipif(not _X_DISPLAY_AVAILABLE, reason="cad_bim screen capture requires a display server (X11); headless CI has none")
def test_performance_screen_capture_under_500ms():
    """Verify visual capture executes cleanly under 500ms budget."""
    _ = ScreenCapture.capture_window(hwnd=None)
    started = time.perf_counter()
    b64 = ScreenCapture.capture_window(hwnd=None)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    w, h = ScreenCapture.validate_png_base64(b64)
    assert w > 0 and h > 0
    assert elapsed_ms < 500.0, f"Screen capture took {elapsed_ms:.1f}ms (>= 500ms)"


@pytest.mark.asyncio
async def test_performance_named_pipe_roundtrip_under_100ms(monkeypatch):
    """Verify local Windows Named Pipe loopback command executes in < 100ms average."""
    if platform.system() != "Windows":
        pytest.skip("Named Pipe performance check requires Windows.")

    monkeypatch.setenv("FEATURE_FLAG_CAD_DESKTOP_BRIDGE", "true")
    monkeypatch.setenv("FEATURE_FLAG_AUTOCAD_DRAWING", "true")

    from unittest.mock import MagicMock

    from cad_bim.autocad.acad_api import AcadApi
    from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher

    fake_doc = MagicMock(Name="Perf.dwg", FullName="Perf.dwg")
    dispatcher = AutoCADCommandDispatcher(
        AcadApi(app_instance=MagicMock(ActiveDocument=fake_doc, Name="AutoCAD", Version="24.0"))
    )
    pipe_name = r"\\.\pipe\ahmedetap_perf_test"
    server = AutoCADNamedPipeServer(pipe_name=pipe_name, dispatcher=dispatcher)
    server.start_background(wait_ready_timeout=5.0)
    try:
        bridge = AutoCADBridge(pipe_name=pipe_name)
        await bridge.connect(principal=_ADMIN)

        # Warm-up call
        await bridge.send_command(
            PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="get_info", params={}),
            principal=_ADMIN,
        )

        started = time.perf_counter()
        iterations = 10
        for _ in range(iterations):
            resp = await bridge.send_command(
                PipeCommandRequest(target_software=PipeTargetSoftware.AUTOCAD, action="get_info", params={}),
                principal=_ADMIN,
            )
            assert resp.success is True
        avg_ms = ((time.perf_counter() - started) * 1000.0) / iterations
        assert avg_ms < 100.0, f"Average Named Pipe round-trip was {avg_ms:.1f}ms (>= 100ms)"
        await bridge.disconnect()
    finally:
        server.stop()
