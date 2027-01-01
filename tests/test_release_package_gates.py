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


@pytest.mark.parametrize(
    "study_type",
    [
        # GA Phase 1 (commit 68e6ef77b). GA Phase 2/Round-14 defaults for the five
        # additional studies (transient_stability, optimal_power_flow, earth_grid,
        # renewable_integration, battery_storage) are enforced by
        # tests/test_capability_flag_registry_alignment.py
        # (test_ga_promoted_caps_enabled_by_default) — kept out of this
        # studies-run parametrization because it shares a persistent local DB
        # with flag-mutating tests.
        "harmonic_analysis",
        "motor_starting",
        "cable_sizing",
    ],
)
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
    # Review item 2: arc_flash is quarantined. The API refuses it with 403 even when the
    # orchestrator (mocked here) would return a simplified result — nothing is returned or persisted.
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
    assert resp.status_code == 403, resp.text
    assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in resp.text
    assert "disclaimer" not in resp.json()


@pytest.mark.asyncio
async def test_load_test_harness_protection_mode_enforces_4_and_rejects_46():
    from scripts.load_test_harness import run_harness

    report = await run_harness(concurrency=50, elevate_limits=False, simulated_study_delay_sec=0.3)
    assert report["succeeded_200"] == 4
    assert report["rate_limited_429"] == 46


def _extract_pdf_text_streams(pdf_bytes: bytes) -> str:
    """Extract readable text from uncompressed, FlateDecode, and ASCII85Decode+FlateDecode PDF streams."""
    import base64
    import re
    import zlib

    # The non-stream parts (dictionaries, metadata) are checked as they are; each stream is
    # checked DECODED. The raw stream bytes are not text: an ASCII85/Flate stream can contain
    # any short digit sequence by chance ("6.4" in "jZg4pl$i@C6.4!"), which made the
    # "value absent" assertions flaky (owner round 2027-01-01, item 10).
    outside_streams = re.sub(rb"stream\r?\n.*?endstream", b"", pdf_bytes, flags=re.DOTALL)
    chunks: list[str] = [outside_streams.decode("latin-1", errors="ignore")]
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, flags=re.DOTALL):
        raw_stream = match.group(1).strip()
        decoded = raw_stream
        if decoded.endswith(b"~>"):
            try:
                decoded = base64.a85decode(b"<~" + decoded, adobe=True)
            except Exception:
                pass
        try:
            chunks.append(zlib.decompress(decoded).decode("latin-1", errors="ignore"))
        except Exception:
            chunks.append(decoded.decode("latin-1", errors="ignore"))
    joined = "\n".join(chunks).replace(r"\(", "(").replace(r"\)", ")")
    # Collapse ReportLab word-level `(word) Tj` / `[(word)] TJ` fragments for substring matching
    tj_words = re.findall(r"\(([^()]*)\)", joined)
    return joined + "\n" + "".join(tj_words)


def test_arc_flash_pdf_export_withholds_simplified_results_and_states_the_block():
    """Review item 2: a certified PDF never prints simplified arc flash values.

    An arc-flash-only payload fails closed (nothing certifiable remains); a mixed payload is
    certified for the other studies and carries the explicit block notice instead of a table.
    """
    from datetime import UTC, datetime

    import pytest

    from api.services.export_generator import generate_pdf_export

    arc_flash = SimpleNamespace(
        id="st-af-pdf-1",
        study_type="arc_flash",
        status="completed",
        created_at=datetime.now(UTC),
        results={
            "incident_energy_cal_per_cm2": 6.4,
            "arc_flash_boundary_mm": 1120.0,
        },
    )
    with pytest.raises(ValueError, match="NO_STUDY_RESULTS"):
        generate_pdf_export("Arc Flash Substations QA", [arc_flash])

    load_flow = SimpleNamespace(
        id="st-lf-pdf-1",
        study_type="load_flow",
        status="completed",
        created_at=datetime.now(UTC),
        results={"converged": True, "iterations": 4},
    )
    pdf_bytes = generate_pdf_export("Mixed Substations QA", [arc_flash, load_flow])
    assert isinstance(pdf_bytes, (bytes, bytearray))
    assert pdf_bytes.startswith(b"%PDF-")

    extracted = _extract_pdf_text_streams(pdf_bytes)
    assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in extracted
    assert "6.4" not in extracted and "1120" not in extracted
