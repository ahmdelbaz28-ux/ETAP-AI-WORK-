"""Regression tests for Defect 3: Authoritative Server-Side PILOT Capability Gating.

Verifies that client inputs (metadata.pilot_opt_in, metadata.allow_pilot,
input.pilot_opt_in, execution_policy="pilot", provider_policy="pilot")
CANNOT bypass server-side feature flags or dual-control approval policies.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from api.feature_flags import is_strict_feature_enabled
from core_model.specs import BusSpec, SystemSpec
from engine.capability_registry import (
    CapabilityDefinition,
    CapabilityRegistry,
    ExecutorKind,
    LifecycleStatus,
    get_capability_registry,
)
from services.execution_orchestrator import (
    ExecutionOrchestrator,
    SpecializedExecutionUnavailableError,
)
from services.execution_request import ExecutionRequest
from services.pilot_entitlements import PilotEntitlementStore

_MOCK_SYSTEM = SystemSpec(
    base_mva=100.0,
    buses=[BusSpec(bus_id=1, base_kv=132.0, bus_type="slack")],
)

_TEST_PILOT_CAP_ID = "_test_pilot_dual_ctrl"
_TEST_DISABLED_CAP_ID = "_test_disabled_gate_cap"


@pytest.fixture
async def pilot_gate_env():
    """Register isolated PILOT (dual_control) and DISABLED test capabilities with DB-backed Pilot grants."""
    from api.dependencies import CurrentUser

    reg = get_capability_registry()
    reg.unregister(_TEST_PILOT_CAP_ID)
    reg.unregister(_TEST_DISABLED_CAP_ID)
    reg.register(
        CapabilityDefinition(
            capability_id=_TEST_PILOT_CAP_ID,
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            agent_key="report",
            feature_flag="optimization",
            authorization_policy="lead_engineer",
            approval_policy="dual_control",
            lifecycle_status=LifecycleStatus.PILOT,
            production_supported=False,
            benchmark_status="PENDING",
            description="Isolated test PILOT dual-control capability.",
        )
    )
    reg.register(
        CapabilityDefinition(
            capability_id=_TEST_DISABLED_CAP_ID,
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            agent_key="report",
            feature_flag="optimization",
            lifecycle_status=LifecycleStatus.DISABLED,
            production_supported=False,
            benchmark_status="NONE",
            description="Isolated test DISABLED capability.",
        )
    )

    store = PilotEntitlementStore()
    admin_actor = CurrentUser(
        user_id="admin_grantor",
        username="admin_grantor",
        email="admin@ahmedetap.com",
        role="admin",
        tenant_id="tenant_pilot_test",
    )
    exp_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    granted_ids: list[str] = []
    for target_uid in ("user_eng", "user_attacker"):
        appr_action = await _seed_pending_action(
            tool="pilot_entitlement_grant",
            requested_by="requester_other",
            decided_by="admin_grantor",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            args={
                "purpose": "pilot_entitlement_grant",
                "capability_id": _TEST_PILOT_CAP_ID,
                "target_user_id": target_uid,
                "expires_at": exp_iso,
            },
        )
        grant = await store.issue_grant_async(
            admin_user=admin_actor,
            user_id=target_uid,
            tenant_id="tenant_pilot_test",
            capability_id=_TEST_PILOT_CAP_ID,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            approval_ref=appr_action.id,
        )
        granted_ids.append(grant.grant_id)

    try:
        with patch("services.execution_policy.get_pilot_store", return_value=store):
            yield {"pilot_cap": _TEST_PILOT_CAP_ID, "disabled_cap": _TEST_DISABLED_CAP_ID, "store": store}
    finally:
        for gid in granted_ids:
            try:
                await store.revoke_grant_async(admin_actor, gid)
            except Exception:
                pass
        reg.unregister(_TEST_PILOT_CAP_ID)
        reg.unregister(_TEST_DISABLED_CAP_ID)


import uuid
from datetime import datetime, timedelta, timezone


async def _seed_pending_action(
    tool: str = "scada",
    requested_by: str = "user_eng",
    decided_by: str = "admin_other",
    decided_by_role: str = "admin",
    tenant_id: str = "tenant_pilot_test",
    status: str = "approved",
    expires_in_seconds: int = 300,
    args: dict | None = None,
    action_id: str | None = None,
    expires_at: datetime | None = None,
):
    from api.approvals import PendingAction, _utc_now, compute_args_hash
    from api.database import Base, async_session, engine

    now = _utc_now()
    exp = expires_at if expires_at is not None else (now + timedelta(seconds=expires_in_seconds))
    act_id = action_id or str(uuid.uuid4())
    act_args = args if args is not None else {"system": _MOCK_SYSTEM.model_dump() if hasattr(_MOCK_SYSTEM, "model_dump") else _MOCK_SYSTEM}
    action = PendingAction(
        id=act_id,
        session_id=f"sess_{uuid.uuid4().hex[:8]}",
        tool=tool,
        args=act_args,
        args_hash=compute_args_hash(act_args),
        risk_class="critical",
        status=status,
        expires_at=exp,
        requested_by_user_id=requested_by,
        requested_by_role="engineer",
        decided_by_user_id=decided_by,
        decided_by_role=decided_by_role,
        tenant_id=tenant_id,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session() as session:
        session.add(action)
        await session.commit()
    return action


# 2026-12-24: the fixture relies on the DB-backed pending_actions store for
# Pilot grants; a real database is required (excluded from the sqlite-only
# nightly sweep, covered by the Integration Tests gate).
@pytest.mark.database_required
@pytest.mark.asyncio
class TestPilotCapabilityGating:
    """Verifies fail-closed server-side gating for PILOT, GATED, and DISABLED capabilities."""

    async def test_gated_capabilities_always_blocked_with_policy_denied(self, pilot_gate_env):
        """GATED_CAPABILITY_KEYS (scada, digital_twin, etap_gui) always reject with POLICY_DENIED."""
        orchestrator = ExecutionOrchestrator()
        for gated_cap in ("digital_twin", "scada", "etap_gui"):
            req = ExecutionRequest(
                capability_id=gated_cap,
                tenant_id="tenant_pilot_test",
                user_id="user_eng",
                user_role="lead_engineer",
                metadata={"pilot_opt_in": True, "allow_pilot": True},
                execution_policy="pilot",
                input={"system": _MOCK_SYSTEM, "pilot_opt_in": True},
            )
            with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
                res = await orchestrator.execute(req)
                assert res.success is False
                assert res.status == "rejected"
                assert "POLICY_DENIED" in res.errors[0]

    async def test_client_pilot_opt_in_cannot_bypass_disabled_feature_flag(self, pilot_gate_env):
        """Client sending pilot_opt_in=True must still be rejected when server flag is OFF."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            metadata={"pilot_opt_in": True, "allow_pilot": True},
            input={"system": _MOCK_SYSTEM, "pilot_opt_in": True},
            execution_policy="pilot",
            provider_policy="pilot",
        )

        with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert "PILOT_FEATURE_FLAG_DISABLED" in res.errors[0]

    async def test_client_allow_pilot_cannot_bypass_disabled_feature_flag(self, pilot_gate_env):
        """Client sending allow_pilot in metadata must be rejected when server flag is OFF."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            metadata={"allow_pilot": True},
            input={"system": _MOCK_SYSTEM},
        )

        with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert "PILOT_FEATURE_FLAG_DISABLED" in res.errors[0]

    async def test_client_execution_policy_pilot_cannot_bypass_disabled_flag(self, pilot_gate_env):
        """Client setting execution_policy='pilot' must not enable pilot without server flag."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            execution_policy="pilot",
            input={"system": _MOCK_SYSTEM},
        )

        with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"

    async def test_server_flag_enabled_allows_pilot_capability(self, pilot_gate_env):
        """When server feature flag is ON + grant + independent approval, PILOT capability succeeds."""
        from services.execution_orchestrator import CanonicalExecutionResult

        orchestrator = ExecutionOrchestrator()
        mock_input = {"system": _MOCK_SYSTEM.model_dump() if hasattr(_MOCK_SYSTEM, "model_dump") else _MOCK_SYSTEM}
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            args=mock_input,
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )

        mock_res = CanonicalExecutionResult(
            execution_id=req.execution_id,
            request_id=req.request_id,
            capability_id=req.capability_id,
            capability_version="1.0.0",
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            executor_kind="agent",
            provider="agent",
            solver="TestPilotAgent",
            status="completed",
            success=True,
            data={"synced": True},
        )

        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            with patch.object(orchestrator.get_executor("agent"), "execute", return_value=mock_res):
                res = await orchestrator.execute(req)
                assert res.success is True, res.errors
                assert res.status == "completed"

    async def test_dual_control_pilot_requires_both_flag_and_approval(self, pilot_gate_env):
        """Dual-control PILOT capability must require flag AND verified approval."""
        orchestrator = ExecutionOrchestrator()

        # 1. Flag ON but NO approval context -> rejected
        req_no_approval = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res1 = await orchestrator.execute(req_no_approval)
            assert res1.success is False
            assert res1.status == "rejected"

        # 2. Flag OFF even with approval context -> rejected
        req_with_approval = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approved": True, "approver": "lead_admin"},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
            res2 = await orchestrator.execute(req_with_approval)
            assert res2.success is False
            assert res2.status == "rejected"

    async def test_disabled_capability_fails_closed_regardless_of_client_inputs(self, pilot_gate_env):
        """DISABLED capability cannot be enabled by client input or flags; generative_design fails closed when flag OFF."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["disabled_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            metadata={"pilot_opt_in": True, "allow_pilot": True},
            execution_policy="pilot",
            input={"system": _MOCK_SYSTEM},
        )

        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert "CAPABILITY_DISABLED" in res.errors[0]

        # generative_design is PRODUCTION but strictly fail-closed when its flag is OFF
        req_gd = ExecutionRequest(
            capability_id="generative_design",
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="engineer",
            metadata={"pilot_opt_in": True, "allow_pilot": True},
            execution_policy="pilot",
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=False):
            res_gd = await orchestrator.execute(req_gd)
            assert res_gd.success is False
            assert res_gd.status == "rejected"
            assert "FEATURE_FLAG_DISABLED" in res_gd.errors[0]

    async def test_pe_stamp_in_study_request_does_not_synthesize_approved_true(self):
        """Presence of pe_stamp in client request must NOT synthesize approved=True."""
        from unittest.mock import MagicMock

        from services.execution_request import ExecutionRequest

        mock_sr = MagicMock()
        mock_sr.task_id = "test_sr_1"
        mock_sr.study_type = "load_flow"
        mock_sr.parameters = {"param1": "val1"}
        mock_sr.system = {"buses": []}
        mock_sr.pe_stamp = {"engineer": "Eng. John", "license": "PE-12345"}

        req = ExecutionRequest.from_study_request(
            study_request=mock_sr,
            tenant_id="tenant_1",
            user_id="user_1",
        )
        assert req.approval_context is not None
        assert req.approval_context.get("approved") is False
        assert req.approval_context.get("pe_stamp") == {"engineer": "Eng. John", "license": "PE-12345"}

    async def test_client_synthesized_approval_rejected_as_unverified_assertion(self, pilot_gate_env):
        """Client-synthesized approval dict without server approval record is rejected."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            approval_context={"approved": True, "approver_id": "user_attacker"},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("UNVERIFIED_APPROVAL_ASSERTION" in err for err in res.errors)

    async def test_fabricated_dictionary_cannot_authorize_without_persisted_record(self, pilot_gate_env):
        """A fabricated approval_record dictionary without a real persisted DB record fails closed."""
        orchestrator = ExecutionOrchestrator()
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            approval_context={
                "approved": True,
                "approval_record": {
                    "id": "fabricated-uuid-not-in-db",
                    "status": "approved",
                    "requested_by_user_id": "user_attacker",
                    "decided_by_user_id": "admin_other",
                    "decided_by_role": "admin",
                    "tenant_id": "tenant_pilot_test",
                    "tool": pilot_gate_env["pilot_cap"],
                },
            },
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("APPROVAL_NOT_FOUND" in err for err in res.errors)

    async def test_forged_approval_context_without_distinct_approver_is_rejected(self, pilot_gate_env):
        """Self-approval in persisted server record must be rejected with MAKER_CHECKER_VIOLATION."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_attacker",
            decided_by="user_attacker",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_attacker",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("MAKER_CHECKER_VIOLATION" in err for err in res.errors)

    async def test_forged_approval_context_missing_approver_fails_closed(self, pilot_gate_env):
        """Approval record without verified approver identity fails closed with APPROVAL_REQUIRED."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("APPROVAL_REQUIRED" in err or "approver" in err.lower() for err in res.errors)

    async def test_expired_approval_record_fails_closed(self, pilot_gate_env):
        """Approval record past expiration timestamp is rejected."""
        orchestrator = ExecutionOrchestrator()
        past_time = datetime(2020, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            expires_at=past_time,
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("APPROVAL_EXPIRED" in err for err in res.errors)

    async def test_cross_tenant_approval_record_fails_closed(self, pilot_gate_env):
        """Approval record from different tenant is rejected."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="other_tenant",
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("CROSS_TENANT_FORBIDDEN" in err for err in res.errors)

    async def test_payload_tampering_after_approval_fails_closed(self, pilot_gate_env):
        """Altering execution arguments after server approval fails closed with PAYLOAD_MISMATCH."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            args={"system": {"buses": [{"bus_id": 1, "base_kv": 132.0, "bus_type": "slack"}]}},
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM, "tampered_field": "dangerous_override"},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("PAYLOAD_MISMATCH" in err for err in res.errors)

    async def test_replayed_approval_record_fails_closed(self, pilot_gate_env):
        """Approval record with status 'executing' or 'completed' cannot be replayed."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            status="completed",
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("APPROVAL_ALREADY_CONSUMED" in err for err in res.errors)

    async def test_unauthorized_approver_role_fails_closed(self, pilot_gate_env):
        """Approver with unauthorized role (e.g. 'viewer') fails closed."""
        orchestrator = ExecutionOrchestrator()
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="user_viewer",
            decided_by_role="viewer",
            tenant_id="tenant_pilot_test",
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            res = await orchestrator.execute(req)
            assert res.success is False
            assert res.status == "rejected"
            assert any("UNAUTHORIZED_APPROVER_ROLE" in err for err in res.errors)

    async def test_valid_dual_control_with_independent_approver_succeeds(self, pilot_gate_env):
        """Valid server approval record from an authorized independent approver passes gate."""
        from services.execution_orchestrator import CanonicalExecutionResult

        orchestrator = ExecutionOrchestrator()
        mock_input = {"system": _MOCK_SYSTEM.model_dump() if hasattr(_MOCK_SYSTEM, "model_dump") else _MOCK_SYSTEM}
        action = await _seed_pending_action(
            tool=pilot_gate_env["pilot_cap"],
            requested_by="user_eng",
            decided_by="admin_other",
            decided_by_role="admin",
            tenant_id="tenant_pilot_test",
            args=mock_input,
        )
        req = ExecutionRequest(
            capability_id=pilot_gate_env["pilot_cap"],
            tenant_id="tenant_pilot_test",
            user_id="user_eng",
            user_role="lead_engineer",
            approval_context={"approval_id": action.id},
            input={"system": _MOCK_SYSTEM},
        )
        mock_res = CanonicalExecutionResult(
            execution_id=req.execution_id,
            request_id=req.request_id,
            capability_id=req.capability_id,
            capability_version="1.0.0",
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            executor_kind="agent",
            provider="agent",
            solver="TestPilotAgent",
            status="completed",
            success=True,
            data={"scada_ok": True},
        )
        with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
            with patch.object(orchestrator.get_executor("agent"), "execute", return_value=mock_res):
                res = await orchestrator.execute(req)
                assert res.success is True, res.errors
                assert res.status == "completed"
