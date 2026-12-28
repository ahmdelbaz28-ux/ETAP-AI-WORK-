"""API and lifecycle tests for CUA Kill-Switch directives (V-02, V-03, V-04)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from api.auth import User, _create_access_token
from api.database import Base, async_session_factory, engine


@pytest.fixture
def auth_enabled_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Enable strict auth and isolate kill-switch artifacts in tmp_path."""
    # Launch-audit R16: keep ALL canonical environment variables in lockstep.
    # The environment-conflict guard (api/environment.resolve_environment)
    # raises on a development+test mix across ENVIRONMENT/ENV/APP_ENV, and
    # ``is_strict_production_environment()`` translates that raise into a
    # fail-closed "strict production" verdict — which enables
    # HostValidationMiddleware with an empty allow-list and 400s every
    # TestClient request ("Invalid Host header"). Pinning all three variables
    # to development keeps the resolution unambiguous.
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-v02-cua-api-key")
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.2")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "0.2")

    import agents.life_safety as life_safety
    import api.dependencies as deps
    import api.routes as routes

    monkeypatch.setattr(deps, "API_KEY", "test-v02-cua-api-key")
    monkeypatch.setattr(routes, "_EXPECTED_API_KEY", "test-v02-cua-api-key")

    ks_file = tmp_path / "cua_kill_switch"
    monkeypatch.setattr(life_safety, "KILL_SWITCH_PATH", ks_file)
    return ks_file


def _post_headers(token: str) -> dict[str, str]:
    from api.csrf import generate_csrf_token

    return {
        "Authorization": f"Bearer {token}",
        "X-CSRF-Token": generate_csrf_token(),
    }


async def _create_user_and_token(role: str, tenant_id: str = "tenant-v02") -> tuple[User, str]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    uid = str(uuid.uuid4())
    uname = f"ks_{role}_{uid[:8]}"
    user = User(
        id=uid,
        tenant_id=None,
        username=uname,
        email=f"{uname}@example.com",
        password_hash="not-used-for-direct-jwt-test",
        role=role,
        is_active=True,
        account_status="active",
    )
    async with async_session_factory() as db:
        db.add(user)
        await db.commit()

    token = _create_access_token(user_id=uid, role=role, tenant_id=tenant_id)
    return user, token


class TestV02KillSwitchStatusRBAC:
    """V-02: Parallel JWT RBAC endpoint GET /api/v1/admin/cua/kill-switch/status."""

    async def test_admin_jwt_returns_200(self, auth_enabled_env: Path) -> None:
        from api.routes import app

        _, token = await _create_user_and_token("admin")
        client = TestClient(app)
        resp = client.get(
            "/api/v1/admin/cua/kill-switch/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["active"] is False
        assert body["auth_mode"] == "jwt"
        assert body["role"] == "admin"

    async def test_operator_jwt_returns_200(self, auth_enabled_env: Path) -> None:
        from api.routes import app

        _, token = await _create_user_and_token("operator")
        client = TestClient(app)
        resp = client.get(
            "/api/v1/admin/cua/kill-switch/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["active"] is False
        assert body["auth_mode"] == "jwt"
        assert body["role"] == "operator"

    async def test_viewer_jwt_rejected_403(self, auth_enabled_env: Path) -> None:
        from api.routes import app

        _, token = await _create_user_and_token("viewer")
        client = TestClient(app)
        resp = client.get(
            "/api/v1/admin/cua/kill-switch/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 403

    async def test_legacy_path_valid_and_invalid_api_key(self, auth_enabled_env: Path) -> None:
        from api.routes import app

        client = TestClient(app)
        ok_resp = client.get(
            "/admin/cua/kill-switch",
            headers={"X-API-Key": "test-v02-cua-api-key"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["active"] is False

        bad_resp = client.get(
            "/admin/cua/kill-switch",
            headers={"X-API-Key": "wrong-api-key"},
        )
        assert bad_resp.status_code in (401, 403)

        # Generic API key must NOT gain access to the JWT-only /status route
        api_key_on_jwt_route = client.get(
            "/api/v1/admin/cua/kill-switch/status",
            headers={"X-API-Key": "test-v02-cua-api-key"},
        )
        assert api_key_on_jwt_route.status_code in (401, 403)


class TestV03SessionScopedKillSwitch:
    """V-03: Session-scoped kill switch, ownership guard, global override, and deactivation."""

    @pytest.fixture(autouse=True)
    def _reset_ownership(self) -> None:
        from api.session_ownership import reset_session_ownership

        reset_session_ownership()

    async def test_session_kill_stops_only_target_session_and_deactivates_cleanly(
        self, auth_enabled_env: Path, tmp_path: Path
    ) -> None:
        from agents.cua_executor import CUAAction
        from agents.life_safety import LifeSafetyGuard
        from api.routes import app

        _, op_token = await _create_user_and_token("operator")
        _, admin_token = await _create_user_and_token("admin")
        client = TestClient(app)

        guard = LifeSafetyGuard(audit_dir=str(tmp_path / "audit_v03"))
        action = CUAAction(type="click", x=10, y=20, target="View Bus Status")

        # 1. Operator kills session-A
        resp = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(op_token),
            json={"scope": "session", "session_id": "session-A", "reason": "stop_A"},
        )
        assert resp.status_code == 200
        assert resp.json()["scope"] == "session"
        assert resp.json()["session_id"] == "session-A"

        # session-A blocked immediately; session-B remains unblocked (analyze mode needs no dual confirmation)
        res_a = guard.pre_action_check(
            action=action,
            screenshot_before=None,
            gemini_analysis={"source": "gemini"},
            vision_source="gemini",
            mode="analyze",
            session_id="session-A",
        )
        assert res_a.blocked is True
        assert "SESSION KILL SWITCH ACTIVE" in res_a.reason

        res_b = guard.pre_action_check(
            action=action,
            screenshot_before=None,
            gemini_analysis={"source": "gemini"},
            vision_source="gemini",
            mode="analyze",
            session_id="session-B",
        )
        assert res_b.blocked is False

        # JWT status reflects per-session state accurately
        st_a = client.get(
            "/api/v1/admin/cua/kill-switch/status?session_id=session-A",
            headers={"Authorization": f"Bearer {op_token}"},
        )
        assert st_a.status_code == 200
        assert st_a.json()["active"] is True
        assert st_a.json()["scope"] == "session"

        st_b = client.get(
            "/api/v1/admin/cua/kill-switch/status?session_id=session-B",
            headers={"Authorization": f"Bearer {op_token}"},
        )
        assert st_b.status_code == 200
        assert st_b.json()["active"] is False

        # 4. Deactivate session-A and confirm active:false
        deact = client.post(
            "/admin/cua/kill-switch/deactivate",
            headers=_post_headers(admin_token),
            json={"scope": "session", "session_id": "session-A"},
        )
        assert deact.status_code == 200
        assert deact.json()["was_active"] is True
        assert deact.json()["active"] is False

        st_after = client.get(
            "/api/v1/admin/cua/kill-switch/status?session_id=session-A",
            headers={"Authorization": f"Bearer {op_token}"},
        )
        assert st_after.status_code == 200
        assert st_after.json()["active"] is False

    async def test_non_owner_cannot_kill_or_deactivate_another_users_session(
        self, auth_enabled_env: Path
    ) -> None:
        from api.routes import app

        _, owner_token = await _create_user_and_token("operator")
        _, intruder_token = await _create_user_and_token("operator")
        _, viewer_token = await _create_user_and_token("viewer")
        client = TestClient(app)

        claim = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(owner_token),
            json={"scope": "session", "session_id": "session-owned", "reason": "owner_stop"},
        )
        assert claim.status_code == 200

        intruder_kill = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(intruder_token),
            json={"scope": "session", "session_id": "session-owned", "reason": "hijack"},
        )
        assert intruder_kill.status_code == 403

        intruder_deact = client.post(
            "/admin/cua/kill-switch/deactivate",
            headers=_post_headers(intruder_token),
            json={"scope": "session", "session_id": "session-owned"},
        )
        assert intruder_deact.status_code == 403

        viewer_kill = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(viewer_token),
            json={"scope": "session", "session_id": "session-new"},
        )
        assert viewer_kill.status_code == 403

        # Non-admin operator cannot invoke global kill-switch
        op_global = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(owner_token),
            json={"scope": "global", "reason": "unauthorized_global"},
        )
        assert op_global.status_code == 403

    async def test_global_kill_switch_stops_all_sessions(
        self, auth_enabled_env: Path, tmp_path: Path
    ) -> None:
        from agents.cua_executor import CUAAction
        from agents.life_safety import LifeSafetyGuard, deactivate_kill_switch
        from api.routes import app

        _, admin_token = await _create_user_and_token("admin")
        client = TestClient(app)
        guard = LifeSafetyGuard(audit_dir=str(tmp_path / "audit_global"))
        action = CUAAction(type="click", x=10, y=20, target="View Bus Status")

        resp = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(admin_token),
            json={"scope": "global", "reason": "site_wide_stop"},
        )
        assert resp.status_code == 200
        assert resp.json()["scope"] == "global"

        try:
            for sid in ("session-X", "session-Y"):
                chk = guard.pre_action_check(
                    action=action,
                    screenshot_before=None,
                    gemini_analysis={"source": "gemini"},
                    vision_source="gemini",
                    mode="analyze",
                    session_id=sid,
                )
                assert chk.blocked is True
                st = client.get(
                    f"/api/v1/admin/cua/kill-switch/status?session_id={sid}",
                    headers={"Authorization": f"Bearer {admin_token}"},
                )
                assert st.status_code == 200
                assert st.json()["active"] is True
                assert st.json()["scope"] == "global"
        finally:
            deactivate_kill_switch()


class TestV04DurableKillSwitchPersistence:
    """V-04: Restart-resilient durable kill-switch persistence & fail-closed boot."""

    async def test_rehydrates_active_kill_switch_after_ephemeral_wipe(
        self, auth_enabled_env: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from agents.life_safety import deactivate_kill_switch, is_kill_switch_active
        from api.kill_switch_store import rehydrate_kill_switches_from_durable_store
        from api.routes import app

        _, admin_token = await _create_user_and_token("admin")
        client = TestClient(app)

        try:
            act = client.post(
                "/admin/cua/kill-switch/activate",
                headers=_post_headers(admin_token),
                json={"scope": "global", "reason": "pre_restart_stop"},
            )
            assert act.status_code == 200
            assert auth_enabled_env.exists()

            # Simulate container restart losing ephemeral /tmp kill-switch file
            auth_enabled_env.unlink()
            assert not is_kill_switch_active()

            with caplog.at_level("CRITICAL", logger="api.kill_switch_store"):
                rehyd_result = await rehydrate_kill_switches_from_durable_store()

            assert rehyd_result["status"] == "ok"
            assert "global" in rehyd_result["rehydrated"]
            assert is_kill_switch_active() is True
            assert auth_enabled_env.exists()
            assert "REHYDRATED AFTER RESTART" in caplog.text

            # Also verified on FastAPI status endpoint
            status_resp = client.get(
                "/api/v1/admin/cua/kill-switch/status",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert status_resp.status_code == 200
            assert status_resp.json()["active"] is True
            assert status_resp.json()["reason"] == "pre_restart_stop"
        finally:
            deactivate_kill_switch()

    async def test_deactivate_persists_false_across_subsequent_restart(
        self, auth_enabled_env: Path
    ) -> None:
        from agents.life_safety import is_kill_switch_active
        from api.kill_switch_store import rehydrate_kill_switches_from_durable_store
        from api.routes import app

        _, admin_token = await _create_user_and_token("admin")
        client = TestClient(app)

        act = client.post(
            "/admin/cua/kill-switch/activate",
            headers=_post_headers(admin_token),
            json={"scope": "global", "reason": "temporary_stop"},
        )
        assert act.status_code == 200

        # Wipe & rehydrate (first restart -> remains active)
        auth_enabled_env.unlink()
        await rehydrate_kill_switches_from_durable_store()
        assert is_kill_switch_active() is True

        # Admin explicitly deactivates
        deact = client.post(
            "/admin/cua/kill-switch/deactivate",
            headers=_post_headers(admin_token),
            json={"scope": "global"},
        )
        assert deact.status_code == 200
        assert deact.json()["active"] is False

        # Second restart -> stays deactivated (active: False)
        rehyd2 = await rehydrate_kill_switches_from_durable_store()
        assert rehyd2["rehydrated"] == []
        assert is_kill_switch_active() is False

    async def test_rehydration_db_failure_fails_closed(
        self,
        auth_enabled_env: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        from agents.life_safety import deactivate_kill_switch, is_kill_switch_active
        from api import database
        from api.kill_switch_store import rehydrate_kill_switches_from_durable_store

        def _broken_session():
            raise RuntimeError("simulated DB outage at boot")

        monkeypatch.setattr(database, "async_session", _broken_session)

        try:
            assert not is_kill_switch_active()
            with caplog.at_level("CRITICAL", logger="api.kill_switch_store"):
                res = await rehydrate_kill_switches_from_durable_store(fail_closed_on_error=True)

            assert res["fail_closed"] is True
            assert res["status"] == "fail_closed"
            assert is_kill_switch_active() is True
            assert auth_enabled_env.exists()
            assert "Durable kill-switch rehydration failed" in caplog.text
        finally:
            deactivate_kill_switch()
