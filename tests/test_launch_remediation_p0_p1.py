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


def _set_env(monkeypatch: pytest.MonkeyPatch, env_name: str) -> None:
    """Set ENVIRONMENT, ENV, and APP_ENV consistently so ambient CI env vars never contradict."""
    monkeypatch.setenv("ENVIRONMENT", env_name)
    monkeypatch.setenv("ENV", env_name)
    monkeypatch.setenv("APP_ENV", env_name)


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
        _set_env(monkeypatch, "staging")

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
        _set_env(monkeypatch, "staging")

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
        _set_env(monkeypatch, "development")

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
        _set_env(monkeypatch, "staging")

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
        _set_env(monkeypatch, "staging")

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

        # Returns 1 if STAGING_HF_TOKEN and HF_TOKEN are not in environment (never push live in unit tests)
        monkeypatch.delenv("STAGING_HF_TOKEN", raising=False)
        monkeypatch.delenv("HF_TOKEN", raising=False)
        monkeypatch.setattr(
            deploy_script,
            "push_to_staging_space",
            MagicMock(side_effect=AssertionError("push_to_staging_space must not run without tokens")),
        )
        rc = deploy_script.main(["--sha", "1234567890abcdef1234567890abcdef12345678"])
        assert rc == 1

        # Generates clean GIT_ASKPASS environment without token in CLI or remote URL
        monkeypatch.setenv("STAGING_HF_TOKEN", "dummy-hf-token-secret")
        askpass_dir, env = deploy_script._create_askpass_environment("dummy-hf-token-secret")
        try:
            assert "GIT_ASKPASS" in env
            assert env["GIT_ASKPASS"] is not None
            assert deploy_script.TARGET_SPACE == "bazahmedux/AHMEDETAP"
            assert deploy_script.TARGET_SPACE != "ahmdelbaz28/AhmedETAP-Platform"
        finally:
            if askpass_dir.exists():
                shutil.rmtree(askpass_dir, ignore_errors=True)


class TestP0P1FailClosedFeatureFlags:
    """P0/P1: Tests proving fail-closed feature flag semantics."""

    def test_staging_uninitialized_db_fails_closed_even_with_default_true(self, monkeypatch):
        import api.feature_flags as ff

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
        monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})

        # Even if default=True is passed, in staging it must return False when uninitialized
        assert ff.is_feature_enabled("harmonic_analysis", default=True) is False
        assert ff.is_feature_enabled("motor_starting", default=True) is False
        assert ff.is_strict_feature_enabled("harmonic_analysis", default=True) is False

    def test_staging_missing_key_in_initialized_snapshot_fails_closed(self, monkeypatch):
        import api.feature_flags as ff

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", True)
        monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {"load_flow": {"enabled": True}})

        # A key missing from the authoritative snapshot must fail closed (False), ignoring default=True
        assert ff.is_feature_enabled("non_existent_capability", default=True) is False
        assert ff.is_strict_feature_enabled("non_existent_capability", default=True) is False

    def test_staging_uninitialized_db_disabled_studies_includes_all_flags(self, monkeypatch):
        import api.feature_flags as ff

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)

        disabled = ff.get_disabled_studies()
        assert len(disabled) > 0
        for gated in ff.GATED_CAPABILITY_KEYS:
            assert gated in disabled
        for default_key in ff.DEFAULT_FEATURE_FLAGS:
            assert default_key in disabled

    def test_gated_capabilities_env_override_rejected(self, monkeypatch):
        import api.feature_flags as ff

        for gated in ["scada", "digital_twin", "etap_gui", "ahmed_etap_orchestration", "ahmed_etap"]:
            monkeypatch.setenv(f"FEATURE_FLAG_{gated.upper()}", "true")
            assert ff.is_feature_enabled(gated) is False
            assert ff.is_strict_feature_enabled(gated) is False

    @pytest.mark.asyncio
    async def test_canonical_orchestrator_rejects_gated_capabilities_with_policy_denied(self):
        from services.execution_orchestrator import get_execution_orchestrator
        from services.execution_request import ExecutionRequest

        orchestrator = get_execution_orchestrator()

        for gated_id in ["scada", "digital_twin", "etap_gui", "ahmed_etap_orchestration"]:
            req = ExecutionRequest(
                capability_id=gated_id,
                tenant_id="test_tenant",
                user_id="lead_eng_1",
                user_role="lead_engineer",
                input={},
            )
            res = await orchestrator.execute(req)
            assert res.status in ("failed", "rejected")
            assert res.success is False
            assert "POLICY_DENIED" in (res.errors[0] if res.errors else "")


class TestP1DatabaseMigrationReadiness:
    """P1: Tests proving database migration readiness behavior."""

    @pytest.mark.asyncio
    async def test_readyz_fails_when_current_rev_is_none(self, monkeypatch):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        import api.health as health_mod

        app = FastAPI()
        app.include_router(health_mod.router)

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr("api.database.get_raw_canonical_database_url", lambda validate_staging=False: "postgresql://postgres:secret@db.guunodspzhcxpmdwwyjv.supabase.co:5432/postgres")
        monkeypatch.setattr("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"}))
        monkeypatch.setattr("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value=None))
        monkeypatch.setattr("api.database_migrations.get_head_revision", lambda: "017_feature_flags")
        monkeypatch.setattr("api.feature_flags.is_flags_initialized_from_db", lambda: True)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/readyz")
            assert resp.status_code == 503
            data = resp.json()
            assert data["ready"] is False
            assert data["checks"]["schema_version"] == "missing"

    @pytest.mark.asyncio
    async def test_readyz_fails_when_revision_mismatch(self, monkeypatch):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        import api.health as health_mod

        app = FastAPI()
        app.include_router(health_mod.router)

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr("api.database.get_raw_canonical_database_url", lambda validate_staging=False: "postgresql://postgres:secret@db.guunodspzhcxpmdwwyjv.supabase.co:5432/postgres")
        monkeypatch.setattr("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"}))
        monkeypatch.setattr("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value="016_snapshot_components"))
        monkeypatch.setattr("api.database_migrations.get_head_revision", lambda: "017_feature_flags")
        monkeypatch.setattr("api.feature_flags.is_flags_initialized_from_db", lambda: True)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/readyz")
            assert resp.status_code == 503
            data = resp.json()
            assert data["ready"] is False
            assert data["checks"]["schema_version"] == "016_snapshot_components"

    @pytest.mark.asyncio
    async def test_readyz_fails_when_feature_flags_uninitialized_in_staging(self, monkeypatch):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        import api.health as health_mod

        app = FastAPI()
        app.include_router(health_mod.router)

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr("api.database.get_raw_canonical_database_url", lambda validate_staging=False: "postgresql://postgres:secret@db.guunodspzhcxpmdwwyjv.supabase.co:5432/postgres")
        monkeypatch.setattr("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"}))
        monkeypatch.setattr("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value="017_feature_flags"))
        monkeypatch.setattr("api.database_migrations.get_head_revision", lambda: "017_feature_flags")
        monkeypatch.setattr("api.feature_flags.is_flags_initialized_from_db", lambda: False)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/readyz")
            assert resp.status_code == 503
            data = resp.json()
            assert data["ready"] is False
            assert data["checks"]["feature_flags"] == "uninitialized"

    @pytest.mark.asyncio
    async def test_readyz_passes_when_revision_matches_head_and_flags_initialized(self, monkeypatch):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        import api.health as health_mod

        app = FastAPI()
        app.include_router(health_mod.router)

        _set_env(monkeypatch, "staging")
        monkeypatch.setattr("api.database.get_raw_canonical_database_url", lambda validate_staging=False: "postgresql://postgres:secret@db.guunodspzhcxpmdwwyjv.supabase.co:5432/postgres")
        monkeypatch.setattr("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"}))
        monkeypatch.setattr("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value="017_feature_flags"))
        monkeypatch.setattr("api.database_migrations.get_head_revision", lambda: "017_feature_flags")
        monkeypatch.setattr("api.feature_flags.is_flags_initialized_from_db", lambda: True)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/readyz")
            assert resp.status_code == 200
            data = resp.json()
            assert data["ready"] is True
            assert data["checks"]["schema_version"] == "017_feature_flags"
            assert data["checks"]["feature_flags"] == "initialized"

    def test_migration_017_raises_on_populated_table_missing_key_or_pk(self, monkeypatch):
        import importlib
        mig017 = importlib.import_module("migrations.versions.017_add_feature_flags_table")
        from unittest.mock import MagicMock

        import sqlalchemy as sa

        conn_mock = MagicMock()
        inspector_mock = MagicMock()
        inspector_mock.get_table_names.return_value = ["feature_flags"]
        # Corrupt table: lacks 'key' column
        inspector_mock.get_columns.return_value = [{"name": "enabled"}, {"name": "status"}]
        inspector_mock.get_pk_constraint.return_value = {"constrained_columns": []}

        # Table has 5 rows
        conn_mock.execute.return_value.scalar.return_value = 5

        monkeypatch.setattr(mig017.op, "get_bind", lambda: conn_mock)
        monkeypatch.setattr(sa, "inspect", lambda conn: inspector_mock)

        with pytest.raises(RuntimeError) as exc_info:
            mig017.upgrade()
        assert "Migration 017 failed" in str(exc_info.value)
        assert "Refusing destructive drop/recreate to prevent data loss" in str(exc_info.value)


class TestP1SanitizationOfErrorsAndWarnings:
    """P1: Tests ensuring all warnings and errors are strictly sanitized."""

    def test_warnings_sanitized_in_completed_response(self):
        canonical_res = MagicMock()
        canonical_res.success = True
        canonical_res.data = {"bus_voltages": {"Bus1": 1.0}}
        canonical_res.warnings = [
            "Normal engineering warning: high impedance line",
            "Sensitive warning: connection to postgresql://admin:SuperSecret99@db.internal:5432/etap",
            "Path warning in C:\\Users\\EWS-01\\Desktop\\etap\\config.yaml",
            "Token warning with Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.dummy.sig",
        ]

        resp = _format_canonical_study_response("load_flow", canonical_res)
        assert resp["status"] == "completed"
        for w in resp["warnings"]:
            assert "SuperSecret99" not in w
            assert "postgresql://" not in w
            assert "C:\\Users" not in w
            assert "eyJhbGci" not in w

    def test_warnings_sanitized_in_non_convergence_response(self):
        canonical_res = MagicMock()
        canonical_res.success = False
        canonical_res.data = {"converged": False, "iterations": 100}
        canonical_res.status = "failed"
        canonical_res.warnings = [
            "Warning: failed at /var/secrets/keys/etap_engine.py:42 with password=DbSecret123",
        ]
        canonical_res.errors = ["Solver non-convergence"]

        resp = _format_canonical_study_response("load_flow", canonical_res)
        assert resp["converged"] is False
        for w in resp["warnings"]:
            assert "DbSecret123" not in w
            assert "/var/secrets" not in w


class TestP1RealThreadedBoundedExecution:
    """P1: Real threaded bounded execution tests proving slot retention and concurrency bounds."""

    @pytest.mark.asyncio
    async def test_real_blocking_worker_holds_slot_until_thread_completes(self, monkeypatch):
        import threading

        import api.shared_handlers as sh
        from services.execution_request import CanonicalExecutionResult

        worker_started = threading.Event()
        worker_can_finish = threading.Event()
        thread_finished = threading.Event()

        def blocking_worker():
            worker_started.set()
            worker_can_finish.wait(timeout=5.0)
            thread_finished.set()
            return CanonicalExecutionResult(
                execution_id="test_exec",
                request_id="test_req",
                capability_id="load_flow",
                tenant_id="tenant_1",
                user_id="user_1",
                status="completed",
                success=True,
                data={"result": "ok"},
            )

        # Mock orchestrator.execute to run blocking_worker in thread pool
        async def mock_orchestrator_execute(req):
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, blocking_worker)

        mock_orch = MagicMock()
        mock_orch.execute = mock_orchestrator_execute
        monkeypatch.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: mock_orch)

        # Use small semaphore of 1 to prove bounded capacity
        test_semaphore = asyncio.Semaphore(1)
        monkeypatch.setattr(sh, "_STUDY_SEMAPHORE", test_semaphore)
        monkeypatch.setattr(sh, "STUDY_QUEUE_TIMEOUT", 0.2)
        monkeypatch.setattr(sh, "CAPABILITY_TIMEOUTS", {"load_flow": 0.3})

        # Start first task: it will acquire slot and time out in API layer while worker thread continues
        task1 = asyncio.create_task(
            sh.run_study_lightweight_async("load_flow", {}, {}, api_key="dev-key")
        )

        # Wait until blocking worker thread has actually started
        await asyncio.to_thread(worker_started.wait, 2.0)
        assert worker_started.is_set()

        # Slot is now held by task1's worker!
        assert test_semaphore._value == 0

        # Attempt second task: since capacity=1 and slot is held, queue acquisition times out (503)
        res2 = await sh.run_study_lightweight_async("load_flow", {}, {}, api_key="dev-key")
        assert res2["_status"] == 503
        assert "queue wait timed out" in res2["error"]

        # task1 will complete with timeout (504)
        res1 = await task1
        assert res1["_status"] == 504

        # Even though task1 timed out at API layer, worker thread is STILL running and slot is STILL held!
        assert test_semaphore._value == 0
        assert not thread_finished.is_set()

        # Now allow the worker thread to finish
        worker_can_finish.set()
        await asyncio.to_thread(thread_finished.wait, 2.0)
        assert thread_finished.is_set()

        # Yield to event loop to let task done callback fire and release the slot
        await asyncio.sleep(0.05)
        assert test_semaphore._value == 1

    @pytest.mark.asyncio
    async def test_client_cancellation_during_queue_wait_propagates(self, monkeypatch):
        import api.shared_handlers as sh

        test_semaphore = asyncio.Semaphore(0)  # Locked
        monkeypatch.setattr(sh, "_STUDY_SEMAPHORE", test_semaphore)
        monkeypatch.setattr(sh, "STUDY_QUEUE_TIMEOUT", 5.0)

        task = asyncio.create_task(
            sh.run_study_lightweight_async("load_flow", {}, {}, api_key="dev-key")
        )

        await asyncio.sleep(0.05)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task


