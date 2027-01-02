"""tests/test_platform_role_lifecycle.py — owner round 2027-01-01, item 1.

Evidence on main before the fix: a fresh public signup is a ``viewer`` and gets a bare
403 on chat/stream, projects and studies/run; ``POST /api/v1/auth/users/{id}/roles``
wrote ``user_roles`` only while the ABAC middleware evaluates the role claim of the
access token (copied from ``users.role`` at sign-in), so a user "upgraded" through the
RBAC screen stayed locked out; no admin endpoint upgraded an ACTIVE user; a token kept
its role until it expired; the default roles were created lazily at registration, never
by a migration (an empty SQLite test database listed no roles).

Lifecycle proven here end to end: register → admin upgrade → chat, project, study.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import api.database as db_mod
from api.platform_roles import PLATFORM_ROLES, normalise_platform_role, token_precedes_revocation

REGISTRATION_MODE_PUBLIC = "PUBLIC"
PASSWORD = "Str0ngP@ss! lifecycle"  # NOSONAR test credential constant, not a real secret
ROLE_ENDPOINT = "/api/v1/auth/admin/users/{user_id}/role"

SYSTEM = {
    "base_mva": 100.0,
    "buses": [
        {"bus_id": 1, "name": "Bus-1", "base_kv": 115.0, "bus_type": "slack"},
        {"bus_id": 2, "name": "Bus-2", "base_kv": 115.0, "bus_type": "pq", "load_power_real": 0.1},
    ],
    "lines": [
        {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.01, "x1": 0.05, "bshunt1": 0.0}
    ],
}


def _register(api) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:8]
    body = {"username": f"lc_{suffix}", "email": f"lc_{suffix}@example.com", "password": PASSWORD}
    resp = api.post("/api/v1/auth/register", json=body)
    assert resp.status_code == 201, resp.text
    return {"user_id": resp.json()["id"], **body}


def _login(api, username: str) -> str:
    resp = api.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _db_user(user_id: str):
    from sqlalchemy import select

    from api.auth import User

    async with db_mod.async_session() as session:
        return (await session.execute(select(User).where(User.id == user_id))).scalar_one()


async def _bound_role_names(user_id: str) -> set[str]:
    from sqlalchemy import select

    from api.rbac import Role, UserRole

    async with db_mod.async_session() as session:
        rows = await session.execute(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
        )
        return {name for (name,) in rows.all()}


@pytest.fixture
def user_client(app):
    """A plain browser-like client: no engineering API key (machine traffic is classified separately)."""
    from starlette.testclient import TestClient

    from api.csrf import generate_csrf_token

    return TestClient(app, headers={"x-csrf-token": generate_csrf_token()})


@pytest.fixture(autouse=True)
def _public_registration(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REGISTRATION_MODE", REGISTRATION_MODE_PUBLIC)
    monkeypatch.setenv("ETAP_PUBLIC_SIGNUP_ROLE", "viewer")
    monkeypatch.setenv("AUTH_DISABLED", "false")  # the ABAC layer must be enforced
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)


# ── the single writer ────────────────────────────────────────────────────────


def test_platform_roles_are_ordered_least_to_most_privileged():
    assert PLATFORM_ROLES == ("viewer", "engineer", "admin")


@pytest.mark.parametrize("value", ["Engineer", " engineer ", "ENGINEER"])
def test_platform_role_names_are_normalised(value: str):
    assert normalise_platform_role(value) == "engineer"


@pytest.mark.parametrize("value", ["owner", "superadmin", "", None, "guest"])
def test_anything_else_is_not_a_platform_role(value):
    from api.platform_roles import PlatformRoleError

    with pytest.raises(PlatformRoleError):
        normalise_platform_role(value)


def test_a_token_issued_before_the_revocation_epoch_is_revoked():
    from api.auth import User

    user = User(id="u", username="u", email="u@example.com", password_hash="x", role="engineer")
    assert token_precedes_revocation({"iat": 1}, user) is False  # no epoch yet
    epoch = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    user.tokens_revoked_at = epoch
    assert (
        token_precedes_revocation({"iat": int((epoch - timedelta(minutes=1)).timestamp())}, user)
        is True
    )
    assert (
        token_precedes_revocation({"iat": int((epoch + timedelta(minutes=1)).timestamp())}, user)
        is False
    )
    assert token_precedes_revocation({}, user) is True  # no iat: fail closed


def test_a_token_issued_in_the_second_of_the_change_is_not_revoked():
    """``iat`` is whole seconds, the epoch has microseconds: a sign-in right after an
    approval used to compare 12:00:00 < 12:00:00.737 and was refused (401 in
    tests/test_user_approvals.py). Tokens of the revocation second are current."""
    from api.auth import User

    user = User(id="u", username="u", email="u@example.com", password_hash="x", role="engineer")
    user.tokens_revoked_at = datetime(2027, 1, 1, 12, 0, 0, 737000, tzinfo=UTC)
    same_second = int(user.tokens_revoked_at.timestamp())
    assert token_precedes_revocation({"iat": same_second}, user) is False
    assert token_precedes_revocation({"iat": same_second - 1}, user) is True


# ── lifecycle: register → upgrade → chat, project, study ─────────────────────


def test_admin_upgrade_unlocks_chat_project_and_study_and_revokes_the_old_token(
    user_client, admin_headers, caplog
):
    user = _register(user_client)
    old_token = _login(user_client, user["username"])

    # iat is whole seconds: cross a second boundary so the old token is provably older than
    # the change (a token of the change's own second is current — see
    # test_a_token_issued_in_the_second_of_the_change_is_not_revoked)
    time.sleep(1.05 - (time.time() % 1))

    # viewer before the upgrade: read-only, with an explanatory denial (not a bare 403)
    denied = user_client.post(
        "/api/v1/projects", json={"name": "lc", "system_config": SYSTEM}, headers=_bearer(old_token)
    )
    assert denied.status_code == 403, denied.text
    body = denied.json()
    assert body.get("code") == "VIEWER_READ_ONLY", body
    assert (
        body.get("required_role") == "engineer"
        and body.get("message_ar")
        and "viewer" in body["detail"]
    )

    with caplog.at_level(logging.INFO, logger="api.platform_roles"):
        resp = user_client.patch(
            ROLE_ENDPOINT.format(user_id=user["user_id"]),
            json={"role": "engineer", "reason": "onboarding"},
            headers=admin_headers,
        )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "message": "User role updated",
        "user_id": user["user_id"],
        "previous_role": "viewer",
        "role": "engineer",
        "changed": True,
        "tokens_revoked": True,
    }
    assert any(
        "PLATFORM_ROLE_CHANGED" in line and "to=engineer" in line for line in caplog.messages
    )

    # the token issued while the user was a viewer stops working immediately
    stale = user_client.get("/api/v1/auth/me", headers=_bearer(old_token))
    assert stale.status_code == 401, stale.text

    # a fresh sign-in carries the new role and the ABAC layer lets the work through
    token = _login(user_client, user["username"])
    me = user_client.get("/api/v1/auth/me", headers=_bearer(token))
    assert me.status_code == 200 and me.json()["role"] == "engineer"

    project = user_client.post(
        "/api/v1/projects", json={"name": "lc", "system_config": SYSTEM}, headers=_bearer(token)
    )
    assert project.status_code in (200, 201), project.text

    study = user_client.post(
        "/api/v1/studies/run",
        json={
            "study_type": "load_flow",
            "system": SYSTEM,
            "parameters": {"max_iterations": 20, "tolerance": 1e-5},
        },
        headers=_bearer(token),
    )
    assert study.status_code == 200, study.text
    payload = study.json()
    result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    assert result.get("converged") is True, payload

    chat = user_client.post(
        "/api/v1/chat/stream", json={"message": "ما هو هبوط الجهد؟"}, headers=_bearer(token)
    )
    assert chat.status_code != 403, (
        chat.text
    )  # no provider is configured in tests → never an ABAC denial


def test_both_role_stores_agree_after_the_upgrade(user_client, admin_headers):
    user = _register(user_client)
    assert _bound_role_names_sync(user["user_id"]) == {"viewer"}
    resp = user_client.patch(
        ROLE_ENDPOINT.format(user_id=user["user_id"]),
        json={"role": "engineer"},
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    assert _bound_role_names_sync(user["user_id"]) == {"engineer"}


def _bound_role_names_sync(user_id: str) -> set[str]:
    import asyncio

    return asyncio.run(_bound_role_names(user_id))


# ── guards on the admin endpoint ─────────────────────────────────────────────


def test_self_upgrade_is_refused(user_client, admin_headers):
    resp = user_client.patch(
        ROLE_ENDPOINT.format(user_id="test-admin-id"),
        json={"role": "engineer"},
        headers=admin_headers,
    )
    assert resp.status_code == 403, resp.text


def test_non_admins_cannot_change_roles(user_client, auth_headers, viewer_headers):
    user = _register(user_client)
    for headers in (auth_headers, viewer_headers, {}):
        resp = user_client.patch(
            ROLE_ENDPOINT.format(user_id=user["user_id"]),
            json={"role": "engineer"},
            headers=headers,
        )
        assert resp.status_code in (401, 403), (headers, resp.text)


def test_unknown_user_and_unknown_role_are_rejected(user_client, admin_headers):
    assert (
        user_client.patch(
            ROLE_ENDPOINT.format(user_id="no-such-user"),
            json={"role": "engineer"},
            headers=admin_headers,
        ).status_code
        == 404
    )
    user = _register(user_client)
    assert (
        user_client.patch(
            ROLE_ENDPOINT.format(user_id=user["user_id"]),
            json={"role": "owner"},
            headers=admin_headers,
        ).status_code
        == 422
    )


def test_assigning_the_same_role_changes_nothing_and_keeps_the_tokens(user_client, admin_headers):
    user = _register(user_client)
    token = _login(user_client, user["username"])
    resp = user_client.patch(
        ROLE_ENDPOINT.format(user_id=user["user_id"]),
        json={"role": "viewer"},
        headers=admin_headers,
    )
    assert resp.status_code == 200 and resp.json()["changed"] is False
    assert user_client.get("/api/v1/auth/me", headers=_bearer(token)).status_code == 200


def test_public_registration_stays_viewer(user_client):
    user = _register(user_client)
    token = _login(user_client, user["username"])
    assert user_client.get("/api/v1/auth/me", headers=_bearer(token)).json()["role"] == "viewer"


# ── the other writers go through the same function ───────────────────────────


def test_rbac_role_assignment_updates_the_effective_role(user_client, admin_headers, registered_user):
    """The RBAC admin screen assigns through POST /auth/users/{id}/roles; a platform role
    assigned there must become the effective role too (on main only user_roles was
    written and the user stayed locked out). The seeded viewer shares the admin's tenant
    and the seeded users' password (tests/conftest.py)."""
    resp = user_client.post(
        "/api/v1/auth/users/test-viewer-id/roles",
        json={"role_ids": [_role_id("engineer")]},
        headers=admin_headers,
    )
    assert resp.status_code == 201, resp.text
    token = user_client.post(
        "/api/v1/auth/login", json={"username": "viewer", "password": registered_user["password"]}
    )
    assert token.status_code == 200, token.text
    headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
    assert user_client.get("/api/v1/auth/me", headers=headers).json()["role"] == "engineer"
    assert user_client.post(
        "/api/v1/projects", json={"name": "lc", "system_config": SYSTEM}, headers=headers
    ).status_code in (
        200,
        201,
    )
    # leave the seeded viewer as seeded (viewer), whatever the test order
    removed = user_client.delete(
        f"/api/v1/auth/users/test-viewer-id/roles/{_role_id('engineer')}", headers=admin_headers
    )
    assert removed.status_code == 200, removed.text
    assert _bound_role_names_sync("test-viewer-id") == {"viewer"}


def _role_id(name: str) -> str:
    """Id of a platform role; a role the application has not created yet is created the way the
    application creates it (``ensure_default_role_with_permissions``, the function behind
    registration and the role upgrade), so the lookup does not depend on test order — on a
    fresh database (CI, PostgreSQL) no role exists until one is needed."""
    import asyncio

    from sqlalchemy import select

    from api.rbac import Role
    from scripts.seed_rbac import ensure_default_role_with_permissions

    async def lookup() -> str:
        async with db_mod.async_session() as session:
            role_id = (await session.execute(select(Role.id).where(Role.name == name))).scalar_one_or_none()
            if role_id is None:
                role_id = (await ensure_default_role_with_permissions(session, name)).id
                await session.commit()
            return str(role_id)

    return asyncio.run(lookup())


def test_admin_review_of_a_pending_registration_keeps_both_stores_in_step(
    user_client, admin_headers, monkeypatch
):
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")
    suffix = uuid.uuid4().hex[:8]
    created = user_client.post(
        "/api/v1/auth/register",
        json={
            "username": f"pending_{suffix}",
            "email": f"pending_{suffix}@example.com",
            "password": PASSWORD,
        },
    )
    assert created.status_code == 201, created.text
    pending_id = created.json()["id"]
    resp = user_client.patch(
        f"/api/v1/auth/admin/users/{pending_id}/review",
        json={"action": "approve", "role": "engineer"},
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "engineer"
    assert _bound_role_names_sync(pending_id) == {"engineer"}


# ── invitations (admin only) ─────────────────────────────────────────────────


def test_admin_invites_an_engineer_and_the_invited_registration_gets_that_role(
    user_client, admin_headers, caplog
):
    suffix = uuid.uuid4().hex[:8]
    email = f"invitee_{suffix}@example.com"
    with caplog.at_level(logging.INFO, logger="etap.auth"):
        created = user_client.post(
            "/api/v1/auth/invites",
            # tenant names are unique: a fixed name collides with an earlier run's tenant
            json={"email": email, "role": "engineer", "company_name": f"Invitee Co {suffix}"},
            headers=admin_headers,
        )
    assert created.status_code == 201, created.text
    assert any("ADMIN_INVITE_CREATED" in line for line in caplog.messages)
    invite = created.json()
    assert invite["role"] == "engineer" and invite["token"] and invite["tenant_id"]

    accepted = user_client.post(
        "/api/v1/auth/register",
        json={
            "username": f"inv_{uuid.uuid4().hex[:8]}",
            "email": email,
            "password": PASSWORD,
            "invite_token": invite["token"],
        },
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["role"] == "engineer"


def test_non_admins_cannot_create_invitations(user_client, auth_headers):
    resp = user_client.post(
        "/api/v1/auth/invites",
        json={"email": "someone@example.com", "role": "engineer"},
        headers=auth_headers,
    )
    assert resp.status_code == 403, resp.text


# ── the default roles are seeded by a migration ──────────────────────────────


def test_the_seed_is_in_the_chain_right_before_the_head():
    from api.database_migrations import get_head_revision

    # 031_add_revoked_at_to_invitations (2027-01-02) follows the seed and is the head
    assert get_head_revision() == "031_add_revoked_at_to_invitations"


def _seed_module():
    import importlib.util

    path = (
        Path(__file__).resolve().parent.parent
        / "migrations"
        / "versions"
        / "030_seed_platform_roles.py"
    )
    spec = importlib.util.spec_from_file_location("m030", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sqlite_engine(tmp_path: Path, name: str):
    import sqlalchemy as sa

    return sa.create_engine(f"sqlite:///{tmp_path / name}")


def test_the_seed_creates_the_platform_roles_on_a_fresh_schema(tmp_path: Path):
    from api.database import Base

    engine = _sqlite_engine(tmp_path, "fresh.db")
    Base.metadata.create_all(engine)
    from api.tenants import Tenant
    from scripts.seed_rbac import _resolve_default_tenant_id

    try:
        with engine.begin() as conn:
            # migration 008 / ensure_default_tenant: the platform tenant owns the default rows
            conn.execute(
                Tenant.__table__.insert().values(
                    id=_resolve_default_tenant_id(), name="Default Organization", slug="default"
                )
            )
            created = _seed_module().seed(conn)
            names = {row[0] for row in conn.execute(sa_text("select name from roles"))}
            owners = {
                row[0] for row in conn.execute(sa_text("select distinct tenant_id from roles"))
            }
            ungranted = conn.execute(
                sa_text(
                    "select r.name from roles r where not exists ("
                    "select 1 from role_permissions rp join permissions p on p.id = rp.permission_id"
                    " where rp.role_id = r.id and p.resource = 'projects')"
                )
            ).all()
            again = _seed_module().seed(conn)
    finally:
        engine.dispose()
    from scripts.seed_rbac import PLATFORM_ROLE_NAMES, get_default_permission_pairs_for_role

    pairs = {name: set(get_default_permission_pairs_for_role(name)) for name in PLATFORM_ROLE_NAMES}
    assert created == {
        "roles": 3,
        "permissions": len(set().union(*pairs.values())),
        "grants": sum(len(p) for p in pairs.values()),
    }, created
    assert set(PLATFORM_ROLES) <= names
    assert owners == {_resolve_default_tenant_id()}
    assert ungranted == []  # every platform role can at least read projects
    assert again == {"roles": 0, "permissions": 0, "grants": 0}


def sa_text(sql: str):
    import sqlalchemy as sa

    return sa.text(sql)


def test_the_seed_binds_the_platform_roles_to_the_default_tenant_on_a_postgresql_schema(tmp_path: Path):
    """Migration 008 backfills ``tenant_id`` and makes it NOT NULL on PostgreSQL for roles and
    permissions; the first CI run of the seed wrote NULL there and the service could not boot
    ("null value in column tenant_id of relation roles"). The schema below is that one."""
    engine = _sqlite_engine(tmp_path, "pg_like.db")
    ddl = [
        "CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY, name VARCHAR(255) NOT NULL,"
        " slug VARCHAR(64) NOT NULL UNIQUE, is_active BOOLEAN NOT NULL DEFAULT 1,"
        " plan VARCHAR(32) NOT NULL DEFAULT 'free', max_projects INTEGER NOT NULL DEFAULT 10,"
        " max_users INTEGER NOT NULL DEFAULT 5, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        " updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "INSERT INTO tenants (id, name, slug) VALUES"
        " ('00000000-0000-0000-0000-000000000000', 'Platform', 'platform')",
        "CREATE TABLE roles (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL,"
        " name VARCHAR(64) NOT NULL UNIQUE, description VARCHAR(500), is_system BOOLEAN NOT NULL,"
        " created_at TIMESTAMP, updated_at TIMESTAMP)",
        "CREATE TABLE permissions (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL,"
        " resource VARCHAR(128) NOT NULL, action VARCHAR(64) NOT NULL, description VARCHAR(500),"
        " created_at TIMESTAMP, updated_at TIMESTAMP, UNIQUE (resource, action))",
        "CREATE TABLE role_permissions (role_id VARCHAR(36) NOT NULL,"
        " permission_id VARCHAR(36) NOT NULL, PRIMARY KEY (role_id, permission_id))",
    ]
    try:
        with engine.begin() as conn:
            for statement in ddl:
                conn.execute(sa_text(statement))
            created = _seed_module().seed(conn)
            rows = conn.execute(
                sa_text("select name, tenant_id from roles order by name")
            ).all()
            unowned = conn.execute(
                sa_text("select count(*) from permissions where tenant_id is null")
            ).scalar_one()
            again = _seed_module().seed(conn)
    finally:
        engine.dispose()
    from scripts.seed_rbac import _resolve_default_tenant_id

    assert created["roles"] == 3 and created["permissions"] > 0 and created["grants"] > 0
    assert rows == [
        ("admin", _resolve_default_tenant_id()),
        ("engineer", _resolve_default_tenant_id()),
        ("viewer", _resolve_default_tenant_id()),
    ]
    assert unowned == 0
    assert again == {"roles": 0, "permissions": 0, "grants": 0}


def test_the_seed_touches_a_schema_without_the_rbac_tables_not_at_all(tmp_path: Path):
    engine = _sqlite_engine(tmp_path, "empty.db")
    try:
        with engine.begin() as conn:
            assert _seed_module().seed(conn) == {"skipped": 1}
            assert sa_text_placeholder(conn) == []
    finally:
        engine.dispose()


def sa_text_placeholder(conn):
    import sqlalchemy as sa

    return conn.execute(sa.text("select name from sqlite_master where type='table'")).all()


# ── the paths the Sonar new-code period still reported as unexecuted ─────────


def test_removing_the_binding_of_the_effective_role_demotes_to_viewer(
    user_client, admin_headers, registered_user
):
    """DELETE /auth/users/{id}/roles/{role_id} on the binding of the user's effective role:
    the user always holds the binding of their effective role, so removing it demotes
    them to viewer (the fail-closed default) through the single writer — it never leaves
    them with a role they no longer hold and never promotes them. The RBAC screen is
    tenant-scoped, so the seeded viewer (the admin's tenant) is the target."""
    engineer_id = _role_id("engineer")
    assigned = user_client.post(
        "/api/v1/auth/users/test-viewer-id/roles",
        json={"role_ids": [engineer_id]},
        headers=admin_headers,
    )
    assert assigned.status_code == 201, assigned.text
    old_token = user_client.post(
        "/api/v1/auth/login", json={"username": "viewer", "password": registered_user["password"]}
    )
    assert old_token.status_code == 200, old_token.text
    headers = _bearer(old_token.json()["access_token"])
    assert user_client.get("/api/v1/auth/me", headers=headers).json()["role"] == "engineer"
    time.sleep(1.05 - (time.time() % 1))  # iat is whole seconds: the token must be older

    removed = user_client.delete(
        f"/api/v1/auth/users/test-viewer-id/roles/{engineer_id}", headers=admin_headers
    )
    assert removed.status_code == 200, removed.text

    assert _bound_role_names_sync("test-viewer-id") == {"viewer"}

    async def effective_role() -> str:
        return str((await _db_user("test-viewer-id")).role)

    import asyncio

    assert asyncio.run(effective_role()) == "viewer"
    # the engineer token stops working at once; a fresh sign-in is a viewer again
    assert user_client.get("/api/v1/auth/me", headers=headers).status_code == 401
    relogin = user_client.post(
        "/api/v1/auth/login", json={"username": "viewer", "password": registered_user["password"]}
    )
    assert relogin.status_code == 200, relogin.text
    me = user_client.get("/api/v1/auth/me", headers=_bearer(relogin.json()["access_token"]))
    assert me.status_code == 200 and me.json()["role"] == "viewer"
    denied = user_client.post(
        "/api/v1/projects",
        json={"name": "lc", "system_config": SYSTEM},
        headers=_bearer(relogin.json()["access_token"]),
    )
    assert denied.status_code == 403, denied.text


def test_removing_a_binding_the_user_does_not_hold_is_refused(user_client, admin_headers):
    """Nothing is removed and nothing is demoted when the user does not hold that binding."""
    before = _bound_role_names_sync("test-viewer-id")
    resp = user_client.delete(
        f"/api/v1/auth/users/test-viewer-id/roles/{_role_id('admin')}", headers=admin_headers
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "Role assignment not found"
    assert _bound_role_names_sync("test-viewer-id") == before


def test_an_unreadable_token_issue_time_is_treated_as_revoked():
    """``iat`` outside the range of a date (or not a number) cannot prove the token is
    newer than the change: fail closed."""
    from api.auth import User

    user = User(id="u", username="u", email="u@example.com", password_hash="x", role="engineer")
    user.tokens_revoked_at = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    assert token_precedes_revocation({"iat": 1e30}, user) is True  # year out of range
    assert token_precedes_revocation({"iat": float("nan")}, user) is True


def test_admin_rejects_a_pending_registration(user_client, admin_headers, monkeypatch):
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")
    suffix = uuid.uuid4().hex[:8]
    created = user_client.post(
        "/api/v1/auth/register",
        json={
            "username": f"rej_{suffix}",
            "email": f"rej_{suffix}@example.com",
            "password": PASSWORD,
        },
    )
    assert created.status_code == 201, created.text
    pending_id = created.json()["id"]
    resp = user_client.patch(
        f"/api/v1/auth/admin/users/{pending_id}/review",
        json={"action": "reject", "reason": "not a member"},
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["account_status"] == "rejected"
    assert resp.json()["role"] == "viewer"  # a rejected registration never gains a role
    assert _bound_role_names_sync(pending_id) == {"viewer"}
    login = user_client.post(
        "/api/v1/auth/login", json={"username": f"rej_{suffix}", "password": PASSWORD}
    )
    assert login.status_code in (401, 403), login.text


def test_the_seed_migration_never_aborts_the_boot_when_the_seed_module_is_missing(
    monkeypatch, caplog
):
    """Incident 2026-12-29: a migration must not stop the service from starting. The
    Space image does not ship ``scripts/``; the seed is skipped with a warning."""
    import types

    module = _seed_module()
    monkeypatch.setattr(module, "op", types.SimpleNamespace(get_bind=lambda: None))

    def _missing(connection):
        raise ImportError("No module named 'scripts.seed_rbac'")

    monkeypatch.setattr(module, "seed", _missing)
    with caplog.at_level(logging.WARNING, logger="migrations.030_seed_platform_roles"):
        module.upgrade()
    assert any(
        "030_seed_platform_roles skipped, seed module unavailable: ImportError" in line
        for line in caplog.messages
    )


def test_the_downgrade_leaves_the_seeded_roles_in_place(tmp_path: Path):
    """Reference data: a downgrade deletes nothing (the grants cascade through
    user_roles and would orphan real bindings); the seed is idempotent instead."""
    from api.database import Base
    from api.tenants import Tenant
    from scripts.seed_rbac import _resolve_default_tenant_id

    module = _seed_module()
    engine = _sqlite_engine(tmp_path, "downgrade.db")
    Base.metadata.create_all(engine)
    try:
        with engine.begin() as conn:
            conn.execute(
                Tenant.__table__.insert().values(
                    id=_resolve_default_tenant_id(), name="Default Organization", slug="default"
                )
            )
            assert module.seed(conn)["roles"] == 3
            before = conn.execute(sa_text("select count(*) from roles")).scalar_one()
            module.downgrade()
            after = conn.execute(sa_text("select count(*) from roles")).scalar_one()
            assert module.seed(conn) == {"roles": 0, "permissions": 0, "grants": 0}
    finally:
        engine.dispose()
    assert after == before == 3
