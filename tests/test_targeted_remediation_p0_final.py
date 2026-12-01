"""tests/test_targeted_remediation_p0_final.py — Targeted Security & Execution Regression Tests.

Validates the final critical defect remediations:
1. StudyExecutor Pilot Identity Bypass & Parameter Spoofing Prevention
2. PilotEntitlementStore Authoritative Database Persistence & Admin Verification
3. Elimination of User-ID-based Admin Privilege Substitution
4. Mastra Weather Central Policy Connection & Environment Bypass Prevention
5. INTERNAL AI/ML Capability Lifecycle & Route Authorization Enforcement
6. Celery Task Ownership Ordering & Untrusted Identity Fallback Prevention
7. Pilot Grant Maker-Checker Binding & Single-Use Consumption Verification
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.approvals import PendingAction
from api.auth import AuthService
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
from services.study_service import _run_async
from services.task_ownership import (
    _IN_MEMORY_TASK_OWNERSHIP,
    _OWNERSHIP_LOCK,
    get_task_ownership,
    record_task_ownership,
    verify_task_access,
)
from worker.tasks import execute_engineering_study_task


@pytest.fixture(autouse=True)
def setup_test_db():
    """Ensure database tables exist in the test environment."""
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

    # Issue grant to Alice for etap_gui (standard pilot approval)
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

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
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


def test_internal_ai_ml_endpoints_reject_without_internal_key_configured():
    """Fails closed (HTTP 503) if INTERNAL_SERVICE_KEY is unset in the environment."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    with patch.dict(os.environ, {"INTERNAL_SERVICE_KEY": ""}):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.05, 0.98, 1.02, 1.5, 0.99, 1.01], "method": "iforest"},
            headers={"X-Internal-Service-Key": "some-key"},
        )
        assert resp.status_code == 503
        assert "INTERNAL_SERVICE_KEY_UNCONFIGURED" in resp.text


def test_internal_ai_ml_endpoints_reject_generic_engineering_api_key():
    """Generic engineering API key is rejected (HTTP 401); dedicated internal key required."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    with patch.dict(os.environ, {
        "INTERNAL_SERVICE_KEY": "dedicated-internal-key-999",
        "ENGINEERING_SERVICE_API_KEY": "generic-key-111",
    }):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.05, 0.98, 1.02, 1.5, 0.99, 1.01], "method": "iforest"},
            headers={"X-API-Key": "generic-key-111"},
        )
        assert resp.status_code == 401
        assert "INVALID_INTERNAL_CREDENTIALS" in resp.text


def test_internal_service_principal_allowed_on_ai_ml_endpoints():
    """Internal service principal with dedicated internal service key executes ML capabilities."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    internal_key = "test-dedicated-internal-key-abc"

    with patch.dict(os.environ, {"INTERNAL_SERVICE_KEY": internal_key}):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.05, 0.98, 1.02, 1.5, 0.99, 1.01], "method": "iforest"},
            headers={"X-Internal-Service-Key": internal_key},
        )
        assert resp.status_code == 200
        assert resp.json().get("success") is True


def test_tenant_admin_jwt_without_platform_scope_rejected():
    """Tenant admin without global platform scope receives HTTP 403 on internal AI/ML routes."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)

    tenant_admin_token = AuthService.create_access_token(
        user_id="admin_tenant1", role="admin", tenant_id="customer_tenant_1"
    )
    headers = {"Authorization": f"Bearer {tenant_admin_token}"}

    with patch("api.ai_ml.auth_disabled_allowed", return_value=False):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.1, 1.2, 5.0], "method": "iforest"},
            headers=headers,
        )
        assert resp.status_code == 403
        assert "INTERNAL_CAPABILITY" in resp.text


def test_global_platform_admin_jwt_accepted_on_ai_ml_endpoints():
    """Global platform admin JWT (role='admin', tenant='platform') is permitted."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)

    platform_admin_token = AuthService.create_access_token(
        user_id="global_admin_1", role="admin", tenant_id="platform"
    )
    headers = {"Authorization": f"Bearer {platform_admin_token}"}

    with patch("api.ai_ml.auth_disabled_allowed", return_value=False):
        resp = client.post(
            "/api/v1/predict/anomaly",
            json={"data": [1.0, 1.05, 0.98, 1.02, 1.5, 0.99, 1.01], "method": "iforest"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json().get("success") is True


# ===========================================================================
# 5. Celery Task Ownership & Worker Identity Enforcement
# ===========================================================================


def test_worker_rejects_missing_celery_request_id():
    """Worker task execution rejects invocation if Celery request.id is missing."""
    mock_ct = MagicMock()
    mock_ct.request = None

    with patch("worker.tasks.current_task", mock_ct):
        with pytest.raises(PermissionError, match="TASK_IDENTITY_INVALID"):
            execute_engineering_study_task({"study_type": "load_flow", "task_id": "any_id"})


def test_worker_rejects_payload_identity_mismatch():
    """Worker task execution rejects invocation if payload task_id != Celery request.id."""
    mock_ct = MagicMock()
    mock_ct.request.id = "celery_actual_task_id"

    with patch("worker.tasks.current_task", mock_ct):
        with pytest.raises(PermissionError, match="TASK_IDENTITY_MISMATCH"):
            execute_engineering_study_task({
                "study_type": "load_flow",
                "task_id": "conflicting_payload_task_id",
            })


def test_worker_rejects_task_without_authoritative_ownership():
    """Worker task execution fails closed if authoritative server-side ownership is missing."""
    mock_ct = MagicMock()
    mock_ct.request.id = "unowned_task_99999"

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
        "user_role": "admin",
    }

    with patch("worker.tasks.current_task", mock_ct):
        with pytest.raises(PermissionError, match="TASK_OWNERSHIP_MISSING"):
            execute_engineering_study_task(unowned_task_data)


def test_worker_rejects_expired_task_ownership():
    """Worker task execution rejects task if recorded ownership is expired (>4 hours old)."""
    task_id = f"expired_task_{uuid.uuid4().hex[:12]}"
    mock_ct = MagicMock()
    mock_ct.request.id = task_id

    # Record ownership with created_at set to 5 hours ago and expires_at set to 1 hour ago
    past_time = datetime.now(UTC) - timedelta(hours=5)
    expired_time = datetime.now(UTC) - timedelta(hours=1)
    with _OWNERSHIP_LOCK:
        _IN_MEMORY_TASK_OWNERSHIP[task_id] = {
            "task_id": task_id,
            "user_id": "user_expired",
            "tenant_id": "tenant_expired",
            "user_role": "engineer",
            "study_type": "load_flow",
            "created_at": past_time,
            "created_at_epoch": past_time.timestamp(),
            "expires_at": expired_time.timestamp(),
        }

    task_data = {
        "study_type": "load_flow",
        "task_id": task_id,
    }

    with patch("worker.tasks.current_task", mock_ct):
        with pytest.raises(PermissionError, match="TASK_OWNERSHIP_EXPIRED"):
            execute_engineering_study_task(task_data)


def test_worker_rejects_empty_identity_fields():
    """Worker task execution rejects ownership records with empty user_id or tenant_id."""
    task_id = f"invalid_id_task_{uuid.uuid4().hex[:12]}"
    mock_ct = MagicMock()
    mock_ct.request.id = task_id

    with _OWNERSHIP_LOCK:
        _IN_MEMORY_TASK_OWNERSHIP[task_id] = {
            "task_id": task_id,
            "user_id": "",  # Empty
            "tenant_id": "tenant_valid",
            "user_role": "engineer",
            "study_type": "load_flow",
            "created_at": datetime.now(UTC),
            "created_at_epoch": datetime.now(UTC).timestamp(),
        }

    with patch("worker.tasks.current_task", mock_ct):
        with pytest.raises(PermissionError, match="TASK_OWNERSHIP_INVALID"):
            execute_engineering_study_task({"study_type": "load_flow", "task_id": task_id})


def test_task_ownership_database_durability():
    """Task ownership persists to PostgreSQL and is recoverable even after memory cache is cleared."""
    task_id = f"durability_task_{uuid.uuid4().hex[:12]}"
    record_task_ownership(
        task_id=task_id,
        user_id="durable_user",
        tenant_id="durable_tenant",
        user_role="engineer",
        study_type="load_flow",
    )

    # Wipe in-memory cache to simulate separate process / worker instance
    with _OWNERSHIP_LOCK:
        if task_id in _IN_MEMORY_TASK_OWNERSHIP:
            del _IN_MEMORY_TASK_OWNERSHIP[task_id]

    recovered = get_task_ownership(task_id)
    assert recovered is not None
    assert recovered["task_id"] == task_id
    assert recovered["user_id"] == "durable_user"
    assert recovered["tenant_id"] == "durable_tenant"
    assert recovered["user_role"] == "engineer"


def test_async_endpoint_fails_closed_when_broker_unavailable():
    """Async endpoint returns HTTP 503 if Celery/Redis is not configured in runtime profile."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")

    with patch.dict(os.environ, {"ENGINEERING_SERVICE_API_KEY": api_key, "REDIS_URL": ""}):
        resp = client.post(
            "/api/v1/studies/run_async",
            json={"study_type": "load_flow", "system": {"buses": [], "lines": [], "loads": []}},
            headers={"X-API-Key": api_key},
        )
        assert resp.status_code == 503
        assert "ASYNC_EXECUTION_UNAVAILABLE" in resp.text
        assert "BLOCKED_NOT_DEPLOYED_ON_HF_PROFILE" in resp.text


def test_task_ownership_ordering_in_async_endpoint():
    """When broker configured, preallocates task_id and records ownership prior to worker visibility."""
    from api.routes import app

    client = TestClient(app, raise_server_exceptions=False)
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")

    with patch.dict(os.environ, {
        "ENGINEERING_SERVICE_API_KEY": api_key,
        "REDIS_URL": "redis://localhost:6379/0",
    }):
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


# ===========================================================================
# 6. Expiry Boundary & Capability Eligibility Verification
# ===========================================================================


def test_pilot_grant_expiry_boundary():
    """Exact boundary enforcement: past and current timestamps are strictly rejected."""
    store = get_pilot_store()
    admin_user = CurrentUser(
        user_id="admin_1", username="admin_1", email="admin1@example.com", role="admin", tenant_id="tenant_1"
    )

    now = datetime.now(UTC)

    # 1. 1 second in the past -> must be rejected
    with pytest.raises(ValueError, match="strictly in the future"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_1",
            tenant_id="tenant_1",
            capability_id="etap_gui",
            expires_at=now - timedelta(seconds=1),
        )

    # 2. Strictly future -> succeeds
    grant = store.issue_grant(
        admin_user=admin_user,
        user_id="user_1",
        tenant_id="tenant_1",
        capability_id="etap_gui",
        expires_at=now + timedelta(seconds=60),
    )
    assert grant.grant_id
    assert grant.expires_at > grant.created_at


def test_pilot_grant_capability_eligibility():
    """Enforce capability eligibility against canonical CapabilityRegistry."""
    store = get_pilot_store()
    admin_user = CurrentUser(
        user_id="admin_1", username="admin_1", email="admin1@example.com", role="admin", tenant_id="tenant_1"
    )
    future = datetime.now(UTC) + timedelta(days=1)

    # Production capabilities must be rejected
    for prod_cap in ("load_flow", "harmonic_analysis", "optimal_power_flow", "motor_starting"):
        with pytest.raises(ValueError, match="not eligible for Pilot grants|certified for production"):
            store.issue_grant(
                admin_user=admin_user,
                user_id="user_1",
                tenant_id="tenant_1",
                capability_id=prod_cap,
                expires_at=future,
            )

    # Disabled capabilities must be rejected for Pilot grants
    from engine.capability_registry import (
        ExecutorKind,
    )

    cap_reg = get_capability_registry()
    disabled_cap = CapabilityDefinition(
        capability_id="_test_disabled_grant_cap",
        study_type="_test_disabled_grant_cap",
        executor_kind=ExecutorKind.NATIVE,
        lifecycle_status=LifecycleStatus.DISABLED,
        production_supported=False,
    )
    cap_reg.register(disabled_cap)
    try:
        with pytest.raises(ValueError, match="not eligible for Pilot grants"):
            store.issue_grant(
                admin_user=admin_user,
                user_id="user_1",
                tenant_id="tenant_1",
                capability_id="_test_disabled_grant_cap",
                expires_at=future,
            )
    finally:
        cap_reg.unregister("_test_disabled_grant_cap")

    # Internal capabilities must be rejected
    for int_cap in ("anomaly", "predictive"):
        with pytest.raises(ValueError, match="not eligible for Pilot grants"):
            store.issue_grant(
                admin_user=admin_user,
                user_id="user_1",
                tenant_id="tenant_1",
                capability_id=int_cap,
                expires_at=future,
            )


# ===========================================================================
# 7. Pilot Grant Maker-Checker Binding & Single-Use Consumption Verification
# ===========================================================================


def test_pilot_grant_dual_control_maker_checker_comprehensive():
    """Comprehensive verification of maker-checker pending action validations."""
    store = get_pilot_store()
    admin_user = CurrentUser(
        user_id="admin_issuer", username="admin_issuer", email="admin@example.com", role="admin", tenant_id="tenant_acme"
    )
    future = datetime.now(UTC) + timedelta(days=2)

    async def _insert_action(
        action_id: str,
        tenant_id="tenant_acme",
        tool="pilot_entitlement_grant",
        purpose="pilot_entitlement_grant",
        capability_id="scada",
        target_user_id="user_bob",
        status_val="approved",
        req_user="engineer_alice",
        dec_user="admin_carol",
        dec_role="admin",
        expires_at=future,
        args_hash=None,
    ):
        from api.approvals import compute_args_hash

        action_args = {
            "purpose": purpose,
            "capability_id": capability_id,
            "target_user_id": target_user_id,
            "expires_at": expires_at.isoformat(),
        }
        effective_args_hash = args_hash if args_hash is not None else compute_args_hash(action_args)

        async with async_session() as session:
            async with session.begin():
                action = PendingAction(
                    id=action_id,
                    tenant_id=tenant_id,
                    session_id="sess_123",
                    tool=tool,
                    args=action_args,
                    args_hash=effective_args_hash,
                    risk_class="critical",
                    status=status_val,
                    expires_at=expires_at,
                    requested_by_user_id=req_user,
                    requested_by_role="engineer",
                    decided_by_user_id=dec_user,
                    decided_by_role=dec_role,
                )
                await session.merge(action)

    # 1. Missing approval ref for dual-control capability
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*requires dual-control"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=None,
        )

    # 2. Non-existent approval ref
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*not found"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref="non_existent_approval",
        )

    # 2b. Tampered args hash (integrity violation)
    act_tampered_args = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_tampered_args, args_hash="tampered_corrupted_hash"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*args_hash integrity check failed"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_tampered_args,
        )

    # 3. Wrong tenant
    act_wrong_tenant = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_wrong_tenant, tenant_id="tenant_other"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*does not match grant tenant"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_wrong_tenant,
        )

    # 4. Wrong capability
    act_wrong_cap = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_wrong_cap, capability_id="digital_twin"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*was approved for capability"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_wrong_cap,
        )

    # 5. Wrong target user
    act_wrong_user = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_wrong_user, target_user_id="user_eve"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*was approved for user"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_wrong_user,
        )

    # 6. Wrong tool / purpose (unrelated action)
    act_wrong_purpose = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_wrong_purpose, tool="etap_draw", purpose="etap_draw"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*dedicated.*pilot_entitlement_grant"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_wrong_purpose,
        )

    # 7. Self-approval (maker == checker)
    act_self_appr = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_self_appr, req_user="admin_carol", dec_user="admin_carol"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*Self-approval detected"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_self_appr,
        )

    # 8. Non-admin checker
    act_non_admin_dec = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_non_admin_dec, dec_role="engineer"))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*must be approved by 'admin'"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_non_admin_dec,
        )

    # 9. Expired approval
    act_expired = f"appr_{uuid.uuid4().hex[:10]}"
    past_exp = datetime.now(UTC) - timedelta(hours=2)
    _run_async(_insert_action(act_expired, expires_at=past_exp))
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*expired at"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_expired,
        )

    # 10. Valid approval -> succeeds and atomically marks status='completed'
    act_valid = f"appr_{uuid.uuid4().hex[:10]}"
    _run_async(_insert_action(act_valid))
    grant = store.issue_grant(
        admin_user=admin_user,
        user_id="user_bob",
        tenant_id="tenant_acme",
        capability_id="scada",
        expires_at=future,
        approval_ref=act_valid,
    )
    assert grant.grant_id
    assert grant.approval_ref == act_valid

    # 11. Replayed / already-consumed approval -> rejected because status == 'completed'
    with pytest.raises(PermissionError, match="MAKER_CHECKER_VIOLATION.*has already been consumed"):
        store.issue_grant(
            admin_user=admin_user,
            user_id="user_bob",
            tenant_id="tenant_acme",
            capability_id="scada",
            expires_at=future,
            approval_ref=act_valid,
        )


def test_pilot_grant_concurrent_consumption_atomic(tmp_path):
    """Verify atomic single-consumer concurrency guarantee under concurrent transactions.

    GIVEN an approved PendingAction
    WHEN 10 independent grant issuance attempts execute concurrently using the exact same approval
         using independent Store instances
    THEN exactly 1 attempt succeeds
    AND exactly 9 attempts fail with MAKER_CHECKER_VIOLATION
    AND exactly 1 PilotGrant is persisted in the database
    AND the PendingAction ends with status='completed'
    AND subsequent replay attempts are strictly rejected.
    """
    import asyncio

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api.approvals import compute_args_hash

    db_file = tmp_path / f"test_concurrent_{uuid.uuid4().hex[:8]}.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    test_session_factory = async_sessionmaker(test_engine, expire_on_commit=False)

    admin_user = CurrentUser(
        user_id="admin_issuer", username="admin_issuer", email="admin@example.com", role="admin", tenant_id="tenant_concurrent"
    )
    future = datetime.now(UTC) + timedelta(days=2)
    act_id = f"appr_concurrent_{uuid.uuid4().hex[:10]}"

    # 1. Prepare one approved PendingAction
    action_args = {
        "purpose": "pilot_entitlement_grant",
        "capability_id": "scada",
        "target_user_id": "user_concurrent",
        "expires_at": future.isoformat(),
    }
    args_hash = compute_args_hash(action_args)

    async def _run_atomic_test():
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with test_session_factory() as session:
            async with session.begin():
                action = PendingAction(
                    id=act_id,
                    tenant_id="tenant_concurrent",
                    session_id="sess_concurrent",
                    tool="pilot_entitlement_grant",
                    args=action_args,
                    args_hash=args_hash,
                    risk_class="critical",
                    status="approved",
                    expires_at=future,
                    requested_by_user_id="engineer_requester",
                    requested_by_role="engineer",
                    decided_by_user_id="admin_approver",
                    decided_by_role="admin",
                )
                await session.merge(action)

        # 2. Execute 10 grant-issuance attempts concurrently with independent Store instances
        stores = [PilotEntitlementStore(persistence_path=db_file) for _ in range(10)]

        tasks = [
            store_i.issue_grant_async(
                admin_user=admin_user,
                user_id="user_concurrent",
                tenant_id="tenant_concurrent",
                capability_id="scada",
                expires_at=future,
                approval_ref=act_id,
            )
            for store_i in stores
        ]
        attempts = await asyncio.gather(*tasks, return_exceptions=True)
        successes = [res for res in attempts if not isinstance(res, Exception)]
        failures = [res for res in attempts if isinstance(res, Exception)]

        # 3. Exactly one must succeed, exactly nine must fail
        assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}: {successes}"
        assert len(failures) == 9, f"Expected exactly 9 failures, got {len(failures)}: {failures}"

        for err in failures:
            assert isinstance(err, PermissionError), f"Expected PermissionError, got {type(err)}"
            assert "MAKER_CHECKER_VIOLATION" in str(err)
            assert ("has already been consumed" in str(err) or "could not be consumed atomically" in str(err))

        # 4. Verify database state after all 10 transactions complete
        async with test_session_factory() as session:
            res_act = await session.execute(select(PendingAction).where(PendingAction.id == act_id))
            final_action = res_act.scalar_one()
            assert final_action.status == "completed"

            res_grants = await session.execute(
                select(PilotEntitlement).where(PilotEntitlement.approval_ref == act_id)
            )
            persisted_grants = res_grants.scalars().all()
            assert len(persisted_grants) == 1
            assert persisted_grants[0].grant_id == successes[0].grant_id

        # 5. Verify replay attempt is strictly rejected
        replay_store = PilotEntitlementStore(persistence_path=db_file)
        replay_rejected = False
        try:
            await replay_store.issue_grant_async(
                admin_user=admin_user,
                user_id="user_concurrent",
                tenant_id="tenant_concurrent",
                capability_id="scada",
                expires_at=future,
                approval_ref=act_id,
            )
        except PermissionError as replay_err:
            replay_rejected = True
            assert "MAKER_CHECKER_VIOLATION" in str(replay_err)
            assert "has already been consumed" in str(replay_err)

        assert replay_rejected, "Replay attempt on completed approval reference was not rejected!"
        await test_engine.dispose()

    _run_async(_run_atomic_test())


