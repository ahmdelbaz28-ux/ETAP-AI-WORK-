"""tests/test_release_package_gates.py — Verification for Release Package P1, P2 & P6."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _build_studies_client():
    from api.dependencies import (
        CurrentUser,
        get_api_key,
        get_optional_current_user_from_header,
    )
    from api.studies import router as studies_router

    app = FastAPI()
    app.include_router(studies_router)
    app.dependency_overrides[get_api_key] = lambda: ""
    app.dependency_overrides[get_optional_current_user_from_header] = lambda: CurrentUser(
        user_id="rel-eng",
        username="rel-eng",
        email="rel-eng@etap.local",
        tenant_id="rel-tenant",
        role="engineer",
    )
    return TestClient(app)


@pytest.mark.parametrize("study_type", ["harmonic_analysis", "motor_starting", "cable_sizing"])
def test_phase1_feature_flags_enabled_and_studies_run_not_403(study_type: str):
    from api.feature_flags import DEFAULT_FEATURE_FLAGS, is_strict_feature_enabled
    from core_model.specs import StudyResult

    assert DEFAULT_FEATURE_FLAGS[study_type]["enabled"] is True
    assert DEFAULT_FEATURE_FLAGS[study_type]["status"] == "ga"
    assert DEFAULT_FEATURE_FLAGS[study_type]["rollout_percentage"] == 100
    assert is_strict_feature_enabled(study_type) is True

    client = _build_studies_client()
    fake_res = SimpleNamespace(
        status="completed",
        success=True,
        errors=[],
        to_study_result=lambda: StudyResult(
            study_type=study_type,
            status="completed",
            success=True,
            data={"ok": True},
            results={"ok": True},
        ),
    )
    with patch("api.studies.get_execution_orchestrator") as mock_orch:
        mock_orch.return_value = SimpleNamespace(execute=AsyncMock(return_value=fake_res))
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": study_type,
                "system": {"buses": [{"bus_id": 1, "base_kv": 13.8}]},
                "parameters": {},
            },
        )
    assert resp.status_code != 403
    assert resp.status_code == 200


def test_arc_flash_study_response_includes_mandatory_pe_disclaimer():
    from core_model.specs import StudyResult

    client = _build_studies_client()
    fake_res = SimpleNamespace(
        status="completed",
        success=True,
        errors=[],
        to_study_result=lambda: StudyResult(
            study_type="arc_flash",
            status="completed",
            success=True,
            data={"incident_energy_cal_per_cm2": 6.4},
            results={"incident_energy_cal_per_cm2": 6.4},
        ),
    )
    with patch("api.studies.get_execution_orchestrator") as mock_orch:
        mock_orch.return_value = SimpleNamespace(execute=AsyncMock(return_value=fake_res))
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "arc_flash",
                "system": {"buses": [{"bus_id": 1, "base_kv": 0.48}]},
                "parameters": {},
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    expected_prefix = "SAFETY WARNING: Arc flash incident energy values are calculated strictly per IEEE 1584-2018."
    assert body["disclaimer"].startswith(expected_prefix)
    assert "NFPA 70E" in body["disclaimer"]


@pytest.mark.asyncio
async def test_load_test_harness_protection_mode_enforces_4_and_rejects_46():
    from scripts.load_test_harness import run_harness

    report = await run_harness(concurrency=50, elevate_limits=False, simulated_study_delay_sec=0.3)
    assert report["succeeded_200"] == 4
    assert report["rate_limited_429"] == 46
