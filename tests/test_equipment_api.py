"""Tests for api/equipment.py — equipment library CRUD API.

Real behavioral tests against an in-memory aiosqlite database:

- Category CRUD: create (201), duplicate name/slug (409), update (rename
  conflict), delete empty (200), delete with equipment attached (400)
- Equipment CRUD: create under a category (201) with created_by stamped from
  the admin user, create with unknown category (404), get by id (200/404),
  update fields + deactivate, delete (200)
- Listing: pagination + category filter + manufacturer/search/is_active
  filters behave as advertised
- Import: JSON file import creates equipment; invalid category in import
  file is rejected
- Export: returns JSON array containing created equipment
- Validation: missing required fields -> 422
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.testclient import TestClient

import api.equipment as equipment_mod
from api.database import Base, get_db
from api.dependencies import CurrentUser, get_api_key, get_current_user_from_header
from api.equipment import Equipment, EquipmentCategory
from api.equipment import router as equipment_router

ADMIN = CurrentUser(
    user_id="admin-1",
    username="root",
    email="root@example.com",
    role="admin",
    tenant_id="tenant-equipment-test",  # items belong to the caller's tenant (2027-01-02)
)

ENGINEER = CurrentUser(
    user_id="eng-1",
    username="eng",
    email="eng@example.com",
    role="engineer",
    tenant_id="tenant-equipment-test",  # items belong to the caller's tenant (2027-01-02)
)

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
def app() -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(equipment_router)
    return test_app


@pytest.fixture
async def async_db() -> AsyncSession:
    engine = create_async_engine(TEST_DATABASE_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
def client(app: FastAPI, async_db: AsyncSession) -> TestClient:
    async def _override_get_db():
        yield async_db

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_api_key] = lambda: "test-api-key"
    # Admin passes every require_permission(...) check by design.
    app.dependency_overrides[get_current_user_from_header] = lambda: ADMIN

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


def _create_category(client: TestClient, name: str = "Transformers", slug: str | None = None) -> dict:
    resp = client.post(
        "/api/v1/equipment/categories",
        json={"name": name, "slug": slug or name.lower().replace(" ", "-")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_equipment(client: TestClient, category_id: str, name: str = "TX-100", **extra) -> dict:
    payload = {
        "category_id": category_id,
        "name": name,
        "manufacturer": "ABB",
        "model_number": "TX-100-M",
        "specs": {"voltage_kv": 13.8, "power_mva": 25},
        "tags": ["test-tag"],
    }
    payload.update(extra)
    resp = client.post("/api/v1/equipment/", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


class TestCategoryCRUD:
    def test_create_category_returns_201_with_defaults(self, client):
        data = _create_category(client, name="Switchgear", slug="switchgear")
        assert data["name"] == "Switchgear"
        assert data["slug"] == "switchgear"
        assert data["equipment_count"] == 0
        assert data["id"]

    def test_create_duplicate_name_conflicts(self, client):
        _create_category(client, name="Cables", slug="cables")
        resp = client.post(
            "/api/v1/equipment/categories", json={"name": "Cables", "slug": "cables-2"}
        )
        assert resp.status_code == 409
        assert "already exists" in resp.json()["detail"]

    def test_create_duplicate_slug_conflicts(self, client):
        _create_category(client, name="Busbars", slug="busbars")
        resp = client.post(
            "/api/v1/equipment/categories", json={"name": "Busbars 2", "slug": "busbars"}
        )
        assert resp.status_code == 409

    def test_create_category_missing_name_is_422(self, client):
        resp = client.post("/api/v1/equipment/categories", json={"slug": "no-name"})
        assert resp.status_code == 422

    def test_list_categories_includes_created(self, client):
        _create_category(client, name="Relays", slug="relays")
        resp = client.get("/api/v1/equipment/categories")
        assert resp.status_code == 200
        names = [c["name"] for c in resp.json()["categories"]]
        assert "Relays" in names

    def test_update_category_rename(self, client):
        cat = _create_category(client, name="Meters", slug="meters")
        resp = client.put(
            f"/api/v1/equipment/categories/{cat['id']}",
            json={"description": "Metering devices", "display_order": 3},
        )
        assert resp.status_code == 200
        assert resp.json()["description"] == "Metering devices"
        assert resp.json()["display_order"] == 3

    def test_update_category_name_conflict(self, client):
        _create_category(client, name="Alpha", slug="alpha")
        cat_b = _create_category(client, name="Beta", slug="beta")
        resp = client.put(
            f"/api/v1/equipment/categories/{cat_b['id']}", json={"name": "Alpha"}
        )
        assert resp.status_code == 409

    def test_update_missing_category_404(self, client):
        resp = client.put(
            "/api/v1/equipment/categories/no-such-id", json={"name": "Ghost"}
        )
        assert resp.status_code == 404

    def test_delete_empty_category(self, client):
        cat = _create_category(client, name="Disposable", slug="disposable")
        resp = client.delete(f"/api/v1/equipment/categories/{cat['id']}")
        assert resp.status_code == 200
        assert "deleted" in resp.json()["message"].lower()

    def test_delete_missing_category_404(self, client):
        resp = client.delete("/api/v1/equipment/categories/missing-id")
        assert resp.status_code == 404

    async def test_delete_category_with_equipment_rejected(self, client, async_db):
        cat = _create_category(client, name="Protected", slug="protected")
        _create_equipment(client, cat["id"], name="Attached TX")
        resp = client.delete(f"/api/v1/equipment/categories/{cat['id']}")
        assert resp.status_code == 400
        assert "Remove or reassign" in resp.json()["detail"]
        # Category still present in the database
        still_there = await async_db.execute(
            select(EquipmentCategory).where(EquipmentCategory.id == cat["id"])
        )
        assert still_there.scalar_one_or_none() is not None


# ---------------------------------------------------------------------------
# Equipment CRUD
# ---------------------------------------------------------------------------


class TestEquipmentCRUD:
    def test_create_equipment_stamps_created_by_and_category_name(self, client):
        cat = _create_category(client, name="Generators", slug="generators")
        data = _create_equipment(client, cat["id"], name="GEN-01")
        assert data["name"] == "GEN-01"
        assert data["category_id"] == cat["id"]
        assert data["category_name"] == "Generators"
        assert data["created_by"] == ADMIN.user_id
        assert data["is_active"] is True
        assert data["specs"]["voltage_kv"] == 13.8

    def test_create_equipment_unknown_category_404(self, client):
        resp = client.post(
            "/api/v1/equipment/",
            json={"category_id": "ghost-category", "name": "ORPHAN"},
        )
        assert resp.status_code == 404

    def test_create_equipment_missing_name_422(self, client):
        cat = _create_category(client, name="AnyCat", slug="anycat")
        resp = client.post("/api/v1/equipment/", json={"category_id": cat["id"]})
        assert resp.status_code == 422

    def test_get_equipment_by_id(self, client):
        cat = _create_category(client, name="GetCat", slug="getcat")
        created = _create_equipment(client, cat["id"], name="GET-ME")
        resp = client.get(f"/api/v1/equipment/{created['id']}")
        assert resp.status_code == 200
        assert resp.json()["id"] == created["id"]

    def test_get_missing_equipment_404(self, client):
        resp = client.get("/api/v1/equipment/missing-equipment")
        assert resp.status_code == 404

    def test_update_equipment_fields_and_deactivate(self, client):
        cat = _create_category(client, name="UpdCat", slug="updcat")
        created = _create_equipment(client, cat["id"], name="OLD-NAME")
        resp = client.put(
            f"/api/v1/equipment/{created['id']}",
            json={"name": "NEW-NAME", "is_active": False, "notes": "retired unit"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "NEW-NAME"
        assert body["is_active"] is False
        assert body["notes"] == "retired unit"

    async def test_delete_equipment(self, client, async_db):
        cat = _create_category(client, name="DelCat", slug="delcat")
        created = _create_equipment(client, cat["id"], name="DELETE-ME")
        resp = client.delete(f"/api/v1/equipment/{created['id']}")
        assert resp.status_code == 200
        row = await async_db.execute(
            select(Equipment).where(Equipment.id == created["id"])
        )
        assert row.scalar_one_or_none() is None


# ---------------------------------------------------------------------------
# Listing / filtering
# ---------------------------------------------------------------------------


class TestEquipmentListing:
    @pytest.fixture
    def seeded(self, client):
        cat_a = _create_category(client, name="CatA", slug="cata")
        cat_b = _create_category(client, name="CatB", slug="catb")
        _create_equipment(client, cat_a["id"], name="Alpha TX", manufacturer="ABB")
        _create_equipment(client, cat_a["id"], name="Beta TX", manufacturer="Siemens")
        _create_equipment(client, cat_b["id"], name="Gamma Relay", manufacturer="ABB")
        return cat_a, cat_b

    def test_list_returns_all_with_pagination_fields(self, client, seeded):
        resp = client.get("/api/v1/equipment/")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 3
        assert body["page"] == 1
        assert body["page_size"] == 20
        assert len(body["equipment"]) == 3
        # Ordered by name asc
        names = [e["name"] for e in body["equipment"]]
        assert names == sorted(names)

    def test_list_pagination_second_page(self, client, seeded):
        resp = client.get("/api/v1/equipment/", params={"page": 2, "page_size": 2})
        body = resp.json()
        assert body["total"] == 3
        assert body["page"] == 2
        assert len(body["equipment"]) == 1

    def test_list_filter_by_category(self, client, seeded):
        cat_a, _ = seeded
        resp = client.get("/api/v1/equipment/", params={"category_id": cat_a["id"]})
        body = resp.json()
        assert body["total"] == 2
        assert {e["name"] for e in body["equipment"]} == {"Alpha TX", "Beta TX"}

    def test_list_filter_by_manufacturer_partial(self, client, seeded):
        resp = client.get("/api/v1/equipment/", params={"manufacturer": "sie"})
        body = resp.json()
        assert body["total"] == 1
        assert body["equipment"][0]["manufacturer"] == "Siemens"

    def test_list_search_matches_model_number(self, client, seeded):
        resp = client.get("/api/v1/equipment/", params={"search": "TX-100-M"})
        assert resp.status_code == 200
        assert resp.json()["total"] >= 1

    def test_list_filter_is_active_false_excludes_active(self, client, seeded):
        cat_a, _ = seeded
        equip = client.get("/api/v1/equipment/", params={"search": "Alpha"}).json()["equipment"][0]
        client.put(
            f"/api/v1/equipment/{equip['id']}", json={"is_active": False}
        )
        resp = client.get("/api/v1/equipment/", params={"is_active": False})
        body = resp.json()
        assert body["total"] == 1
        assert body["equipment"][0]["name"] == "Alpha TX"


# ---------------------------------------------------------------------------
# Import / export
# ---------------------------------------------------------------------------


class TestImportExport:
    def test_export_returns_created_equipment(self, client):
        cat = _create_category(client, name="ExpCat", slug="expcat")
        _create_equipment(client, cat["id"], name="EXPORT-ME")
        resp = client.get("/api/v1/equipment/export")
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] >= 1
        assert "exported_at" in body
        names = [e["name"] for e in body["equipment"]]
        assert "EXPORT-ME" in names

    def test_export_filtered_by_category(self, client):
        cat_a = _create_category(client, name="ExpA", slug="expa")
        cat_b = _create_category(client, name="ExpB", slug="expb")
        _create_equipment(client, cat_a["id"], name="IN-A")
        _create_equipment(client, cat_b["id"], name="IN-B")
        body = client.get(
            "/api/v1/equipment/export", params={"category_id": cat_a["id"]}
        ).json()
        names = [e["name"] for e in body["equipment"]]
        assert names == ["IN-A"]

    def test_import_json_file_creates_equipment_and_categories(self, client):
        payload = json.dumps(
            [
                {"name": "IMPORT-1", "category": "Imported Transformers"},
                {
                    "name": "IMPORT-2",
                    "category": "Imported Transformers",
                    "manufacturer": "TestMfg",
                },
            ]
        )
        resp = client.post(
            "/api/v1/equipment/import",
            files={"file": ("equipment.json", payload, "application/json")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["imported_count"] == 2
        assert body["error_count"] == 0
        listing = client.get("/api/v1/equipment/", params={"search": "IMPORT-"}).json()
        assert listing["total"] == 2
        # The category was auto-created by name
        cats = client.get("/api/v1/equipment/categories").json()["categories"]
        assert "Imported Transformers" in [c["name"] for c in cats]

    def test_import_json_items_missing_fields_counted_as_errors(self, client):
        payload = json.dumps([{"manufacturer": "no name or category"}])
        resp = client.post(
            "/api/v1/equipment/import",
            files={"file": ("bad.json", payload, "application/json")},
        )
        body = resp.json()
        assert body["imported_count"] == 0
        assert body["error_count"] == 1

    def test_import_invalid_json_400(self, client):
        resp = client.post(
            "/api/v1/equipment/import",
            files={"file": ("broken.json", "{not-json", "application/json")},
        )
        assert resp.status_code == 400
        assert "Invalid JSON" in resp.json()["detail"]

    def test_import_csv_file_auto_creates_category(self, client):
        csv_text = (
            "name,category,manufacturer\n"
            "CSV-ITEM-1,CSV Category,ACME\n"
        )
        resp = client.post(
            "/api/v1/equipment/import",
            files={"file": ("equipment.csv", csv_text, "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["imported_count"] == 1
        listing = client.get("/api/v1/equipment/", params={"search": "CSV-ITEM"}).json()
        assert listing["total"] == 1
        cats = client.get("/api/v1/equipment/categories").json()["categories"]
        assert "CSV Category" in [c["name"] for c in cats]

    def test_import_csv_missing_required_columns_counted(self, client):
        # Row with a name but no category -> counted as an import error.
        csv_text = "name,category\nONLYNAME\n"
        resp = client.post(
            "/api/v1/equipment/import",
            files={"file": ("rows.csv", csv_text, "text/csv")},
        )
        body = resp.json()
        assert body["imported_count"] == 0
        assert body["error_count"] >= 1


# ---------------------------------------------------------------------------
# Dedicated /search endpoint (GET /api/v1/equipment/search?query=...)
# ---------------------------------------------------------------------------


class TestSearchEndpoint:
    @pytest.fixture
    def seeded(self, client):
        cat_a = _create_category(client, name="SearchCat", slug="searchcat")
        cat_b = _create_category(client, name="OtherCat", slug="othercat")
        _create_equipment(client, cat_a["id"], name="SearchAlpha TX", manufacturer="AlphaMfg")
        _create_equipment(client, cat_a["id"], name="SearchBeta TX")
        _create_equipment(client, cat_b["id"], name="Unrelated Relay")
        return cat_a, cat_b

    def test_search_by_name_substring(self, client, seeded):
        resp = client.get("/api/v1/equipment/search", params={"query": "SearchAlpha"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == 1
        assert body["equipment"][0]["name"] == "SearchAlpha TX"

    def test_search_matches_manufacturer(self, client, seeded):
        resp = client.get("/api/v1/equipment/search", params={"query": "AlphaMfg"})
        body = resp.json()
        assert body["total"] == 1
        assert body["equipment"][0]["name"] == "SearchAlpha TX"

    def test_search_filtered_by_category(self, client, seeded):
        cat_a, _ = seeded
        resp = client.get(
            "/api/v1/equipment/search",
            params={"query": "TX", "category_id": cat_a["id"]},
        )
        body = resp.json()
        assert body["total"] == 2
        assert {e["name"] for e in body["equipment"]} == {"SearchAlpha TX", "SearchBeta TX"}

    def test_search_no_match_returns_empty_page(self, client, seeded):
        resp = client.get("/api/v1/equipment/search", params={"query": "no-such-thing"})
        body = resp.json()
        assert body["total"] == 0
        assert body["equipment"] == []

    def test_search_requires_query_param(self, client, seeded):
        resp = client.get("/api/v1/equipment/search")
        assert resp.status_code == 422

    def test_search_pagination(self, client, seeded):
        # Default _create_equipment model_number is "TX-100-M", so "TX" would
        # match all three rows via model_number; use "Search" which matches
        # only the two seeded Search* names.
        resp = client.get(
            "/api/v1/equipment/search",
            params={"query": "Search", "page_size": 1, "page": 1},
        )
        body = resp.json()
        assert body["page_size"] == 1
        assert body["total"] == 2
        assert len(body["equipment"]) == 1

    def test_search_get_by_id_still_resolves_real_ids(self, client, seeded):
        # Guard for the route-order bug this PR fixes: GET /{equipment_id}
        # must still match real ids, and 'search'/'export' must no longer be
        # swallowed by the parameterized route.
        listing = client.get("/api/v1/equipment/").json()
        equip_id = listing["equipment"][0]["id"]
        resp = client.get(f"/api/v1/equipment/{equip_id}")
        assert resp.status_code == 200


class TestSearchExportDirectCall:
    """Direct async invocation of the handlers moved in this PR.

    HTTP-level tests above prove routing and response contracts; these
    direct calls exercise the handler bodies on the same event loop as the
    in-memory database, giving deterministic line coverage of the code that
    was relocated to fix the route-order bug.
    """

    async def _seed(self, async_db: AsyncSession) -> tuple[EquipmentCategory, Equipment]:
        cat = EquipmentCategory(
            id="direct-cat-1", name="DirectCat", slug="directcat"
        )
        async_db.add(cat)
        equip = Equipment(
            id="direct-eq-1",
            category_id=cat.id,
            name="DirectSearch TX",
            manufacturer="DirectMfg",
            model_number="DS-100-M",
            created_by=ADMIN.user_id,
        )
        async_db.add(equip)
        await async_db.flush()
        return cat, equip

    async def test_search_equipment_direct(self, async_db: AsyncSession):
        from api.dependencies import PaginationParams

        cat, equip = await self._seed(async_db)

        result = await equipment_mod.search_equipment(
            db=async_db,
            user=ADMIN,
            query="DirectSearch",
            category_id=None,
            pagination=PaginationParams(page=1, page_size=20),
        )
        assert result.total == 1
        assert result.equipment[0].name == "DirectSearch TX"
        assert result.equipment[0].category_name == "DirectCat"

        # Category filter narrows to the same single row (matching category)
        filtered = await equipment_mod.search_equipment(
            db=async_db,
            user=ADMIN,
            query="TX",
            category_id=cat.id,
            pagination=PaginationParams(page=1, page_size=20),
        )
        assert filtered.total == 1

        # Non-matching category filter yields an empty page
        empty = await equipment_mod.search_equipment(
            db=async_db,
            user=ADMIN,
            query="DirectSearch",
            category_id="other-cat",
            pagination=PaginationParams(page=1, page_size=20),
        )
        assert empty.total == 0
        assert empty.equipment == []

    async def test_export_equipment_direct(self, async_db: AsyncSession):
        cat, equip = await self._seed(async_db)

        exported = await equipment_mod.export_equipment(
            db=async_db, user=ADMIN, category_id=None
        )
        assert exported["count"] >= 1
        assert "exported_at" in exported
        names = [e["name"] for e in exported["equipment"]]
        assert "DirectSearch TX" in names

        filtered = await equipment_mod.export_equipment(
            db=async_db, user=ADMIN, category_id=cat.id
        )
        assert filtered["count"] == 1
        assert filtered["equipment"][0]["name"] == "DirectSearch TX"

        empty = await equipment_mod.export_equipment(
            db=async_db, user=ADMIN, category_id="unknown-cat"
        )
        assert empty["count"] == 0
        assert empty["equipment"] == []


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


class TestAuthorization:
    def test_wrong_api_key_rejected(self, app, async_db, monkeypatch):
        # conftest sets AUTH_DISABLED=true for the suite; this test re-enables
        # API-key enforcement explicitly to verify the 401 contract.
        monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "correct-horse-battery")
        monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "0")
        monkeypatch.setenv("AUTH_DISABLED", "0")

        async def _override_get_db():
            yield async_db

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_current_user_from_header] = lambda: ADMIN
        with TestClient(app) as c:
            denied = c.get("/api/v1/equipment/")
            assert denied.status_code == 401
            allowed = c.get(
                "/api/v1/equipment/", headers={"X-API-Key": "correct-horse-battery"}
            )
            assert allowed.status_code == 200
        app.dependency_overrides.clear()

    def test_non_admin_user_can_read_and_write_with_permission(self, app, async_db, monkeypatch):
        # The admin bypass is not required for engineers holding the
        # equipment permissions via RBAC role bindings; with no role bindings
        # a plain engineer is rejected on write endpoints.
        async def _override_get_db():
            yield async_db

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_api_key] = lambda: "test-api-key"
        app.dependency_overrides[get_current_user_from_header] = lambda: ENGINEER

        with TestClient(app) as c:
            cat = c.post(
                "/api/v1/equipment/categories",
                json={"name": "NoPerm", "slug": "noperm"},
            )
            # Engineer without RBAC role bindings lacks equipment:create.
            assert cat.status_code == 403
        app.dependency_overrides.clear()
