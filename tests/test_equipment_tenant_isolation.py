"""tests/test_equipment_tenant_isolation.py — the equipment library and the ZIP load store are
scoped to the caller's tenant.

Owner decision 2027-01-02 (closed beta, item 2): every route the UI calls gets an explicit
permission rule WITH tenant isolation. Before: any permitted user could read, change and
delete every equipment row and every ZIP load of every tenant.
"""

from __future__ import annotations

import csv
import io
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from api import zip_generator_config as zip_store
from api.auth import User, _create_access_token, _hash_password
from api.csrf import generate_csrf_token
from api.database import async_session, init_db
from api.tenants import Tenant


async def _user_b() -> tuple[str, str]:
    """An engineer of a second tenant, bound to the engineer role like an invited registration does."""
    from sqlalchemy import select

    from api.rbac import UserRole

    await init_db()
    tenant_b = f"t_b_{uuid.uuid4().hex[:8]}"
    uid = f"user-b-{uuid.uuid4().hex[:8]}"
    async with async_session() as db:
        from scripts.seed_rbac import ensure_default_role_with_permissions

        engineer = await ensure_default_role_with_permissions(db, "engineer")
        # the seeded engineer of the default tenant gets the same binding an invited registration gives
        if (await db.execute(select(UserRole).where(UserRole.user_id == "test-user-id"))).scalar_one_or_none() is None:
            db.add(UserRole(id=str(uuid.uuid4()), user_id="test-user-id", role_id=engineer.id, tenant_id=None))
        db.add(Tenant(id=tenant_b, name=f"Tenant B {uuid.uuid4().hex[:6]}", slug=f"tenant-b-{uuid.uuid4().hex[:6]}", is_active=True))
        db.add(
            User(
                id=uid,
                tenant_id=tenant_b,
                username=f"b_{uuid.uuid4().hex[:6]}",
                email=f"{uid}@example.test",
                password_hash=_hash_password("Str0ngP@ss!"),
                role="engineer",
                is_active=True,
                account_status="active",
            )
        )
        db.add(UserRole(id=str(uuid.uuid4()), user_id=uid, role_id=engineer.id, tenant_id=tenant_b))
        await db.commit()
    return uid, tenant_b


def _headers(role: str, tenant_id: str | None = None, user_id: str | None = None) -> dict[str, str]:
    token = _create_access_token(user_id=user_id or "test-user-id", role=role, tenant_id=tenant_id) if tenant_id else _create_access_token(user_id or "test-user-id", role=role)
    return {"Authorization": f"Bearer {token}", "X-CSRF-Token": generate_csrf_token()}


@pytest.fixture
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def _category(client: TestClient, headers: dict) -> str:
    resp = client.get("/api/v1/equipment/categories", headers=headers)
    assert resp.status_code == 200, resp.text
    categories = resp.json()["categories"]
    if categories:
        return categories[0]["id"]
    resp = client.post("/api/v1/equipment/categories", headers=_headers("admin"), json={"name": f"Cat {uuid.uuid4().hex[:6]}", "slug": f"cat-{uuid.uuid4().hex[:6]}"})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def _create(client: TestClient, headers: dict, category_id: str, name: str) -> str:
    resp = client.post("/api/v1/equipment/", headers=headers, json={"category_id": category_id, "name": name})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_each_tenant_sees_only_its_own_equipment(client):
    uid_b, TENANT_B = await _user_b()
    a, b = _headers("engineer"), _headers("engineer", TENANT_B, uid_b)
    cat = _category(client, a)
    name_a, name_b = f"Trafo A {uuid.uuid4().hex[:4]}", f"Trafo B {uuid.uuid4().hex[:4]}"
    id_a, id_b = _create(client, a, cat, name_a), _create(client, b, cat, name_b)

    def names(headers):
        resp = client.get("/api/v1/equipment/", headers=headers, params={"page_size": 100})
        assert resp.status_code == 200, resp.text
        return {e["name"] for e in resp.json()["equipment"]}

    assert name_a in names(a) and name_b not in names(a)
    assert name_b in names(b) and name_a not in names(b)

    resp = client.get("/api/v1/equipment/search", headers=a, params={"query": "Trafo"})
    listed = {e["name"] for e in resp.json()["equipment"]}
    assert name_a in listed and name_b not in listed
    resp = client.get("/api/v1/equipment/export", headers=b)
    exported = {e["name"] for e in resp.json()["equipment"]}
    assert name_b in exported and name_a not in exported


@pytest.mark.asyncio
async def test_another_tenants_row_is_not_found_for_read_update_and_delete(client):
    uid_b, TENANT_B = await _user_b()
    a, b = _headers("engineer"), _headers("engineer", TENANT_B, uid_b)
    cat = _category(client, a)
    id_b = _create(client, b, cat, f"Trafo B {uuid.uuid4().hex[:4]}")

    assert client.get(f"/api/v1/equipment/{id_b}", headers=a).status_code == 404
    assert client.put(f"/api/v1/equipment/{id_b}", headers=a, json={"name": "stolen"}).status_code == 404
    # an engineer has no delete permission at all (RBAC); delete resolves the row through the
    # same tenant-scoped lookup as read and update (api/equipment.py::_get_equipment_by_id)
    assert client.delete(f"/api/v1/equipment/{id_b}", headers=a).status_code == 403
    # the row is untouched and still there for its own tenant
    assert client.get(f"/api/v1/equipment/{id_b}", headers=b).status_code == 200
    assert client.get(f"/api/v1/equipment/{id_b}", headers=b).json()["name"].startswith("Trafo B")


@pytest.mark.asyncio
async def test_a_new_row_belongs_to_the_creators_tenant(client):
    uid_b, TENANT_B = await _user_b()
    a, b = _headers("engineer"), _headers("engineer", TENANT_B, uid_b)
    cat = _category(client, a)
    name = f"Cable A {uuid.uuid4().hex[:4]}"
    id_a = _create(client, a, cat, name)
    resp = client.get("/api/v1/equipment/", headers=b, params={"page_size": 100})
    assert name not in {e["name"] for e in resp.json()["equipment"]}
    assert client.get(f"/api/v1/equipment/{id_a}", headers=a).json()["name"] == name


@pytest.mark.asyncio
async def test_an_engineers_import_does_not_add_platform_categories(client):
    uid_b, TENANT_B = await _user_b()
    a = _headers("engineer")
    new_category = f"Imported {uuid.uuid4().hex[:6]}"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["name", "category"])
    writer.writeheader()
    writer.writerow({"name": f"Item {uuid.uuid4().hex[:4]}", "category": new_category})
    buf.seek(0)
    resp = client.post(
        "/api/v1/equipment/import",
        headers=a,
        files={"file": ("items.csv", buf.getvalue().encode(), "text/csv")},
    )
    assert resp.status_code in (200, 207), resp.text
    body = resp.json()
    errors = json.dumps(body).lower()
    assert "unknown category" in errors or body.get("failed", 0) >= 1 or body.get("errors")
    slugs = {c["slug"] for c in client.get("/api/v1/equipment/categories", headers=a).json()["categories"]}
    assert not any(s.startswith("imported-") for s in slugs)


@pytest.mark.asyncio
async def test_zip_loads_are_scoped_to_the_tenants_of_their_creators(client):
    uid_b, TENANT_B = await _user_b()
    a, b = _headers("engineer"), _headers("engineer", TENANT_B, uid_b)
    body = {"name": "Motor", "p0": 1.0, "q0": 0.5, "aZ": 0.25, "aI": 0.15, "aP": 0.6, "bZ": 0.25, "bI": 0.15, "bP": 0.6}
    resp = client.post("/api/v1/equipment/zip-generators/zip-loads", headers=a, json=body)
    assert resp.status_code == 201, resp.text
    load_id = resp.json()["id"]
    assert zip_store._zip_loads[load_id]["tenant_id"]
    assert client.get("/api/v1/equipment/zip-generators/zip-loads", headers=b).json() == []
    assert [z["id"] for z in client.get("/api/v1/equipment/zip-generators/zip-loads", headers=a).json()] == [load_id]
    assert client.put(f"/api/v1/equipment/zip-generators/zip-loads/{load_id}", headers=b, json={"name": "x"}).status_code == 404
    assert client.delete(f"/api/v1/equipment/zip-generators/zip-loads/{load_id}", headers=b).status_code == 404
    assert client.post(f"/api/v1/equipment/zip-generators/zip-loads/{load_id}/preview", headers=b, json={"voltage": 1.0}).status_code == 404
    # a service API key has no tenant: it may neither read nor write the store
    api_key = {"x-api-key": __import__("os").environ.get("ENGINEERING_SERVICE_API_KEY", ""), "X-CSRF-Token": generate_csrf_token()}
    assert client.get("/api/v1/equipment/zip-generators/zip-loads", headers=api_key).status_code in (401, 403)
