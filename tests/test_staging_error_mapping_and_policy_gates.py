"""
tests/test_staging_error_mapping_and_policy_gates.py

Authoritative regression test suite validating:
1. API contract and structured policy error mapping in api/shared_handlers.py (HF Space endpoint)
2. API error mapping in api/studies.py (Full study API endpoint)
3. Strict fail-closed policy classification in test harness test_canonical_local_execution()
4. Distinction between genuine policy denials (HTTP 403), validation errors (HTTP 422/400),
   and server exceptions (HTTP 500)
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.shared_handlers import run_study_lightweight
from core_model.specs import BusSpec, SystemSpec
from services.execution_orchestrator import CanonicalExecutionResult

_MOCK_SYSTEM = {
    "base_mva": 100.0,
    "buses": [{"bus_id": 1, "base_kv": 132.0, "bus_type": "slack"}],
    "lines": [],
}


class DummyUser:
    def __init__(self, user_id: str = "test_eng", role: str = "engineer", tenant_id: str = "test_tenant"):
        self.user_id = user_id
        self.role = role
        self.tenant_id = tenant_id


class DummyLeadUser:
    def __init__(self, user_id: str = "lead_eng", role: str = "lead_engineer", tenant_id: str = "test_tenant"):
        self.user_id = user_id
        self.role = role
        self.tenant_id = tenant_id


class DummyAdminUser:
    def __init__(self, user_id: str = "admin_eng", role: str = "admin", tenant_id: str = "test_tenant"):
        self.user_id = user_id
        self.role = role
        self.tenant_id = tenant_id


# ─────────────────────────────────────────────────────────────────────────────
# 1. Tests for api/shared_handlers.py (HF Space / Lightweight Handler)
# ─────────────────────────────────────────────────────────────────────────────

def test_shared_handler_unknown_study_type_returns_http_400():
    res = run_study_lightweight(
        study_type="invalid_unknown_study_type",
        system=_MOCK_SYSTEM,
        parameters={},
    )
    assert res.get("_status") == 400
    assert "Unknown study_type" in res.get("error", "")


def test_shared_handler_pilot_digital_twin_returns_http_403_structured():
    res = run_study_lightweight(
        study_type="digital_twin",
        system=_MOCK_SYSTEM,
        parameters={"action": "sync_state"},
        user=DummyUser(),
    )
    assert res.get("_status") == 403
    assert res.get("status") == "failed"
    assert "POLICY_DENIED" in res.get("error", "")


def test_shared_handler_pilot_etap_gui_returns_http_403_structured():
    res = run_study_lightweight(
        study_type="etap_gui",
        system=_MOCK_SYSTEM,
        parameters={"question": "Navigate to load flow toolbar"},
        user=DummyUser(),
    )
    assert res.get("_status") == 403
    assert res.get("status") == "failed"
    assert "POLICY_DENIED" in res.get("error", "")


def test_shared_handler_disabled_generative_design_returns_http_403_structured():
    res = run_study_lightweight(
        study_type="generative_design",
        system=_MOCK_SYSTEM,
        parameters={"substation_type": "industrial"},
        user=DummyUser(),
    )
    assert res.get("_status") == 403
    assert res.get("status") == "failed"
    assert "POLICY_DENIED" in res.get("error", "")


def test_shared_handler_disabled_breaker_duty_returns_http_403_structured():
    res = run_study_lightweight(
        study_type="breaker_duty",
        system=_MOCK_SYSTEM,
        parameters={"bus_id": 1},
        user=DummyUser(),
    )
    assert res.get("_status") == 403
    assert res.get("status") == "failed"
    assert "PILOT_FEATURE_FLAG_DISABLED" in res.get("error", "")


def test_shared_handler_optimization_returns_http_403_structured():
    res = run_study_lightweight(
        study_type="optimization",
        system=_MOCK_SYSTEM,
        parameters={"algorithm": "pso"},
        user=DummyUser(),
    )
    assert res.get("_status") == 403
    assert res.get("status") == "failed"
    assert "PILOT_FEATURE_FLAG_DISABLED" in res.get("error", "")


def test_shared_handler_role_authorization_denied_returns_http_403():
    # scada is permanently blocked by GATED_CAPABILITY_KEYS policy
    res = run_study_lightweight(
        study_type="scada",
        system=_MOCK_SYSTEM,
        parameters={"protocol": "IEC61850"},
        user=DummyUser(role="engineer"),
    )
    assert res.get("_status") == 403
    assert "POLICY_DENIED" in res.get("error", "")


def test_shared_handler_server_exception_returns_http_500_not_policy_denial():
    with patch("services.execution_orchestrator.ExecutionOrchestrator.execute", side_effect=RuntimeError("Engine crashed unexpectedly")):
        res = run_study_lightweight(
            study_type="load_flow",
            system=_MOCK_SYSTEM,
            parameters={},
            user=DummyUser(),
        )
        assert res.get("_status") == 500
        assert "Internal execution failure" in res.get("error", "")


# ─────────────────────────────────────────────────────────────────────────────
# 2. Tests for api/studies.py (Full Study Route)
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_api_studies_pilot_returns_http_403():
    from fastapi import Request

    from api.studies import StudyRequest, run_study

    dummy_req = Request(scope={"type": "http", "method": "POST", "path": "/api/v1/studies/run", "headers": []})
    dummy_req.state.tenant_id = "test_tenant"

    # Non-hard-gated PILOT capability returns PILOT_FEATURE_FLAG_DISABLED
    payload_opt = StudyRequest(
        study_type="optimization",
        system=_MOCK_SYSTEM,
        parameters={"optimization_type": "filter_design"},
    )
    with pytest.raises(HTTPException) as exc_opt:
        await run_study(
            payload=payload_opt,
            req=dummy_req,
            user=DummyUser(),
            user_id="test_eng",
            tenant_id="test_tenant",
        )
    assert exc_opt.value.status_code == 403
    assert "PILOT_FEATURE_FLAG_DISABLED" in exc_opt.value.detail

    # Hard-gated PILOT capability returns POLICY_DENIED
    payload_dt = StudyRequest(
        study_type="digital_twin",
        system=_MOCK_SYSTEM,
        parameters={"action": "sync_state"},
    )
    with pytest.raises(HTTPException) as exc_dt:
        await run_study(
            payload=payload_dt,
            req=dummy_req,
            user=DummyUser(),
            user_id="test_eng",
            tenant_id="test_tenant",
        )
    assert exc_dt.value.status_code == 403
    assert "POLICY_DENIED" in exc_dt.value.detail


@pytest.mark.asyncio
async def test_api_studies_disabled_returns_http_403():
    from fastapi import Request

    from api.studies import StudyRequest, run_study

    payload = StudyRequest(
        study_type="generative_design",
        system=_MOCK_SYSTEM,
        parameters={"substation_type": "industrial"},
    )
    dummy_req = Request(scope={"type": "http", "method": "POST", "path": "/api/v1/studies/run", "headers": []})
    dummy_req.state.tenant_id = "test_tenant"

    with pytest.raises(HTTPException) as exc_info:
        await run_study(
            payload=payload,
            req=dummy_req,
            user=DummyUser(),
            user_id="test_eng",
            tenant_id="test_tenant",
        )
    assert exc_info.value.status_code == 403
    assert "FEATURE_FLAG_DISABLED" in exc_info.value.detail


# ─────────────────────────────────────────────────────────────────────────────
# 3. Tests for Test Harness Policy Classification Logic
# ─────────────────────────────────────────────────────────────────────────────

def test_harness_policy_classification_logic():
    """Verify that only structured policy denial reasons yield EXPECTED_POLICY_BLOCK."""
    from engine.capability_registry import get_capability_definition
    from scripts.test_all_engineering_capabilities import test_canonical_local_execution

    cap_def = get_capability_definition("digital_twin")
    res = test_canonical_local_execution("digital_twin", cap_def)

    # Must be EXPECTED_POLICY_BLOCK because digital_twin is policy-gated
    assert res["status"] == "EXPECTED_POLICY_BLOCK"
    assert "POLICY_DENIED" in res["evidence"]


def test_harness_policy_classification_fails_on_generic_error():
    """If an orchestrator fails with an unhandled exception or generic error, it must NOT be classified as EXPECTED_POLICY_BLOCK."""
    from engine.capability_registry import get_capability_definition

    cap_def = get_capability_definition("digital_twin")

    # Simulate unexpected failure without structured policy reason
    bogus_res = CanonicalExecutionResult(
        execution_id="test_err",
        request_id="test_req",
        capability_id="digital_twin",
        capability_version="1.0.0",
        tenant_id="t1",
        user_id="u1",
        executor_kind="agent",
        provider="agent",
        solver="none",
        status="failed",
        success=False,
        data={},
        errors=["Unexpected internal solver KeyError: 'unhandled'"],
    )

    with patch("services.execution_orchestrator.ExecutionOrchestrator.execute", AsyncMock(return_value=bogus_res)):
        from scripts.test_all_engineering_capabilities import test_canonical_local_execution
        res = test_canonical_local_execution("digital_twin", cap_def)
        assert res["status"] == "FAIL"
        assert "Expected structured policy rejection" in res["evidence"]
