"""tests/cad_bim/test_revit_sync.py — Stage 7 RevitSyncService & Fidelity Verification Suite."""

from __future__ import annotations

import pytest

from cad_bim.revit import RevitElementDTO, RevitProjectDTO, RevitSyncService


@pytest.mark.asyncio
async def test_full_sync():
    """Verify full project sync processes valid elements, publishes events, and records history."""
    events: list[tuple[str, dict]] = []

    async def _on_event(name: str, payload: dict) -> None:
        events.append((name, payload))

    service = RevitSyncService(event_callback=_on_event)
    project = RevitProjectDTO(project_id="PROJ-REVIT-1", project_name="33/13.8kV GIS Substation")
    elements = [
        RevitElementDTO(
            id="EQ-101",
            name="Main Switchgear MV-1",
            category="Switchgear",
            parameters={
                "VoltageRating": 13800,
                "CurrentRating": 1250,
                "ShortCircuitRating": 31.5,
            },
            location={"x": 1000.0, "y": 2000.0, "z": 0.0},
        ),
        RevitElementDTO(
            id="RM-101",
            name="Switchgear Room",
            category="Rooms",
            parameters={"Area": 45.0, "Volume": 180.0, "Perimeter": 28000.0, "Level": "L0"},
        ),
    ]
    status = await service.sync_project(project, elements=elements)
    assert status.status == "completed"
    assert status.total_elements == 2
    assert status.successful_elements == 2
    assert status.failed_elements == 0
    assert status.progress == 100.0
    assert status.fidelity == "LOSSLESS"
    assert "EQ-101" in service.synced_assets
    assert any(ev == "RevitSyncCompleted" for ev, _ in events)


@pytest.mark.asyncio
async def test_incremental_sync():
    """Verify incremental_sync updates only changed delta elements cleanly."""
    service = RevitSyncService()
    delta = [
        RevitElementDTO(
            id="CONDUIT-55",
            name="Feeder Conduit C-55",
            category="Conduit",
            parameters={"Voltage": 13800, "Power": 500000, "ModelNumber": "EMT-50"},
        )
    ]
    status = await service.incremental_sync("PROJ-REVIT-1", delta)
    assert status.status == "completed"
    assert status.total_elements == 1
    assert status.successful_elements == 1
    assert service.synced_elements["CONDUIT-55"]["etap_model_type"] == "electrical"


@pytest.mark.asyncio
async def test_fidelity_tracking():
    """Verify lossless, partially lossless, lossy, and unsupported fidelity reporting."""
    service = RevitSyncService()
    proj = RevitProjectDTO(project_id="PROJ-FID", project_name="Fidelity Check")

    # 1. Missing required properties -> PARTIALLY_LOSSLESS
    partial_status = await service.sync_project(
        proj,
        elements=[
            RevitElementDTO(
                id="TX-PARTIAL",
                name="Transformer T1",
                category="Transformers",
                parameters={"Voltage": 13800},
            )
        ],
    )
    assert partial_status.fidelity == "PARTIALLY_LOSSLESS"

    # 2. Mix valid + unsupported -> LOSSY
    lossy_status = await service.sync_project(
        proj,
        elements=[
            RevitElementDTO(
                id="RM-1",
                name="Room 1",
                category="Rooms",
                parameters={"Area": 12.0, "Volume": 36.0, "Perimeter": 14000.0, "Level": "L0"},
            ),
            RevitElementDTO(id="BAD-1", name="Alien", category="UnsupportedXYZ"),
        ],
    )
    assert lossy_status.fidelity == "LOSSY"

    # 3. Empty / unsupported only -> UNSUPPORTED_MAPPING
    empty_status = await service.sync_project(proj, elements=[])
    assert empty_status.fidelity == "UNSUPPORTED_MAPPING"
