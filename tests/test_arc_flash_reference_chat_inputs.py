"""tests/test_arc_flash_reference_chat_inputs.py — the reference path from the chat and the API
with a TEST flag and a TEST approval record: the values are IEEE 1584-2018 Annex D.1 and D.2,
an input the user did not give is asked for by name, and the clearing times of the governing
case and of both cases are shown.

Owner item 3b-3d (2027-01-02). The record is test data: it approves nothing and names no
engineer; the flag and the record exist only in these tests.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from fault_analysis.arc_flash_reference import calculate_reference_arc_flash, reference_result_dict
from tests.test_arc_flash_reference_consumers import _patch_pilot_store
from tests.test_arc_flash_reference_path import D1, D2, FLAG_ENV, RECORD_ENV, _record

CAL = 4.184  # J/cm² per cal/cm²
# The study runs on a project network like every other study (guard A07: a missing network is
# asked for, never assumed); the IEEE 1584 inputs are separate and explicit.
NETWORK = {
    "base_mva": 100.0,
    "buses": [{"bus_id": 1, "name": "Bus-1", "base_kv": 4.16, "bus_type": "slack"}],
    "lines": [],
}


@pytest.fixture
def reference_open(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


def _pairs(params: dict[str, Any], skip: str | None = None) -> str:
    lines = ["Run the arc flash study with these inputs:", "شغّل دراسة الوميض القوسي بهذه المدخلات:"]
    for key, value in params.items():
        if key != skip:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


# ── the values: Annex D.1 and D.2 through the real orchestrator ─────────────────


def test_annex_d1_from_the_chat_with_the_test_flag_and_record(reference_open, monkeypatch):
    from engine.unified_chat_core import UniversalSessionContext, dispatch_chat_to_orchestrator

    _patch_pilot_store(monkeypatch, {("lead-1", "t-1", "arc_flash")})
    out = asyncio.run(
        dispatch_chat_to_orchestrator(
            prompt=_pairs(D1),
            context=UniversalSessionContext(session_id="s", tenant_id="t-1", user_id="lead-1", user_role="lead_engineer"),
            study_type="arc_flash",
            system_data=NETWORK,
        )
    )
    assert out["orchestrated"] is True, out
    data = out["result"]["data"]
    assert data["model_type"] == "ieee1584_2018_reference"
    assert data["incident_energy_at_full_arc_current"] == pytest.approx(12.152 / CAL, abs=2e-3)  # D.32
    assert data["incident_energy_at_reduced_arc_current"] == pytest.approx(13.343 / CAL, abs=2e-3)  # D.62
    assert data["governing_case"] == "reduced"
    # owner item 3c: the governing case's time and both cases' times
    assert data["clearing_time_governing_ms"] == pytest.approx(223.0)
    assert data["clearing_time_full_ms"] == pytest.approx(197.0)
    assert data["clearing_time_reduced_ms"] == pytest.approx(223.0)
    text = json.dumps(out)
    assert "ppe_category" not in text.replace('"ppe_category": null', "")


def test_annex_d2_from_the_chat(reference_open, monkeypatch):
    from engine.unified_chat_core import UniversalSessionContext, dispatch_chat_to_orchestrator

    _patch_pilot_store(monkeypatch, {("lead-1", "t-1", "arc_flash")})
    out = asyncio.run(
        dispatch_chat_to_orchestrator(
            prompt=_pairs(D2),
            context=UniversalSessionContext(session_id="s", tenant_id="t-1", user_id="lead-1", user_role="lead_engineer"),
            study_type="arc_flash",
            system_data=NETWORK,
        )
    )
    assert out["orchestrated"] is True, out
    data = out["result"]["data"]
    assert data["incident_energy_cal_cm2"] == pytest.approx(53.156 / CAL, abs=2e-3)
    assert data["arc_flash_boundary_mm"] == pytest.approx(2669, abs=1)
    assert data["governing_case"] == "reduced"
    assert data["clearing_time_governing_ms"] == pytest.approx(data["clearing_time_reduced_ms"])


def test_annex_d1_through_the_studies_api(reference_open, client, monkeypatch):
    from tests.test_arc_flash_reference_consumers import ADMIN_TENANT, _auth_headers

    _patch_pilot_store(monkeypatch, {("test-admin-id", ADMIN_TENANT, "arc_flash")})
    resp = client.post("/api/v1/studies/run", headers=_auth_headers(), json={"study_type": "arc_flash", "parameters": D1})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    data = body.get("result") if isinstance(body.get("result"), dict) else body
    assert data["incident_energy_at_full_arc_current"] == pytest.approx(12.152 / CAL, abs=2e-3)
    assert data["governing_case"] == "reduced"
    assert data["clearing_time_governing_ms"] == pytest.approx(223.0)
    assert data["clearing_time_full_ms"] == pytest.approx(197.0)
    assert data["clearing_time_reduced_ms"] == pytest.approx(223.0)


# ── an input the user did not give is asked for by name ───────────────────────


def test_a_missing_input_is_asked_for_by_name_from_the_chat(reference_open, monkeypatch):
    from engine.unified_chat_core import UniversalSessionContext, dispatch_chat_to_orchestrator

    _patch_pilot_store(monkeypatch, {("lead-1", "t-1", "arc_flash")})
    out = asyncio.run(
        dispatch_chat_to_orchestrator(
            prompt=_pairs(D1, skip="working_distance_mm"),
            context=UniversalSessionContext(session_id="s", tenant_id="t-1", user_id="lead-1", user_role="lead_engineer"),
            study_type="arc_flash",
            system_data=NETWORK,
        )
    )
    assert out["orchestrated"] is False
    assert out["missing_fields"] == ["working_distance_mm"]
    assert "working_distance_mm" in out["reason"] and "no value is assumed" in out["reason"]
    assert "result" not in out


def test_the_stream_disambiguation_lists_the_missing_inputs(reference_open):
    from engine.unified_chat_core import validate_study_inputs_zero_guessing

    request = validate_study_inputs_zero_guessing("arc_flash", NETWORK, prompt="arc flash\nvoltage_kv: 4.16\nworking_distance_mm: 914")
    assert request is not None
    assert request.missing_fields == [
        "bolted_fault_current_ka",
        "arc_gap_mm",
        "electrode_config",
        "arc_duration_sec",
        "clearing_time_reduced_s",
    ]
    assert any("تيار القصر" in q for q in request.questions)
    assert validate_study_inputs_zero_guessing("arc_flash", NETWORK, prompt=_pairs(D1)) is None


def test_the_network_is_never_assumed(reference_open):
    """Guard A07 holds for the reference path too: without a project network nothing runs."""
    from engine.unified_chat_core import (
        UniversalSessionContext,
        dispatch_chat_to_orchestrator,
        validate_study_inputs_zero_guessing,
    )

    without_network = validate_study_inputs_zero_guessing("arc_flash", None, prompt=_pairs(D1))
    assert without_network is not None and without_network.missing_fields == ["system_data"]
    without_buses = validate_study_inputs_zero_guessing("arc_flash", {"buses": []}, prompt=_pairs(D1))
    assert without_buses is not None and without_buses.missing_fields == ["system_data.buses"]
    both_missing = validate_study_inputs_zero_guessing("arc_flash", None, prompt="arc flash\nvoltage_kv: 4.16")
    assert both_missing.missing_fields[0] == "system_data" and "arc_gap_mm" in both_missing.missing_fields

    out = asyncio.run(
        dispatch_chat_to_orchestrator(
            prompt=_pairs(D1),
            context=UniversalSessionContext(session_id="s", tenant_id="t-1", user_id="lead-1", user_role="lead_engineer"),
            study_type="arc_flash",
            system_data=None,
        )
    )
    assert out["orchestrated"] is False and "INSUFFICIENT_DATA" in out["reason"]
    assert "result" not in out


def test_nothing_is_read_from_free_text():
    from engine.unified_chat_core import extract_arc_flash_params

    assert extract_arc_flash_params("run arc flash at 4.16 kV with 15 kA and a gap of 104 mm") == {}
    # milliseconds and seconds are the same value whatever the field's unit
    assert extract_arc_flash_params("clearing_time_reduced_s: 223 ms") == {"clearing_time_reduced_s": 0.223}
    assert extract_arc_flash_params("clearing_time_reduced_ms: 0.223 s") == {"clearing_time_reduced_s": 0.223}
    assert extract_arc_flash_params("electrode_config: VCB\nenclosure_type: صندوق") == {"electrode_config": "VCB", "enclosure_type": "box"}
    assert extract_arc_flash_params("electrode_config: whatever") == {}  # unknown values are not passed on


# ── the durations in the result vocabulary and in the chat line ────────────────


def test_the_reference_result_names_the_governing_clearing_time():
    result = calculate_reference_arc_flash(D1)
    assert result["clearing_time_governing_ms"] == pytest.approx(223.0) == result["clearing_time_reduced_ms"]
    assert result["cases"]["reduced"]["clearing_time_ms"] == pytest.approx(223.0)
    assert reference_result_dict is not None


def test_the_chat_line_shows_the_governing_time_and_both_cases(reference_open):
    from engine.unified_chat_core import _format_arc_flash_validation_line

    data = calculate_reference_arc_flash(D1)
    line = _format_arc_flash_validation_line(data)
    assert "governing reduced case" in line and "223" in line
    assert "full 197" in line and "reduced 223" in line


def test_the_result_vocabulary_keeps_the_three_durations():
    result = calculate_reference_arc_flash(D2)
    assert "clearing_time_governing_ms" in result and "clearing_time_full_ms" in result and "clearing_time_reduced_ms" in result
