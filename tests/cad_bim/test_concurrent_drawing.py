"""Stage 10 Concurrency — Parallel Drawing Commands Serialized Safely Without Race Conditions."""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher
from cad_bim.transport.named_pipe_protocol import PipeCommandRequest, PipeTargetSoftware


@pytest.mark.asyncio
async def test_concurrent_autocad_commands_serialized_no_overlap(monkeypatch):
    """5 concurrent pipe dispatches execute mutually exclusively through AutoCADCommandDispatcher lock."""
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)

    state_lock = threading.Lock()
    in_flight = {"count": 0, "max_seen": 0, "completed": 0}

    def _slow_add_line(start, end):
        with state_lock:
            in_flight["count"] += 1
            in_flight["max_seen"] = max(in_flight["max_seen"], in_flight["count"])
        time.sleep(0.02)
        with state_lock:
            in_flight["count"] -= 1
            in_flight["completed"] += 1
        return MagicMock(Handle=f"H_{in_flight['completed']}")

    doc = MagicMock()
    ms = MagicMock()
    ms.AddLine.side_effect = _slow_add_line
    doc.ModelSpace = ms
    doc.Layers.Add.return_value = MagicMock()
    acad = AcadApi(app_instance=MagicMock(ActiveDocument=doc, Version="24.0"))
    dispatcher = AutoCADCommandDispatcher(acad_api=acad)

    requests = [
        PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="draw_line",
            params={"start_point": [float(i), 0.0, 0.0], "end_point": [float(i + 10), 0.0, 0.0]},
        )
        for i in range(5)
    ]

    responses = await asyncio.gather(*(dispatcher.dispatch(r) for r in requests))
    assert all(resp.success for resp in responses)
    assert in_flight["completed"] == 5
    assert in_flight["max_seen"] == 1, "Commands overlapped instead of being serialized by asyncio.Lock"


@pytest.mark.asyncio
async def test_concurrent_cad_drafting_agent_executions():
    """5 parallel CadDraftingAgent tasks complete independently without cross-task corruption."""
    agent = CadDraftingAgent()
    tasks = [
        EngineeringTask(
            task_id=f"conc_task_{i}",
            description=f"Concurrent SLD {i}",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "generate_sld",
                "study_run_id": f"CONC_STUDY_{i}",
                "study_data": {
                    "buses": [
                        {"id": f"B1_{i}", "name": "11kV", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": f"B2_{i}", "name": "0.4kV", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.0},
                    ],
                    "branches": [
                        {"id": f"FDR_{i}", "from_bus": f"B1_{i}", "to_bus": f"B2_{i}", "length_km": 0.3, "current_ka": 0.2}
                    ],
                },
            },
        )
        for i in range(5)
    ]

    results = await asyncio.gather(*(agent.execute(t) for t in tasks))
    assert len(results) == 5
    for idx, res in enumerate(results):
        assert res.status == AgentStatus.COMPLETED
        assert res.data["study_run_id"] == f"CONC_STUDY_{idx}"
        assert res.data["feeder_id_rendered"][f"FDR_{idx}"] is True
