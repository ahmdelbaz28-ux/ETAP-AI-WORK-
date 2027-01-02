"""tests/test_arc_flash_reference_path.py — the IEEE 1584-2018 reference path and its gate.

Owner round 4 (Arc Flash). The reference path (``fault_analysis/arc_flash_reference.py``) is the
vendored reference at ``2a4bd82`` through the strict binding layer. It is CLOSED by default: it
opens only when the flag ``arc_flash_ieee1584_reference`` is strictly enabled AND a valid approval
record of a protection engineer is present. While it is closed every arc flash path behaves as
before (the simplified model stays quarantined); when it is open every calculation path returns
the reference result — both arcing-current cases, the higher incident energy governs, no PPE
category — and refuses any missing input instead of defaulting it.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import fault_analysis.arc_flash_reference as ref
from engine import arc_flash_policy as policy

#: Annex D.2 (IEEE 1584-2018): 0.48 kV, VCB, 32 mm gap, 609.6 mm working distance, 45 kA.
D2: dict[str, Any] = {
    "voltage_kv": 0.48,
    "bolted_fault_current_ka": 45.0,
    "electrode_config": "VCB",
    "arc_gap_mm": 32.0,
    "working_distance_mm": 609.6,
    "enclosure_type": "box",
    "enclosure_width_mm": 610.0,
    "enclosure_height_mm": 610.0,
    "enclosure_depth_mm": 254.0,
    "arc_duration_sec": 0.0613,
    "clearing_time_reduced_s": 0.319,
}
#: Annex D.1: 4.16 kV, VCB, 104 mm gap, 914.4 mm working distance, 15 kA.
D1: dict[str, Any] = {
    "voltage_kv": 4.16,
    "bolted_fault_current_ka": 15.0,
    "electrode_config": "VCB",
    "arc_gap_mm": 104.0,
    "working_distance_mm": 914.4,
    "enclosure_type": "box",
    "enclosure_width_mm": 762.0,
    "enclosure_height_mm": 1143.0,
    "enclosure_depth_mm": 508.0,
    "arc_duration_sec": 0.197,
    "clearing_time_reduced_s": 0.223,
}

FLAG_ENV = "FEATURE_FLAG_ARC_FLASH_IEEE1584_REFERENCE"
RECORD_ENV = "ARC_FLASH_REFERENCE_APPROVAL_JSON"


def _record(**changes: Any) -> dict[str, Any]:
    """A structurally valid record. It is TEST DATA: it approves nothing and names no engineer."""
    record: dict[str, Any] = {
        "standard": "IEEE 1584-2018",
        "reference": {"source": "github.com/LiaungYip/arcflash", "commit": ref.REFERENCE_COMMIT},
        "engineer": {
            "name": "TEST DATA — not an approval",
            "licence_id": "TEST-DATA",
            "role": "TEST DATA — protection engineer",
            "jurisdiction": "TEST DATA",
        },
        "approval": {
            "approved_on": datetime.now(UTC).date().isoformat(),
            "etap_version": "TEST DATA",
            "cases_compared": 3,
            "accepted_tolerance": 0.05,
            "max_relative_difference": 0.01,
            "statement": "TEST DATA — this record approves nothing.",
        },
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(record.get(key), dict):
            record[key].update(value)
        else:
            record[key] = value
    return record


@pytest.fixture
def reference_open(monkeypatch: pytest.MonkeyPatch):
    """Flag strictly enabled and a valid (test) record present."""
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


@pytest.fixture
def reference_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(FLAG_ENV, raising=False)
    monkeypatch.delenv(RECORD_ENV, raising=False)
    monkeypatch.setenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", str(Path(__file__).parent / "no-such-record.json"))


def _reference_payload(**params: Any) -> dict[str, Any]:
    return ref.calculate_reference_arc_flash({**D2, **params})


# ── the gate ─────────────────────────────────────────────────────────────────


def test_the_path_is_closed_by_default(reference_closed):
    assert ref.reference_mode_enabled() is False
    status = ref.reference_mode_status()
    assert status["enabled"] is False
    assert status["flag"] == "arc_flash_ieee1584_reference"
    assert status["approval_record_present"] is False
    assert "approval record not found" in status["approval_record_issues"]
    assert "TEST DATA" not in json.dumps(status)  # no personal data in the status


def test_the_flag_is_registered_closed():
    from api.feature_flags import DEFAULT_FEATURE_FLAGS

    flag = DEFAULT_FEATURE_FLAGS[ref.ARC_FLASH_REFERENCE_FLAG]
    assert flag["enabled"] is False
    assert flag["rollout_percentage"] == 0
    assert "closed" in flag["description"].lower()


def test_the_flag_alone_does_not_open_the_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.delenv(RECORD_ENV, raising=False)
    monkeypatch.setenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", str(Path(__file__).parent / "no-such-record.json"))
    assert ref.reference_mode_enabled() is False


def test_the_record_alone_does_not_open_the_path(reference_closed, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record()))
    assert ref.reference_mode_enabled() is False
    assert ref.approval_record_status()["valid"] is True


def test_a_valid_record_opens_the_path(reference_open):
    assert ref.reference_mode_enabled() is True
    assert policy.is_arc_flash_reference_enabled() is True


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"standard": "IEEE 1584-2002"}, "standard must be IEEE 1584-2018"),
        ({"reference": {"commit": "0000000"}}, "reference.commit must be"),
        ({"reference": {"source": "other"}}, "reference.source must be"),
        ({"engineer": {"name": " "}}, "engineer.name is required"),
        ({"engineer": {"licence_id": ""}}, "engineer.licence_id is required"),
        ({"engineer": {"role": None}}, "engineer.role is required"),
        ({"engineer": None}, "engineer (name, licence_id, role, jurisdiction) is required"),
        ({"approval": {"approved_on": "01/02/2027"}}, "ISO date"),
        ({"approval": {"approved_on": (datetime.now(UTC).date() + timedelta(days=3)).isoformat()}}, "in the future"),
        ({"approval": {"etap_version": ""}}, "etap_version is required"),
        ({"approval": {"cases_compared": 0}}, "at least 1"),
        ({"approval": {"cases_compared": "twelve"}}, "integer"),
        ({"approval": {"accepted_tolerance": 0}}, "positive number"),
        ({"approval": {"max_relative_difference": 0.5}}, "exceeds"),
        ({"approval": {"max_relative_difference": -0.1}}, "at least 0"),
        ({"approval": {"statement": ""}}, "statement is required"),
        ({"approval": {"expires_on": (datetime.now(UTC).date() - timedelta(days=1)).isoformat()}}, "expired"),
        ({"approval": None}, "approval (approved_on"),
    ],
)
def test_an_incomplete_or_inconsistent_record_keeps_the_path_closed(
    reference_closed, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], reason: str
):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record(**changes)))
    status = ref.approval_record_status()
    assert status["valid"] is False
    assert any(reason in r for r in status["reasons"]), status["reasons"]
    assert ref.reference_mode_enabled() is False


def test_a_record_that_is_not_json_keeps_the_path_closed(reference_closed, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, "{not json")
    status = ref.approval_record_status()
    assert status["valid"] is False and "not valid JSON" in status["reasons"][0]


def test_the_record_can_come_from_a_file(reference_closed, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.delenv(RECORD_ENV, raising=False)
    path = tmp_path / "approval.json"
    path.write_text(json.dumps(_record()), encoding="utf-8")
    monkeypatch.setenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", str(path))
    assert ref.reference_mode_enabled() is True


def test_a_flag_store_error_never_opens_the_path(reference_open, monkeypatch: pytest.MonkeyPatch):
    import api.feature_flags

    def _broken(*_args, **_kwargs):
        raise RuntimeError("flag store down")

    monkeypatch.setattr(api.feature_flags, "is_strict_feature_enabled", _broken)
    assert ref.reference_mode_enabled() is False


# ── the policy: closed = unchanged quarantine, open = reference results only ──


def test_closed_the_quarantine_is_unchanged(reference_closed):
    from agents.orchestrator import StudyType

    with pytest.raises(policy.ArcFlashSimplifiedBlocked):
        policy.assert_arc_flash_allowed(StudyType.ARC_FLASH)
    payload = _forced_reference_payload()
    # even a result of the reference path is withheld while the path is closed
    assert policy.arc_flash_results_withheld("arc_flash", payload) is True
    assert policy.arc_flash_results_withheld(None, payload) is True
    assert policy.arc_flash_results_withheld("arc_flash", None) is True
    simplified = {"model_type": "simplified_empirical", "incident_energy_cal_cm2": 0.5}
    assert policy.arc_flash_results_withheld("arc_flash", simplified) is True
    assert policy.without_arc_flash([{"study_type": "arc_flash", "results": payload}]) == []
    assert policy.without_arc_flash([{"study_type": "load_flow", "results": {"converged": True}}]) != []


def _forced_reference_payload() -> dict[str, Any]:
    """A reference payload produced with the gate bypassed ONLY to build test data."""
    inp = ref.reference_input_from_parameters(D2)
    from fault_analysis.arc_flash_ieee1584 import calculate_arc_flash_ieee1584

    result = calculate_arc_flash_ieee1584(inp)
    return ref.reference_result_dict(result, 61.3, 319.0)


def test_open_only_reference_results_pass(reference_open):
    from agents.orchestrator import StudyType

    policy.assert_arc_flash_allowed(StudyType.ARC_FLASH)  # no longer raises
    policy.assert_arc_flash_allowed("load_flow")
    payload = _reference_payload()
    assert policy.arc_flash_results_withheld("arc_flash", payload) is False
    simplified = {"model_type": "simplified_empirical", "incident_energy_cal_cm2": 0.5}
    assert policy.arc_flash_results_withheld("arc_flash", simplified) is True
    assert policy.arc_flash_results_withheld("arc_flash", None) is True
    # a payload that claims the reference but lacks a marker is withheld
    for key in ("model_type", "calculation_engine", "reference"):
        broken = {**payload}
        broken.pop(key)
        assert policy.arc_flash_results_withheld("arc_flash", broken) is True, key
        assert policy.arc_flash_results_withheld("arc_flash", {**payload, key: "x"}) is True, key
    with pytest.raises(policy.ArcFlashSimplifiedBlocked):
        policy.assert_arc_flash_allowed(StudyType.ARC_FLASH, simplified)
    assert policy.arc_flash_results_withheld("load_flow", {"converged": True}) is False
    kept = [{"study_type": "arc_flash", "results": payload}, {"study_type": "short_circuit", "results": {}}]
    assert policy.without_arc_flash(kept) == kept
    dropped = policy.without_arc_flash([{"study_type": "arc_flash", "results": simplified}])
    assert dropped == []


# ── the calculation: Annex D.1 and D.2 through the adapter ───────────────────


def test_open_annex_d2_through_the_adapter(reference_open):
    result = _reference_payload()
    assert result["model_type"] == "ieee1584_2018_reference"
    assert result["calculation_engine"] == "arcflash@2a4bd82"
    assert result["reference"]["commit"] == ref.REFERENCE_COMMIT
    assert result["method"].startswith("IEEE 1584-2018 incident energy method")
    assert result["arc_current_ka"] == pytest.approx(28.7933, abs=5e-4)
    assert result["reduced_arc_current_ka"] == pytest.approx(25.244, abs=5e-4)
    assert result["incident_energy_at_full_arc_current"] == pytest.approx(2.7689, abs=2e-3)
    assert result["incident_energy_at_reduced_arc_current"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert result["governing_case"] == "reduced"
    assert result["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert result["arc_flash_boundary_mm"] == pytest.approx(2669, abs=1)
    assert result["clearing_time_full_ms"] == pytest.approx(61.3)
    assert result["clearing_time_reduced_ms"] == pytest.approx(319.0)
    assert result["cases"]["full"]["incident_energy_j_cm2"] == pytest.approx(11.585, abs=2e-3)
    assert result["cases"]["reduced"]["incident_energy_j_cm2"] == pytest.approx(53.156, abs=2e-3)
    for key in ("ppe_level", "ppe_description", "ppe_category", "hazard_category"):
        assert key not in result
        assert key not in result["cases"]["full"] and key not in result["cases"]["reduced"]
    assert "No PPE category" in result["safety_warning"]


def test_open_annex_d1_through_the_adapter(reference_open):
    result = ref.calculate_reference_arc_flash(D1)
    assert result["incident_energy_at_full_arc_current"] == pytest.approx(2.9043, abs=2e-3)  # the owner's 2.90
    assert result["arc_current_ka"] == pytest.approx(12.9795, abs=5e-4)
    assert result["arc_flash_boundary_mm"] == pytest.approx(1704, abs=1)
    assert result["governing_case"] == "reduced"


def test_open_one_clearing_time_applies_to_both_cases(reference_open):
    result = ref.calculate_reference_arc_flash({k: v for k, v in D2.items() if k != "clearing_time_reduced_s"})
    assert result["clearing_time_full_ms"] == result["clearing_time_reduced_ms"] == pytest.approx(61.3)
    assert result["governing_case"] == "full"


def test_open_a_device_curve_gives_each_case_its_clearing_time(reference_open):
    curve = {"points": [[10.0, 500.0], [30.0, 100.0], [60.0, 50.0]]}
    inputs = {k: v for k, v in D2.items() if not k.startswith(("arc_duration", "clearing_time"))}
    result = ref.calculate_reference_arc_flash({**inputs, "device_curve": curve})
    # log-log interpolation between (10 kA, 500 ms) and (30 kA, 100 ms)
    assert result["clearing_time_full_ms"] == pytest.approx(106.2, abs=0.05)  # at 28.79 kA
    assert result["clearing_time_reduced_ms"] == pytest.approx(128.77, abs=0.05)  # at 25.24 kA
    assert result["cases"]["full"]["clearing_time_ms"] == result["clearing_time_full_ms"]


# ── the adapter refuses instead of defaulting ────────────────────────────────


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({**D2, "electrode_config": "xyz"}, "electrode_config"),
        ({**D2, "enclosure_type": "cabinet"}, "enclosure_type"),
        ({**D2, "enclosure_type": None}, "enclosure_type"),
        ({**D2, "arc_gap_mm": None}, "arc_gap_mm"),
        ({**D2, "enclosure_width_mm": None}, "enclosure_width_mm"),
        ({**D2, "voltage_kv": None}, "voltage_kv"),
        ({**D2, "voltage_kv": 480.0}, "voltage_kv = 480 kV"),
        ({**D2, "bolted_fault_current_ka": 45000.0}, "45000 kA"),
        ({**D2, "arc_duration_sec": None}, "clearing time is required"),
        ({**D2, "device_curve": {"points": [[10, 100], [30, 50]]}}, "not both"),
        ({**{k: v for k, v in D2.items() if not k.startswith(("arc_duration", "clearing_time"))}, "device_curve": [[10, 100]]}, "at least two"),
        ({**D2, "electrode_config": "VOA"}, "open-air configuration"),
    ],
)
def test_open_missing_or_unrecognised_inputs_are_refused(reference_open, params: dict, message: str):
    with pytest.raises(ValueError, match=message):
        ref.calculate_reference_arc_flash(params)


def test_open_open_air_needs_no_enclosure(reference_open):
    inputs = {k: v for k, v in D1.items() if not k.startswith("enclosure")}
    result = ref.calculate_reference_arc_flash({**inputs, "electrode_config": "HOA", "enclosure_type": "open"})
    assert result["enclosure_type"] is None
    assert result["enclosure_size_correction_factor"] == 1.0
    assert result["incident_energy_cal_cm2"] > 0


def test_open_the_aliases_of_the_request_vocabulary_are_accepted(reference_open):
    aliased = {
        "base_kv": 0.48,
        "fault_current_ka": 45.0,
        "gap_mm": 32.0,
        "working_distance": 609.6,
        "electrode_config": "VCB",
        "enclosure_type": "box",
        "enclosure_width_mm": 610.0,
        "enclosure_height_mm": 610.0,
        "enclosure_depth_mm": 254.0,
        "arc_duration_s": 0.0613,
    }
    assert ref.calculate_reference_arc_flash(aliased)["incident_energy_cal_cm2"] == pytest.approx(
        2.7689, abs=2e-3
    )


def test_adapter_rejects_non_numeric_input(reference_open):
    with pytest.raises(ValueError, match="must be a number"):
        ref.calculate_reference_arc_flash({**D2, "arc_gap_mm": "32 mm"})


# ── every calculation path returns the reference result when open ────────────


def test_open_engine_run_arc_flash_returns_the_reference(reference_open):
    from engine.engine import PowerSystemEngine

    result = PowerSystemEngine().run_arc_flash(
        voltage_kv=0.48,
        bolted_fault_current_ka=45.0,
        arc_duration_sec=0.0613,
        working_distance_mm=609.6,
        electrode_config="VCB",
        enclosure_type="box",
        enclosure_width_mm=610.0,
        enclosure_height_mm=610.0,
        enclosure_depth_mm=254.0,
        arc_gap_mm=32.0,
    )
    assert result["model_type"] == "ieee1584_2018_reference"
    assert result["incident_energy_cal_cm2"] == pytest.approx(2.7689, abs=2e-3)
    assert "ppe_level" not in result and "incident_energy_cal_per_cm2" not in result


def test_open_engine_run_study_does_not_default_anything(reference_open):
    from engine.engine import PowerSystemEngine

    engine = PowerSystemEngine()
    base = {
        "voltage_kv": 0.48,
        "bolted_fault_current_ka": 45.0,
        "arc_duration_sec": 0.0613,
        "working_distance_mm": 609.6,
        "arc_gap_mm": 32.0,
    }
    with pytest.raises(ValueError, match="electrode_config"):
        engine.run_study("arc_flash", **base)  # no VCB default
    with pytest.raises(ValueError, match="enclosure_type"):
        engine.run_study("arc_flash", **base, electrode_config="VCB")  # no box default
    with pytest.raises(ValueError, match=r"enclosure_(width|height|depth)_mm"):
        engine.run_study("arc_flash", **base, electrode_config="VCB", enclosure_type="box")  # no 508 cube


def test_open_calc_wrapper_computes_open_air_without_an_enclosure(reference_open):
    from fault_analysis.arc_flash_calc import calculate_arc_flash

    result = calculate_arc_flash(4.16, 15.0, 0.197, 914.4, enclosure_type="open", electrode_config="VOA", arc_gap_mm=104.0)
    assert result["model_type"] == "ieee1584_2018_reference"
    assert result["enclosure_type"] is None
    assert result["incident_energy_cal_cm2"] > 0
    with pytest.raises(ValueError, match="electrode_config"):
        calculate_arc_flash(4.16, 15.0, 0.197, 914.4, arc_gap_mm=104.0)  # no VCB / box / gap defaults


def test_open_calc_wrapper_refuses_an_incomplete_enclosure(reference_open):
    from fault_analysis.arc_flash_calc import calculate_arc_flash

    with pytest.raises(ValueError, match=r"enclosure_(width|height|depth)_mm"):
        calculate_arc_flash(
            0.48,
            45.0,
            0.0613,
            609.6,
            enclosure_type="box",
            electrode_config="VCB",
            arc_gap_mm=32.0,
        )


def test_open_core_study_engine_returns_the_reference(reference_open):
    import asyncio

    from core.study_engine import StudyEngine

    engine = StudyEngine()
    results, warnings = asyncio.run(
        engine._run_arc_flash(
            {
                "voltage_kv": 0.48,
                "fault_current_ka": 45.0,
                "clearing_time_s": 0.0613,
                "working_distance_mm": 609.6,
                "arc_gap_mm": 32.0,
                "electrode_config": "VCB",
                "enclosure_type": "box",
                "enclosure_width_mm": 610.0,
                "enclosure_height_mm": 610.0,
                "enclosure_depth_mm": 254.0,
            }
        )
    )
    assert warnings == []
    assert results["model_type"] == "ieee1584_2018_reference"
    assert results["incident_energy_cal_cm2"] == pytest.approx(2.7689, abs=2e-3)
    assert "ppe_category" not in results and "ppe_level" not in results


def test_open_core_study_engine_refuses_a_missing_configuration(reference_open):
    import asyncio

    from core.study_engine import StudyEngine

    engine = StudyEngine()
    params = {
        "voltage_kv": 0.48,
        "fault_current_ka": 45.0,
        "clearing_time_s": 0.0613,
        "working_distance_mm": 609.6,
        "arc_gap_mm": 32.0,
        "enclosure_type": "box",
        "enclosure_width_mm": 610.0,
        "enclosure_height_mm": 610.0,
        "enclosure_depth_mm": 254.0,
    }
    with pytest.raises(ValueError, match="electrode_config"):
        asyncio.run(engine._run_arc_flash(params))  # no VCB fallback


def test_open_benchmark_returns_the_reference(reference_open):
    from engine.benchmarks.ieee_cases import calculate_ieee_1584_incident_energy_benchmark

    result = calculate_ieee_1584_incident_energy_benchmark(
        45.0, 0.48, 0.0613, 609.6, 32.0, "VCB", "box", 610.0, 610.0, 254.0
    )
    assert result["incident_energy_cal_cm2"] == pytest.approx(2.7689, abs=2e-3)
    with pytest.raises(ValueError, match="electrode_config"):
        calculate_ieee_1584_incident_energy_benchmark(45.0, 0.48, 0.0613, 609.6)  # no VCB / 152.4 default


def test_open_digital_twin_reports_uncomputed_buses_instead_of_ralph_lee(reference_open, monkeypatch):
    """The network model carries no gap, electrode configuration, enclosure or clearing time:
    on the reference path the digital twin produces no number per bus (neither the simplified
    model nor Ralph Lee) and records why."""
    import digital_twin.handlers as handlers
    import fault_analysis.fault as fault_module
    from fault_analysis.arc_flash_engine import ArcFlashEngine

    class _Bus:
        voltage = 1.0

    class _System:
        base_kv = 13.8
        base_mva = 100.0
        buses = {"B1": _Bus(), "B2": _Bus()}

        def build_sequence_networks(self, for_fault=False):
            return None

        def get_ybus(self, seq="1"):
            return [[1 + 0j, 0j], [0j, 1 + 0j]]

    class _FakeAnalyzer:
        def __init__(self, *_args, **_kwargs):
            pass

        def three_phase_fault(self, idx):
            return {"fault_current_ka": 12.0}

    def _no_legacy(*_args, **_kwargs):
        raise AssertionError("the simplified model and Ralph Lee must not run on the reference path")

    monkeypatch.setattr(fault_module, "FaultAnalyzer", _FakeAnalyzer)
    monkeypatch.setattr(ArcFlashEngine, "ralph_lee_method", _no_legacy)
    monkeypatch.setattr(ArcFlashEngine, "calculate", _no_legacy)

    class _Ctx:
        dt_state = type("S", (), {"system": _System()})()
        event_bus = None
        propagation_id = "p"
        steps: list = []

        def record_step(self, name, ok, payload):
            self.steps.append((name, ok, payload))

    ctx = _Ctx()
    assert handlers.ArcFlashRefreshHandler().handle(ctx) is ctx
    assert len(ctx.steps) == 1 and ctx.steps[0][0] == "arc_flash_refresh" and ctx.steps[0][1] is True
    payload = ctx.steps[0][2]
    assert payload["bus_count"] == 2
    assert payload["arc_flash_results"] == "NOT_COMPUTED"
    assert "clearing time" in payload["reason"]


def test_closed_digital_twin_still_runs_its_legacy_models(reference_closed, monkeypatch):
    import digital_twin.handlers as handlers
    import fault_analysis.fault as fault_module
    from fault_analysis.arc_flash_engine import ArcFlashEngine

    calls: list[str] = []

    class _Bus:
        voltage = 1.0

    class _System:
        base_kv = 13.8
        base_mva = 100.0
        buses = {"B1": _Bus()}

        def build_sequence_networks(self, for_fault=False):
            return None

        def get_ybus(self, seq="1"):
            return [[1 + 0j], [0j]]

    class _FakeAnalyzer:
        def __init__(self, *_args, **_kwargs):
            pass

        def three_phase_fault(self, idx):
            return {"fault_current_ka": 12.0}

    original = ArcFlashEngine.ralph_lee_method

    def _spy(*args, **kwargs):
        calls.append("ralph_lee")
        return original(*args, **kwargs)

    monkeypatch.setattr(fault_module, "FaultAnalyzer", _FakeAnalyzer)
    monkeypatch.setattr(ArcFlashEngine, "ralph_lee_method", _spy)

    class _Ctx:
        dt_state = type("S", (), {"system": _System()})()
        event_bus = None
        propagation_id = "p"
        steps: list = []

        def record_step(self, name, ok, payload):
            self.steps.append((name, ok, payload))

    handlers.ArcFlashRefreshHandler().handle(_Ctx())
    assert calls == ["ralph_lee"]  # 13.8 kV is inside the IEEE range but the call lacks a gap → Ralph Lee (legacy behaviour)


# ── closed: every calculation path is exactly what it was ────────────────────


def test_closed_engine_run_arc_flash_is_the_simplified_model(reference_closed):
    from engine.engine import PowerSystemEngine

    result = PowerSystemEngine().run_arc_flash(
        voltage_kv=0.48,
        bolted_fault_current_ka=45.0,
        arc_duration_sec=0.0613,
        working_distance_mm=609.6,
        electrode_config="VCB",
        enclosure_type="box",
        enclosure_width_mm=610.0,
        enclosure_height_mm=610.0,
        enclosure_depth_mm=254.0,
        arc_gap_mm=32.0,
    )
    assert result["model_type"] == "simplified_empirical"
    assert result["compliance"] == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
    assert result["ppe_level"] == "REJECTED"


def test_closed_calc_wrapper_keeps_its_legacy_defaults(reference_closed):
    from fault_analysis.arc_flash_calc import calculate_arc_flash

    result = calculate_arc_flash(0.48, 45.0, 0.0613, 609.6)
    assert result["method"] == "SIMPLIFIED_EDUCATIONAL_NOT_STANDARD"


def test_closed_core_study_engine_keeps_its_legacy_defaults(reference_closed):
    import asyncio

    from core.study_engine import StudyEngine

    results, _warnings = asyncio.run(
        StudyEngine()._run_arc_flash(
            {
                "voltage_kv": 0.48,
                "fault_current_ka": 45.0,
                "clearing_time_s": 0.0613,
                "working_distance_mm": 609.6,
                "arc_gap_mm": 32.0,
            }
        )
    )
    assert results["standard"] == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"


def test_closed_the_agent_is_still_blocked(reference_closed):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.orchestrator import EngineeringTask, StudyType

    agent = ArcFlashAgent()
    task = EngineeringTask(
        task_id="t1",
        description="arc flash",
        study_types=[StudyType.ARC_FLASH],
        parameters={**D2},
    )
    result = asyncio.run(agent.execute(task))
    assert result.data["error_code"] == "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"
    assert result.data["results_withheld"] is True


# ── open: the agent ──────────────────────────────────────────────────────────


def _task(**params: Any) -> Any:
    from agents.orchestrator import EngineeringTask, StudyType

    return EngineeringTask(
        task_id="t-ref",
        description="arc flash",
        study_types=[StudyType.ARC_FLASH],
        parameters={**D2, **params},
    )


def test_open_agent_returns_the_reference_result_without_a_ppe_category(reference_open):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.orchestrator import AgentStatus

    result = asyncio.run(ArcFlashAgent().execute(_task()))
    assert result.status == AgentStatus.COMPLETED, result.data
    assert result.data["model_type"] == "ieee1584_2018_reference"
    # Annex D.2: the reduced arcing-current case at 319 ms governs (53.156 J/cm²)
    assert result.data["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert result.data["incident_energy"]["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert result.data["incident_energy"]["governing_case"] == "reduced"
    assert result.data["incident_energy_at_full_arc_current"] == pytest.approx(2.7689, abs=2e-3)
    assert result.data["incident_energy_reduced_current"]["incident_energy_cal_cm2"] == pytest.approx(
        53.156 / 4.184, abs=2e-3
    )
    assert result.data["arc_current"]["arc_current_ka"] == pytest.approx(28.7933, abs=5e-4)
    assert result.validation_status is True
    for key in ("ppe_level", "ppe_description", "ppe_category"):
        assert key not in result.data
        assert key not in result.data["incident_energy"]


def test_open_agent_analysis_type_selects_the_reported_part(reference_open):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent

    only_current = asyncio.run(ArcFlashAgent().execute(_task(analysis_type="arc_current")))
    assert "arc_current" in only_current.data and "incident_energy" not in only_current.data
    only_energy = asyncio.run(ArcFlashAgent().execute(_task(analysis_type="incident_energy")))
    assert "incident_energy" in only_energy.data and "arc_current" not in only_energy.data


def test_open_agent_refuses_an_incomplete_input(reference_open):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.orchestrator import AgentStatus, EngineeringTask, StudyType

    incomplete = {k: v for k, v in D2.items() if k != "enclosure_width_mm"}
    result = asyncio.run(
        ArcFlashAgent().execute(
            EngineeringTask(
                task_id="t-incomplete",
                description="arc flash",
                study_types=[StudyType.ARC_FLASH],
                parameters=incomplete,
            )
        )
    )
    # the agent's own validation reports the missing dimension; nothing is calculated
    assert result.status == AgentStatus.FAILED
    assert "enclosure_width_mm" in result.data["missing_parameters"]


def test_open_agent_refuses_an_input_outside_the_model(reference_open):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.orchestrator import AgentStatus

    result = asyncio.run(ArcFlashAgent().execute(_task(arc_gap_mm=3.0)))
    assert result.status == AgentStatus.FAILED
    assert result.data["error_code"] == "ARC_FLASH_INPUT_REFUSED"
    assert result.data["results_withheld"] is True
    assert "gap_mm" in result.data["error"]


def test_open_agent_helpers_refuse_instead_of_using_the_simplified_model(reference_open):
    from agents.arc_flash_agent import ArcFlashAgent

    agent = ArcFlashAgent()
    with pytest.raises(ValueError, match="complete input"):
        agent.calculate_arc_current(0.48, 45.0)
    with pytest.raises(ValueError, match="bolted fault current"):
        agent.calculate_incident_energy(0.48, 28.0, 0.0613, 609.6)


def test_agent_accepts_the_gap_mm_alias(reference_open):
    import asyncio

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.orchestrator import AgentStatus

    params = {k: v for k, v in D2.items() if k != "arc_gap_mm"}
    result = asyncio.run(ArcFlashAgent().execute(_task(**params, gap_mm=32.0)))
    assert result.status == AgentStatus.COMPLETED


def test_reference_math_is_finite_for_the_whole_valid_range(reference_open):
    """A smoke check across the model's range: no NaN, no infinity, energy positive."""
    for v, i, g in ((0.208, 0.5, 6.35), (0.6, 106.0, 76.2), (0.601, 0.2, 19.05), (15.0, 65.0, 254.0)):
        result = ref.calculate_reference_arc_flash(
            {
                "voltage_kv": v,
                "bolted_fault_current_ka": i,
                "electrode_config": "VCB",
                "arc_gap_mm": g,
                "working_distance_mm": 305.0,
                "enclosure_type": "box",
                "enclosure_width_mm": 4 * g + 1.0,
                "enclosure_height_mm": 4 * g + 1.0,
                "enclosure_depth_mm": 4 * g + 1.0,
                "arc_duration_sec": 0.5,
            }
        )
        assert math.isfinite(result["incident_energy_cal_cm2"]) and result["incident_energy_cal_cm2"] > 0
        boundary = result["arc_flash_boundary_mm"]
        assert math.isfinite(boundary) and boundary > 0
        # the boundary is where 1.2 cal/cm² is reached: beyond the working distance only when
        # the energy there exceeds 1.2 cal/cm²
        assert (boundary > 305.0) == (result["incident_energy_cal_cm2"] > 1.2)
