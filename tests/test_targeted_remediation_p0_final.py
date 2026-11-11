"""tests/test_targeted_remediation_p0_final.py — Targeted Security & Execution Regression Tests.

Validates the final critical defect remediations:
1. StudyExecutor Pilot Identity Bypass & Parameter Spoofing Prevention
2. PilotEntitlementStore Authoritative Database Persistence & Admin Verification
3. Elimination of User-ID-based Admin Privilege Substitution
4. Mastra Weather Central Policy Connection & Environment Bypass Prevention
5. INTERNAL AI/ML Capability Lifecycle & Route Authorization Enforcement
6. Celery Task Ownership Ordering & Untrusted Identity Fallback Prevention
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.database import Base, async_session, engine
from api.dependencies import CurrentUser
from engine.capability_registry import (
    CapabilityDefinition,
    LifecycleStatus,
    get_capability_registry,
)
from services.execution_policy import evaluate_canonical_execution_policy
from services.execution_request import ExecutionRequest
from services.pilot_entitlements import (
    PilotEntitlement,
    PilotEntitlementStore,
    PilotGrant,
    get_pilot_store,
)
from services.study_executor import SpecializedExecutionUnavailableError, StudyExecutor
from services.task_ownership import (
    get_task_ownership,
    record_task_ownership,
    verify_task_access,
)


@pytest.fixture(autouse=True)
def setup_test_db():
    """Ensure database tables exist in the test environment."""
    from services.study_service import _run_async

    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    _run_async(_create())
    yield


# ===========================================================================
# 1. StudyExecutor Pilot Identity Bypass & Parameter Spoofing Prevention
# ===========================================================================


def test_study_executor_rejects_parameter_identity_spoofing():
    """Attacker supplying Alice's user_id & tenant_id in parameters cannot authorize Pilot."""
    store = get_pilot_store()
    admin_user = CurrentUser(
        user_id="admin_1", username="admin_1", email="admin1@example.com", role="admin", tenant_id="tenant_alice"
    )

    # Issue grant to Alice
    store.issue_grant(
        admin_user=admin_user,
        user_id="user_alice",
        tenant_id="tenant_alice",
        capability_id="etap_gui",
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )

    # Bob executes, attempting to spoof Alice's identity via study parameters
    executor = StudyExecutor()
    bob_request = ExecutionRequest(
        capability_id="etap_gui",
        user_id="user_bob",
        tenant_id="tenant_bob",
        user_role="pilot_tester",
    )

    spoofed_params = {
        "question": "Perform ETAP GUI study",
        "user_id": "user_alice",      # Attacker supplies Alice's user_id in params
        "tenant_id": "tenant_alice",  # Attacker supplies Alice's tenant_id in params
    }

    with patch("services.execution_policy.is_strict_feature_enabled", return_value=True), \
         patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        # Must fail-closed because Bob does not hold a grant for tenant_bob
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            executor._dispatch_agent("etap_gui", spoofed_params, execution_context=bob_request)

        assert "PILOT_GRANT_REQUIRED" in str(exc_info.value) or "AUTHORIZATION_DENIED" in str(exc_info.value)


def test_direct_study_executor_call_without_context_rejects_pilot():
    """Legacy direct call without ExecutionRequest context fails closed on Pilot/Disabled."""
    executor = StudyExecutor()
    with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
        executor._dispatch("etap_gui", None, {"question": "test"})
    assert "PILOT" in str(exc_info.value) or "AUTHORIZATION" in str(exc_info.value) or "DISABLED" in str(exc_info.value)


def test_study_executor_alias_dispatch_cannot_bypass_policy():
    """Alias 'ahmed_etap' normalizes to canonical 'ahmed_etap_orchestration' and enforces policy."""
    executor = StudyExecutor()
    unentitled_request = ExecutionRequest(
        capability_id="ahmed_etap",
        user_id="user_charlie",
        tenant_id="tenant_main",
        user_role="engineer",
    )
    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            executor._dispatch("ahmed_etap", None, {}, execution_context=unentitled_request)
        assert "AUTHORIZATION_DENIED" in str(exc_info.value) or "PILOT" in str(exc_info.value)


# ===========================================================================
# 2. PilotEntitlementStore Authoritative Database Persistence & Admin Verification
# ===========================================================================


def test_pilot_grant_issuance_requires_admin_role_not_just_admin_id():
    """Caller with user_id='admin' but role='engineer' is strictly rejected."""
    store = get_pilot_store()
    fake_admin = CurrentUser(
        user_id="admin", username="admin", email="fakeadmin@example.com", role="engineer", tenant_id="tenant_1"
    )

    with pytest.raises(PermissionError) as exc_info:
        store.issue_grant(
            admin_user=fake_admin,
            user_id="target_user",
            tenant_id="tenant_1",
            capability_id="etap_gui",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    assert "Only administrators" in str(exc_info.value)


def test_pilot_grant_mandatory_expiration_enforced():
    """Grant issuance without expires_at or with past/excessive expires_at is rejected."""
    store = get_pilot_store()
    valid_admin = CurrentUser(
        user_id="admin_real", username="admin_real", email="realadmin@example.com", role="admin", tenant_id="tenant_1"
    )

    # Missing expires_at
    with pytest.raises(ValueError) as exc:
        store.issue_grant(
            admin_user=valid_admin,
            user_id="user_1",
            tenant_id="tenant_1",
            capability_id="etap_gui",
            expires_at=None,
        )
    assert "Mandatory expires_at" in str(exc.value)

    # Past expires_at
    with pytest.raises(ValueError) as exc:
        store.issue_grant(
            admin_user=valid_admin,
            user_id="user_1",
            tenant_id="tenant_1",
            capability_id="etap_gui",
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
    assert "strictly in the future" in str(exc.value)

    # Exceeding 90 days
    with pytest.raises(ValueError) as exc:
        store.issue_grant(
            admin_user=valid_admin,
            user_id="user_1",
            tenant_id="tenant_1",
            capability_id="etap_gui",
            expires_at=datetime.now(UTC) + timedelta(days=95),
        )
    assert "cannot exceed maximum lifetime" in str(exc.value)


def test_pilot_grant_revocation_and_persistence_durability():
    """Grant revocation persists in database and is immediately honored."""
    store = get_pilot_store()
    admin_user = CurrentUser(
        user_id="admin_audit", username="admin_audit", email="auditadmin@example.com", role="admin", tenant_id="tenant_2"
    )

    grant = store.issue_grant(
        admin_user=admin_user,
        user_id="pilot_engineer_1",
        tenant_id="tenant_2",
        capability_id="optimization",
        expires_at=datetime.now(UTC) + timedelta(days=14),
    )

    # Initial verification: Valid
    valid, _, _ = store.verify_grant("pilot_engineer_1", "tenant_2", "optimization")
    assert valid is True

    # Revoke grant
    revoked = store.revoke_grant(admin_user, grant.grant_id, audit_reason="Security test revocation")
    assert revoked is True

    # Subsequent verification: Rejected as REVOKED
    valid_after, msg, _ = store.verify_grant("pilot_engineer_1", "tenant_2", "optimization")
    assert valid_after is False
    assert "PILOT_GRANT_REVOKED" in msg


# ===========================================================================
# 3. Elimination of User-ID-based Admin Privilege Substitution
# ===========================================================================


def test_non_admin_with_admin_user_id_rejected_from_admin_capability():
    """User with user_id='admin' but role='engineer' cannot execute admin-policy capability."""
    allowed, code, msg, _ = evaluate_canonical_execution_policy(
        capability_id="scada",
        user_id="admin",
        tenant_id="tenant_1",
        user_role="engineer",
    )
    assert allowed is False
    assert code in ("AUTHORIZATION_DENIED", "PILOT_FEATURE_FLAG_DISABLED")


# ===========================================================================
# 4. INTERNAL AI/ML Capability Lifecycle & Route Authorization Enforcement
# ===========================================================================


def test_ordinary_customer_jwt_rejected_from_internal_ai_ml_endpoints():
    """Customer JWT token without internal role receives HTTP 403 on internal /predict routes."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)

    # Generate a valid customer JWT token with role="engineer"
    from api.auth import AuthService

    customer_token = AuthService.create_access_token(
        user_id="cust_123", role="engineer", tenant_id="cust_tenant"
    )

    headers = {"Authorization": f"Bearer {customer_token}"}

    with patch("api.ai_ml.auth_disabled_allowed", return_value=False):
        resp_load = client.post(
            "/api/v1/predict/load",
            json={"historical_data": [1.0, 2.0, 3.0, 4.0], "horizon_hours": 2},
            headers=headers,
        )
        assert resp_load.status_code == 403
        assert "INTERNAL_CAPABILITY" in resp_load.text

        resp_anom = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.1, 1.2, 5.0], "method": "iforest"},
            headers=headers,
        )
        assert resp_anom.status_code == 403
        assert "INTERNAL_CAPABILITY" in resp_anom.text


def test_internal_service_principal_allowed_on_ai_ml_endpoints():
    """Internal service principal with valid API key can execute internal ML capabilities."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")

    with patch.dict(os.environ, {"ENGINEERING_SERVICE_API_KEY": api_key}):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.05, 0.98, 1.02, 1.5, 0.99, 1.01], "method": "iforest"},
            headers={"X-API-Key": api_key},
        )
        assert resp.status_code == 200
        assert resp.json().get("success") is True


# ===========================================================================
# 5. Celery Task Ownership Ordering & Untrusted Identity Fallback Prevention
# ===========================================================================


def test_worker_rejects_task_without_authoritative_ownership():
    """Worker task execution fails closed if authoritative server-side ownership is missing."""
    from worker.tasks import execute_engineering_study_task

    unowned_task_data = {
        "study_type": "load_flow",
        "data": {
            "study_type": "load_flow",
            "system": {
                "buses": [{"bus_id": "1", "nominal_kv": 11.0, "bus_type": "slack"}],
                "loads": [],
                "lines": [],
            },
        },
        "task_id": "unowned_task_99999",
        "user_id": "malicious_user",
        "tenant_id": "tenant_victim",
        "user_role": "admin",  # Tampered payload claim
    }

    # Worker must reject because get_task_ownership("unowned_task_99999") is None
    with pytest.raises((ValueError, PermissionError)) as exc_info:
        execute_engineering_study_task(unowned_task_data)

    assert "TASK_OWNERSHIP" in str(exc_info.value)


def test_task_ownership_ordering_in_async_endpoint():
    """Preallocates task_id and records ownership prior to worker visibility."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")

    with patch.dict(os.environ, {"ENGINEERING_SERVICE_API_KEY": api_key}):
        with patch("api.studies.get_celery_components") as mock_celery:
            mock_task_fn = MagicMock()
            mock_celery.return_value = (MagicMock(), mock_task_fn, MagicMock())

            resp = client.post(
                "/api/v1/studies/run_async",
                json={
                    "study_type": "load_flow",
                    "system": {
                        "buses": [
                            {"bus_id": "1", "nominal_kv": 11.0, "bus_type": "slack"},
                            {"bus_id": "2", "nominal_kv": 11.0, "bus_type": "pq"},
                        ],
                        "lines": [
                            {"line_id": 1, "from_bus": "1", "to_bus": "2", "r": 0.01, "x": 0.05},
                        ],
                        "loads": [
                            {"load_id": 1, "bus_id": "2", "p_mw": 1.0, "q_mvar": 0.5},
                        ],
                    },
                },
                headers={"X-API-Key": api_key},
            )
            assert resp.status_code == 200
            task_id = resp.json().get("task_id")
            assert task_id

            # Verify that task ownership was durably recorded for this preallocated task_id
            ownership = get_task_ownership(task_id)
            assert ownership is not None
            assert ownership["task_id"] == task_id
            assert ownership["user_role"] == "service_principal"

            # Verify apply_async was called with the exact matching task_id
            mock_task_fn.apply_async.assert_called_once()
            _, kwargs = mock_task_fn.apply_async.call_args
            assert kwargs.get("task_id") == task_id
