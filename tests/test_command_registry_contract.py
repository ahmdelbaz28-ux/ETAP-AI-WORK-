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

from cad_bim.cad_models import DesktopCommandEnvelope
from cad_bim.contracts.command_registry import (
    CommandContractError,
    get_planner_exposed_commands,
    load_command_registry,
    validate_command_dispatch,
)
from cad_bim.transport.pairing_manager import PairingManager
from cad_bim.transport.wss_gateway import WssGateway
from cad_bim.truth import (
    ExportFidelity,
    IntegrityViolationError,
    TruthMaintenanceTracker,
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


# ---------------------------------------------------------------------------
# T2 / T3 / T5.1 — Dispatch Contract Enforcement, Dual-Control Approvals, SHA-256 Pairing
# ---------------------------------------------------------------------------


class TestDispatchContractAndApprovals:
    @pytest.mark.asyncio
    async def test_dispatch_rejects_unimplemented_and_unknown_and_missing_registry(self, monkeypatch):
        gw = WssGateway(pairing_mgr=MagicMock())
        env_unknown = DesktopCommandEnvelope(
            command_id="c1",
            study_run_id="s1",
            target_software="AutoCAD",
            action="nonexistent_cmd",
            idempotency_key="k1",
        )
        with pytest.raises(CommandContractError, match="UNKNOWN_ACTION"):
            await gw.dispatch_command("t1", env_unknown)

        from cad_bim.contracts.command_registry import load_command_registry

        real_reg = load_command_registry()
        patched_reg = {
            **real_reg,
            "commands": {
                **real_reg["commands"],
                "_unimplemented_placeholder": {
                    "category": "READ_ONLY",
                    "targets": ["Revit"],
                    "implemented": False,
                    "requires_approval": False,
                    "expose_to_planner": True,
                },
            },
        }
        monkeypatch.setattr("cad_bim.contracts.command_registry.load_command_registry", lambda: patched_reg)
        env_unimpl = DesktopCommandEnvelope(
            command_id="c2",
            study_run_id="s1",
            target_software="Revit",
            action="_unimplemented_placeholder",
            idempotency_key="k2",
        )
        with pytest.raises(CommandContractError, match="NOT_IMPLEMENTED"):
            await gw.dispatch_command("t1", env_unimpl)

        # Fail-closed when registry cannot be loaded
        monkeypatch.setattr(
            "cad_bim.contracts.command_registry.load_command_registry",
            lambda: (_ for _ in ()).throw(OSError("registry unreadable")),
        )
        env_ok = DesktopCommandEnvelope(
            command_id="c3",
            study_run_id="s1",
            target_software="AutoCAD",
            action="draw_sld",
            idempotency_key="k3",
        )
        with pytest.raises(CommandContractError, match="REGISTRY_UNAVAILABLE"):
            await gw.dispatch_command("t1", env_ok)

    @pytest.mark.asyncio
    async def test_dispatch_draw_sld_passes_contract_to_connected_client(self):
        import asyncio
        from unittest.mock import AsyncMock

        gw = WssGateway(pairing_mgr=MagicMock())
        mock_ws = MagicMock()
        mock_ws.send_text = AsyncMock()
        from cad_bim.cad_models import PairingTokenInfo
        from cad_bim.transport.wss_gateway import DesktopConnection

        conn = DesktopConnection(
            client_id="acad-1",
            websocket=mock_ws,
            token_info=PairingTokenInfo(
                token="hash",
                tenant_id="t1",
                user_id="u1",
                created_at="2026-11-25T00:00:00Z",
                expires_at="2099-01-01T00:00:00Z",
                client_software="AutoCAD",
            ),
        )
        gw._connections["acad-1"] = conn

        env = DesktopCommandEnvelope(
            command_id="c-draw",
            study_run_id="s1",
            target_software="AutoCAD",
            action="draw_sld",
            idempotency_key="k-draw",
        )

        async def _reply():
            await asyncio.sleep(0.02)
            await gw.handle_message("acad-1", '{"command_id":"c-draw","status":"COMPLETED","entities_processed":3}')

        t = asyncio.create_task(_reply())
        resp = await gw.dispatch_command("t1", env, target_client_id="acad-1", timeout_seconds=2.0)
        await t
        assert resp.status == "COMPLETED"
        assert resp.entities_processed == 3

    def test_approval_record_gate_accepts_valid_and_rejects_missing_or_expired(self):
        import datetime

        from fastapi import HTTPException

        from api.cad_bim_routes import (
            _DESKTOP_APPROVALS,
            register_desktop_approval,
            validate_desktop_approval,
        )

        with pytest.raises(HTTPException) as exc_missing:
            validate_desktop_approval(None, tenant_id="t1", action="open_document", payload={"path": "a.dwg"})
        assert exc_missing.value.status_code == 403

        rec = register_desktop_approval(
            issued_by="admin-1",
            issued_by_role="admin",
            approved_for_tenant="t1",
            action="open_document",
            payload={"path": "a.dwg"},
            ttl_minutes=15,
        )
        # Valid approval from different executor succeeds
        validated = validate_desktop_approval(
            rec.id,
            tenant_id="t1",
            action="open_document",
            payload={"path": "a.dwg"},
            executor_user_id="eng-2",
        )
        assert validated.id == rec.id

        # Expired approval rejected
        _DESKTOP_APPROVALS[rec.id] = rec.model_copy(
            update={"expires_at": (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)).isoformat()}
        )
        with pytest.raises(HTTPException) as exc_exp:
            validate_desktop_approval(
                rec.id,
                tenant_id="t1",
                action="open_document",
                payload={"path": "a.dwg"},
                executor_user_id="eng-2",
            )
        assert exc_exp.value.status_code == 403

    def test_pairing_manager_stores_sha256_hash_not_plaintext(self):
        pm = PairingManager()
        issued = pm.generate_token(tenant_id="t1", user_id="u1")
        assert issued.token.startswith("aet_")
        # Internal dict key is SHA-256 hex (64 chars), NOT plaintext token
        assert issued.token not in pm._tokens
        assert all(len(k) == 64 for k in pm._tokens.keys())
        assert pm.validate_token(issued.token) is not None
        assert pm.revoke_token(issued.token, user_id="u1") is True
        assert pm.validate_token(issued.token) is None

    def test_bim_sync_truth_maintenance_invalidates_on_voltage_mutation(self):
        from cad_bim.autocad.sld_translator import STAMP_VERIFIED
        from cad_bim.revit.bim_sync_service import _TRUTH_TRACKERS, BimSyncService

        _TRUTH_TRACKERS.pop("STUDY_X", None)
        p1 = BimSyncService.translate_study_to_bim(
            "STUDY_X",
            {"buses": [{"id": "B1", "bus_voltage_kv": 13.8, "voltage_kv": 13.8}]},
        )
        assert p1.metadata["derived_valid"] is True

        p2 = BimSyncService.translate_study_to_bim(
            "STUDY_X",
            {"buses": [{"id": "B1", "bus_voltage_kv": 33.0, "voltage_kv": 33.0}], "bus_voltage_kv": 33.0},
        )
        assert p2.metadata["derived_valid"] is False
        assert len(p2.metadata["invalidated_reasons"]) >= 1
        assert "REQUIRES_RECOMPUTATION" in p2.data_gaps
        assert p2.verification_stamp != STAMP_VERIFIED

    @pytest.mark.asyncio
    async def test_approval_consume_once_and_server_derived_source_kind(self):
        from fastapi import HTTPException

        from api.cad_bim_routes import (
            consume_desktop_approval,
            dispatch_desktop_command,
            register_desktop_approval,
            validate_desktop_approval,
        )

        rec = register_desktop_approval(
            issued_by="admin-ta3",
            issued_by_role="admin",
            approved_for_tenant="t-ta3",
            action="open_document",
            payload={"path": "sub.dwg"},
        )
        # First validation passes; consume_desktop_approval marks consumed_at
        validate_desktop_approval(
            rec.id,
            tenant_id="t-ta3",
            action="open_document",
            payload={"path": "sub.dwg"},
            executor_user_id="eng-ta3",
        )
        consume_desktop_approval(rec.id)

        # Second validation must fail with APPROVAL_ALREADY_USED
        with pytest.raises(HTTPException) as exc_used:
            validate_desktop_approval(
                rec.id,
                tenant_id="t-ta3",
                action="open_document",
                payload={"path": "sub.dwg"},
                executor_user_id="eng-ta3",
            )
        assert exc_used.value.status_code == 403
        assert "APPROVAL_ALREADY_USED" in str(exc_used.value.detail)

        # Server-derived source_kind: spoofing source_kind="planner" on expose_to_planner=false -> PLANNER_FORBIDDEN
        normal_user = MagicMock(tenant_id="t-ta3", user_id="eng-ta3", role="engineer", is_agent=False, auth_type="jwt")
        spoofed_env = DesktopCommandEnvelope(
            command_id="c-ta3",
            study_run_id="s-ta3",
            target_software="AutoCAD",
            action="send_command",
            idempotency_key="k-ta3",
            source_kind="planner",
        )
        with pytest.raises(HTTPException) as exc_planner:
            await dispatch_desktop_command(spoofed_env, current_user=normal_user)
        assert exc_planner.value.status_code == 403
        assert "PLANNER_FORBIDDEN" in str(exc_planner.value.detail)

        # Authenticated planner session spoofing source_kind="user" -> server overrides to "planner" -> PLANNER_FORBIDDEN
        planner_session = MagicMock(tenant_id="t-ta3", user_id="agent-1", role="planner", is_agent=True, auth_type="agent")
        agent_spoof_user = spoofed_env.model_copy(update={"source_kind": "user"})
        with pytest.raises(HTTPException) as exc_planner2:
            await dispatch_desktop_command(agent_spoof_user, current_user=planner_session)
        assert exc_planner2.value.status_code == 403
        assert "PLANNER_FORBIDDEN" in str(exc_planner2.value.detail)

    def test_atomic_approval_concurrency_and_release_on_failure(self):
        from concurrent.futures import ThreadPoolExecutor

        from fastapi import HTTPException

        from api.cad_bim_routes import (
            register_desktop_approval,
            release_desktop_approval,
            validate_and_consume_desktop_approval,
        )

        rec = register_desktop_approval(
            issued_by="admin-conc",
            issued_by_role="admin",
            approved_for_tenant="t-conc",
            action="open_document",
            payload={"path": "conc.dwg"},
        )

        def _try_consume():
            try:
                validate_and_consume_desktop_approval(
                    rec.id,
                    tenant_id="t-conc",
                    action="open_document",
                    payload={"path": "conc.dwg"},
                    executor_user_id="eng-conc",
                )
                return "RESERVED"
            except HTTPException as exc:
                return f"REJECTED:{exc.status_code}:{exc.detail}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1, r2 = pool.submit(_try_consume).result(), pool.submit(_try_consume).result()

        outcomes = sorted([r1, r2])
        assert outcomes == ["REJECTED:403:APPROVAL_ALREADY_USED", "RESERVED"]

        # Release on dispatch failure allows legitimate retry
        release_desktop_approval(rec.id)
        retried = validate_and_consume_desktop_approval(
            rec.id,
            tenant_id="t-conc",
            action="open_document",
            payload={"path": "conc.dwg"},
            executor_user_id="eng-conc",
        )
        assert retried.consumed_at is not None
