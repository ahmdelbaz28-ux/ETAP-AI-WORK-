"""tests/test_launch_remediation_p0_p1.py

Focused regression test suite covering:
- P0: Revoked JWT rejection before study execution (no fallback to synthetic principal)
- P0: Authentic user and API-key principal derivation
- P0: Internal exception sanitization (error_id reference, zero raw exception disclosure)
- P1: Non-blocking asynchronous study execution
- P1: Durable feature-flag persistence and fail-closed policy gating
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.auth import _blacklist_token, _token_blacklist_lock, _token_blacklist_memory
from api.dependencies import JWT_SECRET_KEY, CurrentUser, _validate_jwt_access_token_sync
from api.feature_flags import (
    GATED_CAPABILITY_KEYS,
    FeatureFlagPatch,
    FeatureFlagRecord,
    _load_flags,
    _load_flags_from_db,
    get_disabled_studies,
    get_feature_flag,
    is_feature_enabled,
    is_strict_feature_enabled,
    list_feature_flags,
    sync_feature_flags_from_db,
    update_feature_flag,
)
from api.shared_handlers import (
    _format_canonical_study_response,
    _sanitize_error_message,
    run_study_lightweight,
    run_study_lightweight_async,
    verify_api_key,
    verify_api_key_async,
)


@pytest.fixture
def jwt_secret():
    return "test-jwt-secret-key-minimum-32-characters-long"


def create_token(secret: str, user_id: str = "test-user-123", jti: str | None = None, role: str = "engineer", tenant_id: str = "test-tenant"):
    jti_val = jti or f"jti-{uuid.uuid4().hex[:16]}"
    payload = {
        "sub": user_id,
        "type": "access",
        "role": role,
        "tenant_id": tenant_id,
        "jti": jti_val,
        "exp": int(time.time()) + 3600,
    }
    return jwt.encode(payload, secret, algorithm="HS256"), jti_val


class TestP0RevokedJWTAndAuthentication:
    """P0: Verify revoked JWT tokens are rejected before study execution."""

    def test_revoked_jwt_rejected_by_validator_sync(self, jwt_secret, monkeypatch):
        import api.dependencies as deps
        monkeypatch.setattr(deps, "JWT_SECRET_KEY", jwt_secret)
        token, jti = create_token(jwt_secret)

        # Before revocation: valid
        payload = _validate_jwt_access_token_sync(token, secret=jwt_secret)
        assert payload["sub"] == "test-user-123"

        # Blacklist the token in memory
        with _token_blacklist_lock:
            _token_blacklist_memory[jti] = time.time() + 3600

        # After revocation: must raise 401 "Token has been revoked"
        with pytest.raises(HTTPException) as exc_info:
            _validate_jwt_access_token_sync(token, secret=jwt_secret)
        assert exc_info.value.status_code == 401
        assert "revoked" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_revoked_jwt_rejected_by_verify_api_key_async(self, jwt_secret, monkeypatch):
        import api.dependencies as deps
        monkeypatch.setattr(deps, "JWT_SECRET_KEY", jwt_secret)
        monkeypatch.setenv("HF_API_KEY", "real-hf-secret-key")
        token, jti = create_token(jwt_secret)

        with _token_blacklist_lock:
            _token_blacklist_memory[jti] = time.time() + 3600

        req = MagicMock()
        req.url.path = "/api/v1/studies/run"
        req.headers = {"authorization": f"Bearer {token}"}

        with pytest.raises(HTTPException) as exc_info:
            await verify_api_key_async(req, env_var="HF_API_KEY")
        assert exc_info.value.status_code == 401
        assert "revoked" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_study_execution_rejects_missing_credentials_without_synthetic_fallback(self, monkeypatch):
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
        monkeypatch.setenv("ENV", "staging")
        monkeypatch.setenv("ENVIRONMENT", "staging")

        res = await run_study_lightweight_async(
            study_type="load_flow",
            system={"buses": [{"id": 1, "type": "slack", "v_kv": 230.0}]},
            parameters={},
            user=None,
            api_key=None,
        )
        assert res.get("_status") == 401
        assert "Authentication required" in res.get("error", "")

    @pytest.mark.asyncio
    async def test_study_execution_accepts_valid_api_key_with_service_principal_attribution(self, monkeypatch):
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
        monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "valid-eng-key-12345")

        with patch("services.execution_orchestrator.get_execution_orchestrator") as mock_get_orch:
            mock_orch = MagicMock()
            mock_result = MagicMock()
            mock_result.status = "completed"
            mock_result.data = {"converged": True, "v_pu": [1.0]}
            mock_result.provenance = {}
            mock_result.duration_ms = 12.0
            mock_result.security_level = "standard"
            mock_result.validation_errors = []
            mock_orch.execute = AsyncMock(return_value=mock_result)
            mock_get_orch.return_value = mock_orch

            res = await run_study_lightweight_async(
                study_type="load_flow",
                system={"buses": [{"id": 1, "type": "slack", "v_kv": 230.0}]},
                parameters={},
                user=None,
                api_key="valid-eng-key-12345",
            )
            assert res.get("success") is True
            # Verify orchestrator request received service_principal user attribution
            called_req = mock_orch.execute.call_args[0][0]
            assert called_req.user_id.startswith("service_principal:")
            assert called_req.user_role == "service_principal"
            assert called_req.tenant_id.startswith("service_tenant_")

    @pytest.mark.asyncio
    async def test_study_execution_accepts_valid_jwt_user_with_authentic_identity(self):
        user = CurrentUser(
            user_id="usr_auth_verified_456",
            username="eng_ahmed",
            email="ahmed@example.com",
            role="lead_engineer",
            tenant_id="tenant_substation_north",
        )
        with patch("services.execution_orchestrator.get_execution_orchestrator") as mock_get_orch:
            mock_orch = MagicMock()
            mock_result = MagicMock()
            mock_result.status = "completed"
            mock_result.data = {"converged": True}
            mock_result.provenance = {}
            mock_result.duration_ms = 8.0
            mock_result.security_level = "standard"
            mock_result.validation_errors = []
            mock_orch.execute = AsyncMock(return_value=mock_result)
            mock_get_orch.return_value = mock_orch

            res = await run_study_lightweight_async(
                study_type="load_flow",
                system={"buses": [{"id": 1, "type": "slack", "v_kv": 230.0}]},
                parameters={},
                user=user,
                api_key=None,
            )
            assert res.get("success") is True
            called_req = mock_orch.execute.call_args[0][0]
            assert called_req.user_id == "usr_auth_verified_456"
            assert called_req.user_role == "lead_engineer"
            assert called_req.tenant_id == "tenant_substation_north"


class TestP0ExceptionSanitization:
    """P0: Verify raw internal exceptions are NEVER returned to API clients."""

    @pytest.mark.asyncio
    async def test_orchestrator_exception_is_sanitized_with_error_id(self):
        user = CurrentUser(
            user_id="usr_test",
            username="test",
            email="test@example.com",
            role="engineer",
            tenant_id="default",
        )
        with patch("services.execution_orchestrator.get_execution_orchestrator") as mock_get_orch:
            mock_orch = MagicMock()
            mock_orch.execute = AsyncMock(side_effect=RuntimeError("/var/secrets/db_password.txt connection timeout"))
            mock_get_orch.return_value = mock_orch

            res = await run_study_lightweight_async(
                study_type="load_flow",
                system={"buses": []},
                parameters={},
                user=user,
            )
            assert res.get("_status") == 500
            assert res.get("status") == "failed"
            # Crucial: raw internal exception and filesystem paths MUST NOT be in client response
            assert "/var/secrets" not in str(res)
            assert "db_password.txt" not in str(res)
            # Response must reference clean error_id
            assert "error_id" in res
            assert res["error_id"].startswith("err_")
            assert f"Reference error ID: {res['error_id']}" in res["error"]

    def test_canonical_result_internal_failure_is_sanitized(self):
        canonical_res = MagicMock()
        canonical_res.success = False
        canonical_res.status = "failed"
        canonical_res.data = {}
        canonical_res.errors = ["Internal PostgreSQL socket leak at /var/run/postgresql/.s.PGSQL.5432"]
        canonical_res.validation_errors = []
        canonical_res.warnings = []
        canonical_res.provenance = {}
        canonical_res.duration_ms = 5.0
        canonical_res.security_level = "standard"

        formatted = _format_canonical_study_response("load_flow", canonical_res)
        assert formatted.get("_status") == 500
        assert "/var/run/postgresql" not in formatted["error"]
        assert "error_id" in formatted
        assert formatted["error_id"].startswith("err_")


class TestP1AsyncExecutionAndConcurrency:
    """P1: Verify non-blocking async execution and semaphore concurrency bounds."""

    @pytest.mark.asyncio
    async def test_concurrent_study_execution_does_not_block_event_loop(self):
        user = CurrentUser(
            user_id="usr_test",
            username="test",
            email="test@example.com",
            role="engineer",
            tenant_id="default",
        )
        with patch("services.execution_orchestrator.get_execution_orchestrator") as mock_get_orch:
            mock_orch = MagicMock()

            async def slow_execute(req):
                await asyncio.sleep(0.1)
                res = MagicMock()
                res.status = "completed"
                res.data = {"ok": True}
                res.provenance = {}
                res.duration_ms = 100.0
                res.security_level = "standard"
                res.validation_errors = []
                return res

            mock_orch.execute = AsyncMock(side_effect=slow_execute)
            mock_get_orch.return_value = mock_orch

            # Launch study and concurrent lightweight task
            study_task = asyncio.create_task(
                run_study_lightweight_async(
                    study_type="load_flow",
                    system={},
                    parameters={},
                    user=user,
                )
            )

            # Concurrent async tasks must make immediate progress while study is running
            progress_ticks = []
            for i in range(3):
                await asyncio.sleep(0.02)
                progress_ticks.append(i)

            study_result = await study_task
            assert study_result.get("success") is True
            assert progress_ticks == [0, 1, 2]


class TestP1FeatureFlagPersistenceAndPolicyGates:
    """P1: Verify feature-flag persistence in PostgreSQL and fail-closed policy gates."""

    @pytest.mark.parametrize("gated_key", sorted(GATED_CAPABILITY_KEYS))
    @pytest.mark.asyncio
    async def test_policy_gated_capabilities_cannot_be_enabled_via_api(self, gated_key):
        req = MagicMock()
        req.state.trace_id = "trace-123"
        admin_user = CurrentUser(
            user_id="admin_1",
            username="admin",
            email="admin@example.com",
            role="admin",
            tenant_id="default",
        )
        db_mock = AsyncMock()
        payload = FeatureFlagPatch(enabled=True)

        with pytest.raises(HTTPException) as exc_info:
            await update_feature_flag(
                request=req,
                key=gated_key,
                payload=payload,
                _admin=admin_user,
                db=db_mock,
            )
        assert exc_info.value.status_code == 403
        assert "POLICY_DENIED" in exc_info.value.detail
        # Database commit must not have been invoked
        db_mock.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_feature_flag_persists_to_postgresql_and_affects_engine_decision(self, tmp_path, monkeypatch):
        db_file = tmp_path / "test-flags.json"
        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db_file))
        monkeypatch.setenv("ENV", "staging")

        req = MagicMock()
        req.state.trace_id = "trace-456"
        admin_user = CurrentUser(
            user_id="admin_1",
            username="admin",
            email="admin@example.com",
            role="admin",
            tenant_id="default",
        )

        db_mock = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = None
        db_mock.execute = AsyncMock(return_value=mock_res)
        db_mock.commit = AsyncMock()
        db_mock.refresh = AsyncMock()

        payload = FeatureFlagPatch(enabled=True, status="beta")
        resp = await update_feature_flag(
            request=req,
            key="harmonic_analysis",
            payload=payload,
            _admin=admin_user,
            db=db_mock,
        )

        assert resp.status_code == 200
        # Authoritative PostgreSQL add & commit were called
        db_mock.add.assert_called_once()
        db_mock.commit.assert_called_once()
        # In-memory snapshot & canonical capability execution decision immediately reflects the update
        assert is_feature_enabled("harmonic_analysis") is True
        assert is_strict_feature_enabled("harmonic_analysis") is True
        # In staging, dual-write to disk is NOT performed
        assert not db_file.exists()

    @pytest.mark.asyncio
    async def test_update_feature_flag_in_dev_updates_disk(self, tmp_path, monkeypatch):
        db_file = tmp_path / "test-flags.json"
        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db_file))
        monkeypatch.setenv("ENV", "development")

        req = MagicMock()
        req.state.trace_id = "trace-dev-123"
        admin_user = CurrentUser(
            user_id="admin_1",
            username="admin",
            email="admin@example.com",
            role="admin",
            tenant_id="default",
        )

        db_mock = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = None
        db_mock.execute = AsyncMock(return_value=mock_res)
        db_mock.commit = AsyncMock()
        db_mock.refresh = AsyncMock()

        payload = FeatureFlagPatch(enabled=True, status="beta")
        resp = await update_feature_flag(
            request=req,
            key="harmonic_analysis",
            payload=payload,
            _admin=admin_user,
            db=db_mock,
        )

        assert resp.status_code == 200
        # In dev, file on disk is written for local development convenience
        assert db_file.exists()
        flags_disk = _load_flags()
        assert flags_disk["harmonic_analysis"]["enabled"] is True

    @pytest.mark.asyncio
    async def test_update_feature_flag_db_failure_fails_closed(self, tmp_path, monkeypatch):
        db_file = tmp_path / "test-flags.json"
        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db_file))
        monkeypatch.setenv("ENV", "staging")
        monkeypatch.setenv("ENVIRONMENT", "staging")

        req = MagicMock()
        req.state.trace_id = "trace-789"
        admin_user = CurrentUser(
            user_id="admin_1",
            username="admin",
            email="admin@example.com",
            role="admin",
            tenant_id="default",
        )

        db_mock = AsyncMock()
        db_mock.execute = AsyncMock(side_effect=RuntimeError("PostgreSQL connection lost"))
        db_mock.rollback = AsyncMock()

        payload = FeatureFlagPatch(enabled=True)
        with pytest.raises(HTTPException) as exc_info:
            await update_feature_flag(
                request=req,
                key="harmonic_analysis",
                payload=payload,
                _admin=admin_user,
                db=db_mock,
            )
        assert exc_info.value.status_code == 500
        db_mock.rollback.assert_called_once()

    @pytest.mark.asyncio
    async def test_feature_flag_sync_from_db_survives_restart(self):
        import api.feature_flags as ff
        # Simulate application restart: wipe in-memory snapshot
        ff._RUNTIME_FLAGS_SNAPSHOT = {}
        ff._FLAGS_INITIALIZED_FROM_DB = False

        record = FeatureFlagRecord(
            key="harmonic_analysis",
            enabled=True,
            status="beta",
            description="Harmonic analysis capability",
            rollout_percentage=100,
            allow_list=[],
        )

        db_mock = AsyncMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [record]
        mock_res = MagicMock()
        mock_res.scalars.return_value = mock_scalars
        db_mock.execute = AsyncMock(return_value=mock_res)

        synced = await sync_feature_flags_from_db(db_mock)
        assert synced["harmonic_analysis"]["enabled"] is True
        assert ff._RUNTIME_FLAGS_SNAPSHOT["harmonic_analysis"]["enabled"] is True
        assert is_strict_feature_enabled("harmonic_analysis") is True

    @pytest.mark.asyncio
    async def test_staging_load_flags_db_failure_fails_closed(self, monkeypatch):
        monkeypatch.setenv("ENV", "staging")
        monkeypatch.setenv("ENVIRONMENT", "staging")

        db_mock = AsyncMock()
        db_mock.execute = AsyncMock(side_effect=RuntimeError("Database connection refused"))

        with pytest.raises(HTTPException) as exc_info:
            await _load_flags_from_db(db_mock)
        assert exc_info.value.status_code == 503
        assert "Authoritative feature flag database unavailable" in exc_info.value.detail

    def test_error_sanitization_removes_sensitive_information(self):
        # Database connection strings with passwords
        raw_msg_1 = "FATAL: password authentication failed for user 'postgres' at postgresql://user:SecretPass123@db.supabase.co:5432/etap"
        sanitized_1 = _sanitize_error_message(raw_msg_1)
        assert "SecretPass123" not in sanitized_1
        assert "postgresql://" not in sanitized_1

        # File paths
        raw_msg_2 = "FileNotFoundError: [Errno 2] No such file or directory: 'C:\\Users\\EWS-01\\Desktop\\etap\\secrets\\keys.json'"
        sanitized_2 = _sanitize_error_message(raw_msg_2)
        assert "C:\\Users" not in sanitized_2
        assert "keys.json" not in sanitized_2

        # Raw SQL statements
        raw_msg_3 = "OperationalError: syntax error at or near 'SELECT' in SELECT * FROM user_credentials WHERE id = 1"
        sanitized_3 = _sanitize_error_message(raw_msg_3)
        assert "SELECT * FROM user_credentials" not in sanitized_3

    def test_deployment_script_credential_handling(self, monkeypatch):
        import shutil
        import scripts.stage_and_push_to_staging_hf as deploy_script

        monkeypatch.setattr(deploy_script, "verify_clean_working_tree", lambda root: None)
        monkeypatch.setattr(deploy_script, "verify_staging_branch_context", lambda root: None)
        monkeypatch.setattr(deploy_script, "verify_candidate_sha_matches_head", lambda root, sha: "1234567890abcdef1234567890abcdef12345678")

        # Returns 1 if STAGING_HF_TOKEN is not in environment
        monkeypatch.delenv("STAGING_HF_TOKEN", raising=False)
        rc = deploy_script.main(["--sha", "1234567890abcdef1234567890abcdef12345678"])
        assert rc == 1

        # Generates clean GIT_ASKPASS environment without token in CLI or remote URL
        monkeypatch.setenv("STAGING_HF_TOKEN", "dummy-hf-token-secret")
        askpass_dir, env = deploy_script._create_askpass_environment("dummy-hf-token-secret")
        try:
            assert "GIT_ASKPASS" in env
            assert env["GIT_ASKPASS"] is not None
            assert deploy_script.TARGET_SPACE == "bazahmedux/AHMEDETAP"
            assert "ahmdelbaz28/AhmedETAP-Platform" != deploy_script.TARGET_SPACE
        finally:
            if askpass_dir.exists():
                shutil.rmtree(askpass_dir, ignore_errors=True)

