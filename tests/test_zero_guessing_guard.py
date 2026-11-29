"""Zero-Guessing & INSUFFICIENT_DATA Guard Tests (A-07 / Gate G1..G4)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from engine.unified_chat_core import (
    UniversalSessionContext,
    dispatch_chat_to_orchestrator,
    extract_generative_design_params,
    validate_study_inputs_zero_guessing,
)


def _ctx() -> UniversalSessionContext:
    return UniversalSessionContext(
        session_id="sess-zero-guess",
        tenant_id="t-zero",
        user_id="u-zero",
        project_id="proj-zero",
        active_revision="Rev-1",
        expected_revision=1,
    )


class TestA07ZeroGuessingGuards:
    """Enforce zero-guessing across all electrical studies, chat streaming, and generative design."""

    @pytest.mark.parametrize(
        "study_type",
        [
            "load_flow",
            "short_circuit",
            "arc_flash",
            "protection_coordination",
            "motor_starting",
        ],
    )
    def test_missing_or_empty_system_data_triggers_disambiguation(self, study_type: str) -> None:
        assert validate_study_inputs_zero_guessing(study_type, None) is not None
        assert validate_study_inputs_zero_guessing(study_type, {}) is not None
        disamb_no_buses = validate_study_inputs_zero_guessing(study_type, {"buses": []})
        assert disamb_no_buses is not None
        assert "system_data.buses" in disamb_no_buses.missing_fields
        assert disamb_no_buses.status == "INCOMPLETE"

    def test_generative_design_missing_mva_or_kv_never_guesses(self) -> None:
        # Missing MVA when only kV is given
        d1 = validate_study_inputs_zero_guessing(
            "generative_design",
            None,
            prompt="Design substation 132/33 kV",
        )
        assert d1 is not None
        assert "total_load_mva" in d1.missing_fields

        # Missing kV when only MVA is given
        d2 = validate_study_inputs_zero_guessing(
            "generative_design",
            None,
            prompt="Design 40 MVA industrial substation",
        )
        assert d2 is not None
        assert "primary_voltage_kv" in d2.missing_fields
        assert "secondary_voltage_kv" in d2.missing_fields

    def test_zenon_etap_draw_without_topology_requests_disambiguation(self) -> None:
        disamb = validate_study_inputs_zero_guessing("zenon_etap_draw", {})
        assert disamb is not None
        assert "zenon_network" in " ".join(disamb.missing_fields)

    def test_extract_generative_design_params_extracts_only_explicit_values(self) -> None:
        parsed = extract_generative_design_params("Design substation")
        assert parsed == {}

        full = extract_generative_design_params("132/33 kV 40 MVA N-1 4 feeders margin 20%")
        assert full["primary_voltage_kv"] == 132.0
        assert full["secondary_voltage_kv"] == 33.0
        assert full["total_load_mva"] == 40.0
        assert full["redundancy"] == "N-1"
        assert full["num_feeders"] == 4
        assert full["growth_margin_pct"] == 20.0

    @pytest.mark.asyncio
    async def test_dispatch_without_study_type_returns_insufficient_data(self) -> None:
        res = await dispatch_chat_to_orchestrator(
            prompt="Analyze my plant",
            context=_ctx(),
            study_type=None,
            system_data=None,
        )
        assert res["orchestrated"] is False
        assert "INSUFFICIENT_DATA" in res["reason"]

    @pytest.mark.asyncio
    async def test_study_intent_stream_emits_disambiguation_and_blocks_orchestrator(self) -> None:
        from api.chat_stream import _study_intent_event_stream

        with patch(
            "engine.unified_chat_core.dispatch_chat_to_orchestrator",
            new=AsyncMock(),
        ) as mock_dispatch:
            events: list[tuple[str, dict]] = []
            async for chunk in _study_intent_event_stream(
                prompt="Run short circuit",
                context=_ctx(),
                study_type="short_circuit",
                requires_approval=False,
                system_data=None,
            ):
                evt_name = ""
                data_obj: dict = {}
                for line in chunk.splitlines():
                    if line.startswith("event: "):
                        evt_name = line[7:].strip()
                    elif line.startswith("data: "):
                        data_obj = json.loads(line[6:])
                if evt_name:
                    events.append((evt_name, data_obj))

            mock_dispatch.assert_not_called()
            names = [name for name, _ in events]
            assert "disambiguation" in names
            assert "done" in names
            done_payload = dict(events)["done"]
            assert done_payload["disambiguation"] is True

    def test_explicit_complete_inputs_pass_zero_guessing_guard(self) -> None:
        assert (
            validate_study_inputs_zero_guessing(
                "load_flow",
                {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            )
            is None
        )
        assert (
            validate_study_inputs_zero_guessing(
                "generative_design",
                None,
                prompt="Design substation 132/33 kV 40 MVA N-1",
            )
            is None
        )
