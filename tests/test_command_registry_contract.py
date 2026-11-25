"""tests/test_command_registry_contract.py — Bidirectional C# <-> JSON Contract & Gate N2 Tests.

Verifies:
- N2.1: WSS gateway extracts X-Pairing-Token / Sec-WebSocket-Protocol header BEFORE accept(),
        rejects query-string tokens fail-closed, uses secrets.compare_digest, and C# clients
        do not pass tokens in URI query string.
- N2.3: Parses `switch` case tables in AutoCADCommandHandler.cs and RevitExternalEventHandler.cs
        and asserts 100% bidirectional parity with cad_bim/contracts/command_registry.json.
        Verifies execute_ai_command is banned, CRITICAL_PASSTHROUGH requires approval & is hidden
        from planner, delete_entity requires approval+undo_group, file commands enforce root allowlist.
- N2.4: cad_bim/truth/ (parser_confidence, integrity_gate, truth_maintenance, export_fidelity).
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cad_bim.contracts.command_registry import (
    CommandContractError,
    get_planner_exposed_commands,
    load_command_registry,
    validate_command_dispatch,
)
from cad_bim.transport.wss_gateway import WssGateway
from cad_bim.truth import (
    ExportFidelity,
    IntegrityViolationError,
    ParserConfidence,
    TruthMaintenanceTracker,
    assess_parser_confidence,
    classify_export_fidelity,
    compute_sha256,
    verify_artifact_integrity,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
AUTOCAD_HANDLER_CS = REPO_ROOT / "desktop_bridges" / "AhmedEtapAutoCADBridge" / "AutoCADCommandHandler.cs"
REVIT_HANDLER_CS = REPO_ROOT / "desktop_bridges" / "AhmedEtapRevitBridge" / "RevitExternalEventHandler.cs"
AUTOCAD_WSS_CS = REPO_ROOT / "desktop_bridges" / "AhmedEtapAutoCADBridge" / "DesktopWssClient.cs"
REVIT_WSS_CS = REPO_ROOT / "desktop_bridges" / "AhmedEtapRevitBridge" / "DesktopWssClient.cs"


def _extract_cs_switch_cases(cs_path: Path) -> set[str]:
    text = cs_path.read_text(encoding="utf-8")
    return set(re.findall(r'case\s+"([a-zA-Z0-9_]+)"\s*:', text))


# ---------------------------------------------------------------------------
# N2.3 — Bidirectional Command Registry <-> C# Switch Contract
# ---------------------------------------------------------------------------


class TestCommandRegistryBidirectionalContract:
    def test_autocad_switch_matches_registry_bidirectionally(self):
        reg = load_command_registry()
        expected_autocad = {
            name
            for name, spec in reg["commands"].items()
            if "AutoCAD" in spec.get("targets", [])
        }
        actual_autocad = _extract_cs_switch_cases(AUTOCAD_HANDLER_CS)
        assert actual_autocad == expected_autocad, (
            f"AutoCAD C# switch drift! "
            f"Missing in C#: {expected_autocad - actual_autocad}; "
            f"Extra in C#: {actual_autocad - expected_autocad}"
        )

    def test_revit_switch_matches_registry_bidirectionally(self):
        reg = load_command_registry()
        expected_revit = {
            name
            for name, spec in reg["commands"].items()
            if "Revit" in spec.get("targets", [])
        }
        actual_revit = _extract_cs_switch_cases(REVIT_HANDLER_CS)
        assert actual_revit == expected_revit, (
            f"Revit C# switch drift! "
            f"Missing in C#: {expected_revit - actual_revit}; "
            f"Extra in C#: {actual_revit - expected_revit}"
        )

    def test_execute_ai_command_permanently_banned(self):
        with pytest.raises(CommandContractError, match="forbidden"):
            validate_command_dispatch("execute_ai_command", target_software="AutoCAD", approved=True)

    def test_critical_passthrough_hidden_from_planner_and_requires_approval(self):
        exposed = get_planner_exposed_commands()
        assert "send_command" not in exposed
        assert "post_command" not in exposed

        with pytest.raises(CommandContractError, match="dual-control approval"):
            validate_command_dispatch("send_command", target_software="AutoCAD", approved=False)

        spec = validate_command_dispatch("send_command", target_software="AutoCAD", approved=True)
        assert spec["category"] == "CRITICAL_PASSTHROUGH"

    def test_capture_screen_and_delete_entity_gates(self):
        with pytest.raises(CommandContractError, match="dual-control approval"):
            validate_command_dispatch("capture_screen", target_software="AutoCAD", approved=False)

        with pytest.raises(CommandContractError, match="undo_group"):
            validate_command_dispatch(
                "delete_entity",
                target_software="AutoCAD",
                approved=True,
                undo_group_active=False,
            )

        spec = validate_command_dispatch(
            "delete_entity",
            target_software="AutoCAD",
            approved=True,
            undo_group_active=True,
        )
        assert spec["category"] == "SAFETY_CRITICAL"

    def test_file_commands_enforce_project_root_allowlist(self, tmp_path: Path):
        inside = tmp_path / "models" / "substation.dwg"
        outside = tmp_path.parent / "etc" / "passwd"

        with pytest.raises(CommandContractError, match="escapes project root"):
            validate_command_dispatch(
                "open_document",
                target_software="AutoCAD",
                approved=True,
                file_path=str(outside),
                project_root=tmp_path,
            )

        spec = validate_command_dispatch(
            "save_as",
            target_software="AutoCAD",
            approved=True,
            file_path=str(inside),
            project_root=tmp_path,
        )
        assert spec["audit_logged"] is True


# ---------------------------------------------------------------------------
# N2.1 — Token Outside Query String
# ---------------------------------------------------------------------------


class TestWssTokenHeaderSecurity:
    def test_csharp_clients_use_header_not_query_string(self):
        for cs_file in (AUTOCAD_WSS_CS, REVIT_WSS_CS):
            src = cs_file.read_text(encoding="utf-8")
            assert 'SetRequestHeader("X-Pairing-Token"' in src
            assert "token={Uri.EscapeDataString" not in src

    def test_gateway_rejects_query_string_token_and_accepts_header(self):
        gw = WssGateway(pairing_mgr=MagicMock())

        ws_query = MagicMock()
        ws_query.query_params = {"token": "aet_secret_123"}
        ws_query.headers = {}
        tok, reason = gw.extract_token_before_accept(ws_query)
        assert tok is None
        assert reason == "QUERY_STRING_TOKEN_FORBIDDEN"

        ws_header = MagicMock()
        ws_header.query_params = {"software": "AutoCAD"}
        ws_header.headers = {"x-pairing-token": "aet_secret_123"}
        tok, reason = gw.extract_token_before_accept(ws_header)
        assert tok == "aet_secret_123"
        assert reason is None

        ws_proto = MagicMock()
        ws_proto.query_params = {}
        ws_proto.headers = {"sec-websocket-protocol": "bearer.aet_proto_456"}
        tok, reason = gw.extract_token_before_accept(ws_proto)
        assert tok == "aet_proto_456"
        assert reason is None


# ---------------------------------------------------------------------------
# N2.4 — Truth Package
# ---------------------------------------------------------------------------


class TestCadBimTruthPackage:
    def test_parser_confidence_three_levels(self):
        assert assess_parser_confidence(recognized_entities=0, total_entities=10).level == ParserConfidence.REJECT
        assert assess_parser_confidence(recognized_entities=7, total_entities=10).level == ParserConfidence.CAUTION
        assert assess_parser_confidence(recognized_entities=10, total_entities=10).level == ParserConfidence.HIGH_CONFIDENCE

    def test_integrity_gate_sha256_fail_closed(self):
        digest = compute_sha256({"buses": ["B1"]})
        assert verify_artifact_integrity(digest, {"buses": ["B1"]}) == digest
        with pytest.raises(IntegrityViolationError):
            verify_artifact_integrity(digest, {"buses": ["B2"]})

    def test_truth_maintenance_invalidates_on_parameter_mutation(self):
        tracker = TruthMaintenanceTracker.from_inputs({"bus_voltage_kv": 13.8, "z_pct": 5.5})
        assert tracker.derived_valid is True
        assert tracker.check_mutation({"bus_voltage_kv": 33.0, "z_pct": 5.5}, ["bus_voltage_kv"]) is False
        assert "bus_voltage_kv" in tracker.invalidated_reasons

    def test_export_fidelity_classifications(self):
        assert classify_export_fidelity(total_elements=5, mapped_elements=5) == ExportFidelity.LOSSLESS
        assert classify_export_fidelity(total_elements=5, mapped_elements=5, dropped_properties=1) == ExportFidelity.PARTIALLY_LOSSLESS
        assert classify_export_fidelity(total_elements=5, mapped_elements=3, unsupported_elements=2) == ExportFidelity.LOSSY
        assert classify_export_fidelity(total_elements=5, mapped_elements=0, unsupported_elements=5) == ExportFidelity.UNSUPPORTED_MAPPING
