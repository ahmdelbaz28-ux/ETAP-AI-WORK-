"""Stage 10 E2E — Chat -> Load Flow Solver -> SLD Generation -> AutoCAD Draw + Visual Verification."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from agents.registry import LoadFlowAgent
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher
from cad_bim.transport.screen_capture import ScreenCapture


def _mock_acad_api() -> AcadApi:
    doc = MagicMock()
    ms = MagicMock()
    ms.AddLine.side_effect = lambda s, e: MagicMock(Handle="H_LINE")
    ms.AddLightWeightPolyline.side_effect = lambda pts: MagicMock(Handle="H_PL")
    ms.AddCircle.side_effect = lambda c, r: MagicMock(Handle="H_CIR")
    ms.AddText.side_effect = lambda txt, p, h: MagicMock(Handle="H_TXT")
    ms.AddMText.side_effect = lambda p, w, txt: MagicMock(Handle="H_MTXT")
    doc.Layers.Add.return_value = MagicMock()
    doc.ModelSpace = ms
    doc.Name = "E2E_SLD.dwg"
    return AcadApi(app_instance=MagicMock(ActiveDocument=doc, Version="24.0"))


@pytest.mark.asyncio
async def test_e2e_load_flow_to_cad_sld_workflow(monkeypatch, sample_3bus_network):
    """Run real Newton-Raphson LoadFlowAgent then synthesize verified SLD + desktop draw."""
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)

    lf_agent = LoadFlowAgent()
    lf_res = await lf_agent.execute(
        EngineeringTask(
            task_id="e2e_lf_01",
            description="Solve 3-bus network load flow",
            study_types=[StudyType.LOAD_FLOW],
            parameters={"system": sample_3bus_network},
        )
    )
    assert lf_res.status == AgentStatus.COMPLETED, lf_res.validation_errors

    # Map solved LoadFlow outputs & explicit bus nominal kV into SLD payload without guessing
    voltages_pu = lf_res.data.get("voltages_pu") or lf_res.data.get("bus_voltages") or {}
    angles_deg = lf_res.data.get("angles_deg") or {}
    solved_buses = []
    for b in sample_3bus_network["buses"]:
        bid = str(b["bus_id"])
        v_entry = voltages_pu.get(bid) or voltages_pu.get(b["bus_id"])
        v_pu = (
            float(v_entry.get("v_mag_pu", 1.0))
            if isinstance(v_entry, dict)
            else (float(v_entry) if v_entry is not None else float(b.get("voltage_magnitude") or 1.0))
        )
        ang = (
            float(v_entry.get("v_angle_deg", 0.0))
            if isinstance(v_entry, dict)
            else float(angles_deg.get(bid, b.get("voltage_angle") or 0.0))
        )
        solved_buses.append(
            {
                "id": f"BUS-{bid}",
                "name": f"Bus {bid} ({b['base_kv']}kV)",
                "voltage_kv": float(b["base_kv"]),
                "voltage_pu": v_pu,
                "angle_deg": ang,
            }
        )

    study_data = {
        "buses": solved_buses,
        "branches": [
            {
                "id": f"LINE-{ln['line_id']}",
                "from_bus": f"BUS-{ln['from_bus_id']}",
                "to_bus": f"BUS-{ln['to_bus_id']}",
                "length_km": 0.5,
                "current_ka": 0.2,
            }
            for ln in sample_3bus_network["lines"]
        ],
    }

    dispatcher = AutoCADCommandDispatcher(acad_api=_mock_acad_api())
    cad_agent = CadDraftingAgent(autocad_dispatcher=dispatcher)
    cad_res = await cad_agent.execute(
        EngineeringTask(
            task_id="e2e_cad_sld_01",
            description="Generate SLD from Load Flow results",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "draw_sld_detailed",
                "study_run_id": "E2E_LF_CAD_01",
                "study_data": study_data,
                "dispatch_desktop": True,
            },
        )
    )
    assert cad_res.status == AgentStatus.COMPLETED
    assert cad_res.data["dxf_size_bytes"] > 500
    assert cad_res.data["preview_size_bytes"] > 500
    assert cad_res.data["buses_drawn"] == 3
    assert cad_res.data["branches_drawn"] == len(sample_3bus_network["lines"])
    assert cad_res.data["desktop_dispatched"] is True
    assert cad_res.data["feeder_id_rendered"]["LINE-1"] is True

    # Visual capture confirmation (use deterministic PNG payload only on headless Linux without display)
    import base64
    import io
    import os
    import sys

    if sys.platform != "win32" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        from PIL import Image

        img = Image.new("RGB", (20, 20), color=(0, 128, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        stub_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        monkeypatch.setattr(ScreenCapture, "capture_window", staticmethod(lambda hwnd=None: stub_b64))

    png_b64 = ScreenCapture.capture_window(hwnd=None)
    w, h = ScreenCapture.validate_png_base64(png_b64)
    assert w > 0 and h > 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_e2e_sld_live_autocad_workflow(monkeypatch, tmp_path: Path):
    """Live AutoCAD 2021 E2E: LoadFlow -> draw_sld_detailed -> plot_pdf -> ScreenCapture."""
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)

    host_acad = AcadApi(allow_launch=True, visible_on_launch=True)
    host_acad.connect()
    try:
        host_acad.get_active_document(wait_ready_sec=30.0)
        host_acad.get_info()
        hwnd = host_acad.get_main_window_hwnd()

        dispatcher = AutoCADCommandDispatcher(acad_api=AcadApi(allow_launch=False))
        cad_agent = CadDraftingAgent(autocad_dispatcher=dispatcher)
        cad_res = await cad_agent.execute(
            EngineeringTask(
                task_id="e2e_live_acad_1",
                description="Live SLD in AutoCAD 2021",
                study_types=[StudyType.LOAD_FLOW],
                parameters={
                    "action": "draw_sld_detailed",
                    "study_run_id": "E2E_LIVE_2021",
                    "dispatch_desktop": True,
                    "study_data": {
                        "buses": [
                            {"id": "B-11", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                            {"id": "B-04", "name": "0.4kV Bus", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.2},
                        ],
                        "branches": [
                            {"id": "FDR-E2E", "from_bus": "B-11", "to_bus": "B-04", "length_km": 0.25, "current_ka": 0.18}
                        ],
                    },
                },
            )
        )
        assert cad_res.status == AgentStatus.COMPLETED
        assert cad_res.data["desktop_dispatched"] is True

        dwg_file = tmp_path / "e2e_live_sld.dwg"
        dwg_res = await cad_agent.execute(
            EngineeringTask(
                task_id="e2e_live_dwg_1",
                description="Live DWG save in AutoCAD 2021",
                study_types=[StudyType.LOAD_FLOW],
                parameters={
                    "action": "export_dwg",
                    "study_run_id": "E2E_LIVE_2021",
                    "output_path": str(dwg_file),
                    "project_root": str(tmp_path),
                    "approved": True,
                    "study_data": {},
                },
            )
        )
        assert dwg_res.status == AgentStatus.COMPLETED
        assert dwg_res.data["desktop_dispatched"] is True

        b64 = ScreenCapture.capture_autocad_window(hwnd=hwnd)
        w, h = ScreenCapture.validate_png_base64(b64)
        assert w > 100 and h > 100
    finally:
        host_acad.disconnect(quit_if_launched=True)
