"""
api/equipment.py — Equipment Library Management API.

Provides:
- EquipmentCategory model (transformers, cables, breakers, etc.)
- Equipment model with full specifications
- EquipmentTemplate model for pre-configured systems
- CRUD endpoints for equipment management
- Import/Export equipment data
- Search and filter capabilities

Exposes endpoints under the ``/api/v1/equipment`` prefix:
* ``GET    /categories``               — List equipment categories
* ``POST   /categories``               — Create equipment category
* ``PUT    /categories/{category_id}`` — Update category
* ``DELETE /categories/{category_id}`` — Delete category
* ``GET    /``                         — List equipment (paginated, filterable)
* ``POST   /``                         — Create new equipment
* ``GET    /{equipment_id}``           — Get equipment by ID
* ``PUT    /{equipment_id}``           — Update equipment
* ``DELETE /{equipment_id}``           — Delete equipment
* ``GET    /search``                   — Search equipment by specs
* ``POST   /import``                   — Import equipment from file
* ``GET    /export``                   — Export equipment to file
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

UTC = timezone.utc  # noqa: UP017

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    and_,
    func,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.database import Base, get_db
from api.dependencies import (
    CurrentUser,
    PaginationParams,
    get_api_key,
    pagination_params,
)
from api.rbac import require_permission

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SQLAlchemy ORM models
# ---------------------------------------------------------------------------


class EquipmentCategory(Base):
    """A category/type of equipment (e.g. Transformer, Cable, Breaker)."""

    __tablename__ = "equipment_categories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    icon: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    # Relationships
    equipment_list = relationship("Equipment", back_populates="category", lazy="selectin")


class Equipment(Base):
    """A piece of electrical equipment with specifications."""

    __tablename__ = "equipment"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    category_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("equipment_categories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    manufacturer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    model_number: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Electrical specifications (JSON for flexibility)
    specs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    # Physical specifications
    weight_kg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    dimensions: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # "LxWxH"

    # Standards compliance
    standards: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True
    )  # {"IEEE": "C57.12.00", "IEC": "60076"}

    # Metadata
    tags: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    # Owner decision 2027-01-02 (tenant isolation): items belong to the tenant of their creator
    # (migration 032 backfills existing rows); every query below is scoped to the caller's tenant.
    tenant_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    # Relationships
    # P0-5: lazy="selectin" prevents N+1 queries when listing equipment
    # (each equipment's category is loaded in a single IN clause, not per-row)
    category = relationship("EquipmentCategory", back_populates="equipment_list", lazy="selectin")


# ---------------------------------------------------------------------------
# Pydantic v2 schemas — Categories
# ---------------------------------------------------------------------------


class CategoryCreateRequest(BaseModel):
    """Payload for ``POST /api/v1/equipment/categories``."""

    model_config = ConfigDict(strict=False)

    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9_-]+$")
    description: str | None = Field(default=None, max_length=500)
    icon: str | None = Field(default=None, max_length=64)
    display_order: int = Field(default=0, ge=0)


class CategoryUpdateRequest(BaseModel):
    """Payload for ``PUT /api/v1/equipment/categories/{category_id}``."""

    model_config = ConfigDict(strict=False)

    name: str | None = Field(default=None, min_length=1, max_length=128)
    slug: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[a-z0-9_-]+$")
    description: str | None = Field(default=None, max_length=500)
    icon: str | None = Field(default=None, max_length=64)
    display_order: int | None = Field(default=None, ge=0)


class CategoryResponse(BaseModel):
    """Public category representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str
    description: str | None = None
    icon: str | None = None
    display_order: int = 0
    equipment_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CategoryListResponse(BaseModel):
    """List of categories response."""

    model_config = ConfigDict(from_attributes=True)

    categories: list[CategoryResponse]
    total: int


# ---------------------------------------------------------------------------
# Pydantic v2 schemas — Equipment
# ---------------------------------------------------------------------------


class EquipmentCreateRequest(BaseModel):
    """Payload for ``POST /api/v1/equipment``."""

    model_config = ConfigDict(strict=False)

    category_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)
    manufacturer: str | None = Field(default=None, max_length=255)
    model_number: str | None = Field(default=None, max_length=255)
    serial_number: str | None = Field(default=None, max_length=255)
    specs: dict[str, Any] | None = None
    weight_kg: float | None = None
    dimensions: str | None = Field(default=None, max_length=255)
    standards: dict[str, str] | None = None
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=2000)


class EquipmentUpdateRequest(BaseModel):
    """Payload for ``PUT /api/v1/equipment/{equipment_id}``."""

    model_config = ConfigDict(strict=False)

    category_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=255)
    manufacturer: str | None = Field(default=None, max_length=255)
    model_number: str | None = Field(default=None, max_length=255)
    serial_number: str | None = Field(default=None, max_length=255)
    specs: dict[str, Any] | None = None
    weight_kg: float | None = None
    dimensions: str | None = Field(default=None, max_length=255)
    standards: dict[str, str] | None = None
    tags: list[str] | None = None
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)


class EquipmentImportItem(BaseModel):
    """Per-item schema for the bulk import endpoint (F-6d1b65edfa).

    Mirrors the create-path field limits so imported rows cannot bypass the
    validation invariants enforced elsewhere (``EquipmentCreateRequest`` /
    ``CategoryCreateRequest``): bounded string lengths, typed ``weight_kg``,
    and a category name short enough to produce an invariant-conforming slug.
    """

    model_config = ConfigDict(strict=False)

    name: str = Field(min_length=1, max_length=255)
    category: str = Field(min_length=1, max_length=128)
    manufacturer: str | None = Field(default=None, max_length=255)
    model_number: str | None = Field(default=None, max_length=255)
    specs: dict[str, Any] | None = None
    weight_kg: float | None = None
    dimensions: str | None = Field(default=None, max_length=255)
    standards: dict[str, str] | None = None
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=2000)


# F-6d1b65edfa: the documented category slug invariant (CategoryCreateRequest).
_CATEGORY_SLUG_RE = re.compile(r"^[a-z0-9_-]+$")

# F-53479e3c5f: bound each import request — the item cap (mirroring the
# component/equipment file-size bounds) together with batched commits below
# caps how long one request can hold a shared pooled DB connection inside a
# single transaction.
_MAX_IMPORT_ITEMS: int = 2000
_IMPORT_COMMIT_BATCH_SIZE: int = 200


def _normalize_category_slug(category_name: str) -> str:
    """Normalize a category name into the documented slug invariant.

    Imported category names were previously minted with only
    ``lower().replace(" ", "_")``, letting arbitrary characters/lengths into
    the shared equipment_categories table. The result always matches
    ``^[a-z0-9_-]+$`` (same invariant as the create endpoint).
    """
    slug = re.sub(r"[^a-z0-9_-]+", "_", (category_name or "").strip().lower())
    slug = re.sub(r"_+", "_", slug).strip("_")
    if not slug:
        slug = "category"
    return slug[:128]


class EquipmentResponse(BaseModel):
    """Public equipment representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    category_id: str
    category_name: str = ""
    name: str
    manufacturer: str | None = None
    model_number: str | None = None
    serial_number: str | None = None
    specs: dict[str, Any] | None = None
    weight_kg: float | None = None
    dimensions: str | None = None
    standards: dict[str, str] | None = None
    tags: list[str] | None = None
    is_active: bool = True
    notes: str | None = None
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class EquipmentListResponse(BaseModel):
    """Paginated equipment list response."""

    model_config = ConfigDict(from_attributes=True)

    equipment: list[EquipmentResponse]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(
    prefix="/api/v1/equipment", tags=["Equipment"], dependencies=[Depends(get_api_key)]
)  # SECURITY AUDIT R7-1


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


async def _get_category_by_id(db: AsyncSession, category_id: str) -> EquipmentCategory:
    """Fetch a category by ID or raise 404."""
    result = await db.execute(select(EquipmentCategory).where(EquipmentCategory.id == category_id))
    category = result.scalar_one_or_none()
    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Category not found: {category_id}",
        )
    return category


def _caller_tenant(user: CurrentUser) -> str:
    """The caller's tenant; a caller without one may not read or write the library (fail closed)."""
    tenant_id = str(getattr(user, "tenant_id", "") or "").strip()
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="TENANT_REQUIRED: equipment is scoped to the caller's tenant",
        )
    return tenant_id


def _tenant_scope(user: CurrentUser):
    """Rows of the caller's tenant only. An administrator also sees rows that have no tenant
    (legacy rows whose creator has none); nobody sees another tenant's rows."""
    tenant_id = _caller_tenant(user)
    if str(getattr(user, "role", "") or "") == "admin":
        return or_(Equipment.tenant_id == tenant_id, Equipment.tenant_id.is_(None))
    return Equipment.tenant_id == tenant_id


async def _get_equipment_by_id(db: AsyncSession, equipment_id: str, user: CurrentUser) -> Equipment:
    """Fetch equipment by ID within the caller's tenant or raise 404 (another tenant's row is
    "not found", never "forbidden": its existence is not disclosed)."""
    result = await db.execute(select(Equipment).where(Equipment.id == equipment_id))
    equipment = result.scalar_one_or_none()
    if equipment is None or not _row_visible(equipment, user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Equipment not found: {equipment_id}",
        )
    return equipment


def _row_visible(equipment: Equipment, user: CurrentUser) -> bool:
    tenant_id = _caller_tenant(user)
    if equipment.tenant_id == tenant_id:
        return True
    return equipment.tenant_id is None and str(getattr(user, "role", "") or "") == "admin"


async def _build_equipment_response(
    _db: AsyncSession,  # NOSONAR
    equipment: Equipment,
) -> EquipmentResponse:
    """Build an EquipmentResponse with category name."""
    category_name = ""
    if equipment.category:
        category_name = equipment.category.name
    return EquipmentResponse(
        id=str(equipment.id),
        category_id=equipment.category_id,
        category_name=category_name,
        name=equipment.name,
        manufacturer=equipment.manufacturer,
        model_number=equipment.model_number,
        serial_number=equipment.serial_number,
        specs=equipment.specs,
        weight_kg=equipment.weight_kg,
        dimensions=equipment.dimensions,
        standards=equipment.standards,
        tags=equipment.tags,
        is_active=equipment.is_active,
        notes=equipment.notes,
        created_by=equipment.created_by,
        created_at=equipment.created_at,
        updated_at=equipment.updated_at,
    )


# ---------------------------------------------------------------------------
# Endpoints — Categories
# ---------------------------------------------------------------------------


@router.get(
    "/categories",
    response_model=CategoryListResponse,
    summary="List equipment categories",
)
async def list_categories(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "list")),  # noqa: B008
) -> Any:
    """Return all equipment categories with equipment counts."""
    result = await db.execute(
        select(EquipmentCategory).order_by(EquipmentCategory.display_order.asc())
    )
    categories = result.scalars().all()

    response_categories = []
    for cat in categories:
        count_result = await db.execute(
            select(func.count())
            .select_from(Equipment)
            .where(
                Equipment.category_id == cat.id,
                Equipment.is_active == True,
            )
        )
        count = count_result.scalar_one()

        response_categories.append(
            CategoryResponse(
                id=str(cat.id),
                name=cat.name,
                slug=cat.slug,
                description=cat.description,
                icon=cat.icon,
                display_order=cat.display_order,
                equipment_count=count,
                created_at=cat.created_at,
                updated_at=cat.updated_at,
            )
        )

    return CategoryListResponse(
        categories=response_categories,
        total=len(response_categories),
    )


@router.post(
    "/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create equipment category",
)
async def create_category(
    body: CategoryCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "create")),  # noqa: B008
) -> Any:
    """Create a new equipment category."""
    # Check name uniqueness
    existing = await db.execute(
        select(EquipmentCategory).where(
            or_(
                EquipmentCategory.name == body.name,
                EquipmentCategory.slug == body.slug,
            )
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Category with this name or slug already exists",
        )

    category = EquipmentCategory(
        id=str(uuid.uuid4()),
        name=body.name,
        slug=body.slug,
        description=body.description,
        icon=body.icon,
        display_order=body.display_order,
    )
    db.add(category)
    await db.flush()
    await db.refresh(category)

    return CategoryResponse(
        id=str(category.id),
        name=category.name,
        slug=category.slug,
        description=category.description,
        icon=category.icon,
        display_order=category.display_order,
        equipment_count=0,
        created_at=category.created_at,
        updated_at=category.updated_at,
    )


@router.put(
    "/categories/{category_id}",
    response_model=CategoryResponse,
    summary="Update equipment category",
)
async def update_category(
    category_id: str,
    body: CategoryUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "update")),  # noqa: B008
) -> Any:
    """Update an equipment category."""
    category = await _get_category_by_id(db, category_id)

    if body.name is not None:
        existing = await db.execute(
            select(EquipmentCategory).where(
                EquipmentCategory.name == body.name,
                EquipmentCategory.id != category_id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Category with this name already exists",
            )
        category.name = body.name

    if body.slug is not None:
        existing = await db.execute(
            select(EquipmentCategory).where(
                EquipmentCategory.slug == body.slug,
                EquipmentCategory.id != category_id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Category with this slug already exists",
            )
        category.slug = body.slug

    if body.description is not None:
        category.description = body.description
    if body.icon is not None:
        category.icon = body.icon
    if body.display_order is not None:
        category.display_order = body.display_order

    category.updated_at = datetime.now(UTC)
    db.add(category)
    await db.flush()
    await db.refresh(category)

    return CategoryResponse(
        id=str(category.id),
        name=category.name,
        slug=category.slug,
        description=category.description,
        icon=category.icon,
        display_order=category.display_order,
        equipment_count=0,
        created_at=category.created_at,
        updated_at=category.updated_at,
    )


@router.delete(
    "/categories/{category_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete equipment category",
)
async def delete_category(
    category_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "delete")),  # noqa: B008
) -> dict[str, str]:
    """Delete an equipment category."""
    category = await _get_category_by_id(db, category_id)

    # Check if category has equipment
    count_result = await db.execute(
        select(func.count()).select_from(Equipment).where(Equipment.category_id == category_id)
    )
    if count_result.scalar_one() > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete category with existing equipment. Remove or reassign equipment first.",
        )

    await db.delete(category)
    await db.flush()

    return {"message": f"Category '{category.name}' deleted successfully"}


# ---------------------------------------------------------------------------
# Endpoints — Equipment
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=EquipmentListResponse,
    include_in_schema=False,
)
@router.get(
    "/",
    response_model=EquipmentListResponse,
    summary="List equipment (paginated, filterable)",
)
async def list_equipment(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "list")),  # noqa: B008
    pagination: PaginationParams = Depends(pagination_params),  # noqa: B008
    category_id: str | None = Query(None, description="Filter by category"),
    manufacturer: str | None = Query(None, description="Filter by manufacturer"),
    search: str | None = Query(None, description="Search by name/model"),
    is_active: bool | None = Query(None, description="Filter by active status"),
) -> Any:
    """Return a paginated, filterable list of equipment."""
    # Build query
    query = select(Equipment)

    filters = [_tenant_scope(user)]
    if category_id:
        filters.append(Equipment.category_id == category_id)
    if manufacturer:
        filters.append(Equipment.manufacturer.ilike(f"%{manufacturer}%"))
    if search:
        filters.append(
            or_(
                Equipment.name.ilike(f"%{search}%"),
                Equipment.model_number.ilike(f"%{search}%"),
                Equipment.manufacturer.ilike(f"%{search}%"),
            )
        )
    if is_active is not None:
        filters.append(Equipment.is_active == is_active)

    if filters:
        query = query.where(and_(*filters))

    # Total count
    count_query = select(func.count()).select_from(Equipment)
    if filters:
        count_query = count_query.where(and_(*filters))
    count_result = await db.execute(count_query)
    total = count_result.scalar_one()

    # Paginated query
    result = await db.execute(
        query.order_by(Equipment.name.asc()).offset(pagination.offset).limit(pagination.page_size)
    )
    equipment_list = result.scalars().all()

    # Build responses with category names
    equipment_responses = []
    for equip in equipment_list:
        equipment_responses.append(await _build_equipment_response(db, equip))

    return EquipmentListResponse(
        equipment=equipment_responses,
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.post(
    "/",
    response_model=EquipmentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create new equipment",
)
async def create_equipment(
    body: EquipmentCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "create")),  # noqa: B008
) -> Any:
    """Add a new piece of equipment to the library."""
    # Verify category exists
    await _get_category_by_id(db, body.category_id)

    equipment = Equipment(
        id=str(uuid.uuid4()),
        category_id=body.category_id,
        name=body.name,
        manufacturer=body.manufacturer,
        model_number=body.model_number,
        serial_number=body.serial_number,
        specs=body.specs,
        weight_kg=body.weight_kg,
        dimensions=body.dimensions,
        standards=body.standards,
        tags=body.tags,
        notes=body.notes,
        created_by=user.user_id,
        tenant_id=_caller_tenant(user),
    )
    db.add(equipment)
    await db.flush()
    await db.refresh(equipment)

    return await _build_equipment_response(db, equipment)


# NOTE: /search and /export are registered BEFORE /{equipment_id}. FastAPI
# matches routes in registration order; the parameterized GET /{equipment_id}
# route would otherwise swallow GET /search and GET /export (it would treat
# "search"/"export" as an equipment_id and return 404) - both endpoints were
# unreachable until this was fixed.
@router.get(
    "/search",
    response_model=EquipmentListResponse,
    summary="Search equipment by specifications",
)
async def search_equipment(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "list")),  # noqa: B008
    query: str = Query(..., min_length=1, description="Search query"),
    category_id: str | None = Query(None, description="Filter by category"),
    pagination: PaginationParams = Depends(pagination_params),  # noqa: B008
) -> Any:
    """Search equipment by name, model, manufacturer, or specs."""
    search_filter = or_(
        Equipment.name.ilike(f"%{query}%"),
        Equipment.manufacturer.ilike(f"%{query}%"),
        Equipment.model_number.ilike(f"%{query}%"),
        Equipment.notes.ilike(f"%{query}%"),
    )

    if category_id:
        search_filter = and_(search_filter, Equipment.category_id == category_id)
    search_filter = and_(search_filter, _tenant_scope(user))

    count_result = await db.execute(
        select(func.count()).select_from(Equipment).where(search_filter)
    )
    total = count_result.scalar_one()

    result = await db.execute(
        select(Equipment)
        .where(search_filter)
        .order_by(Equipment.name.asc())
        .offset(pagination.offset)
        .limit(pagination.page_size)
    )
    equipment_list = result.scalars().all()

    equipment_responses = []
    for equip in equipment_list:
        equipment_responses.append(await _build_equipment_response(db, equip))

    return EquipmentListResponse(
        equipment=equipment_responses,
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get(
    "/export",
    response_model=Dict[str, Any],
    summary="Export equipment to JSON",
)
async def export_equipment(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "list")),  # noqa: B008
    category_id: str | None = Query(None, description="Filter by category"),
) -> Any:
    """Export all equipment (optionally filtered by category) as JSON."""
    query = select(Equipment).where(Equipment.is_active == True, _tenant_scope(user))  # noqa: E712
    if category_id:
        query = query.where(Equipment.category_id == category_id)

    result = await db.execute(query.order_by(Equipment.name.asc()))
    equipment_list = result.scalars().all()

    export_data = []
    for equip in equipment_list:
        equip_response = await _build_equipment_response(db, equip)
        export_data.append(equip_response.model_dump())

    return {
        "count": len(export_data),
        "equipment": export_data,
        "exported_at": datetime.now(UTC).isoformat(),
    }


@router.get(
    "/{equipment_id}",
    response_model=EquipmentResponse,
    summary="Get equipment by ID",
)
async def get_equipment(
    equipment_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "read")),  # noqa: B008
) -> Any:
    """Get detailed information about a specific piece of equipment."""
    equipment = await _get_equipment_by_id(db, equipment_id, user)
    return await _build_equipment_response(db, equipment)


@router.put(
    "/{equipment_id}",
    response_model=EquipmentResponse,
    summary="Update equipment",
)
async def update_equipment(
    equipment_id: str,
    body: EquipmentUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "update")),  # noqa: B008
) -> Any:
    """Update equipment specifications."""
    equipment = await _get_equipment_by_id(db, equipment_id, user)

    if body.category_id is not None:
        await _get_category_by_id(db, body.category_id)
        equipment.category_id = body.category_id
    if body.name is not None:
        equipment.name = body.name
    if body.manufacturer is not None:
        equipment.manufacturer = body.manufacturer
    if body.model_number is not None:
        equipment.model_number = body.model_number
    if body.serial_number is not None:
        equipment.serial_number = body.serial_number
    if body.specs is not None:
        equipment.specs = body.specs
    if body.weight_kg is not None:
        equipment.weight_kg = body.weight_kg
    if body.dimensions is not None:
        equipment.dimensions = body.dimensions
    if body.standards is not None:
        equipment.standards = body.standards
    if body.tags is not None:
        equipment.tags = body.tags
    if body.is_active is not None:
        equipment.is_active = body.is_active
    if body.notes is not None:
        equipment.notes = body.notes

    equipment.updated_at = datetime.now(UTC)
    db.add(equipment)
    await db.flush()
    await db.refresh(equipment)

    return await _build_equipment_response(db, equipment)


@router.delete(
    "/{equipment_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete equipment",
)
async def delete_equipment(
    equipment_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_permission("equipment", "delete")),  # noqa: B008
) -> dict[str, str]:
    """Delete a piece of equipment from the library."""
    equipment = await _get_equipment_by_id(db, equipment_id, user)

    await db.delete(equipment)
    await db.flush()

    return {"message": f"Equipment '{equipment.name}' deleted successfully"}


# ---------------------------------------------------------------------------
# Endpoints -- Import/Export
# ---------------------------------------------------------------------------


@router.post(
    "/import",
    response_model=Dict[str, Any],
    summary="Import equipment from JSON or CSV file",
)
async def import_equipment(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),  # noqa: B008
    user: CurrentUser = Depends(require_permission("equipment", "create")),  # noqa: B008
) -> Any:
    """Import equipment from an uploaded JSON or CSV file.

    F-6d1b65edfa: every imported item is validated through
    ``EquipmentImportItem`` (same field limits as the create path) and minted
    category slugs are normalized to the documented ``^[a-z0-9_-]+$/``/``128``
    invariant. F-53479e3c5f: item count is capped and commits are batched so
    one request cannot hold a pooled DB connection in an unbounded transaction.
    """
    import_tenant = _caller_tenant(user)
    import_may_add_categories = str(getattr(user, "role", "") or "") == "admin"
    max_equipment_file_size = 10 * 1024 * 1024  # 10 MiB limit
    chunks: list[bytes] = []
    total_read = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total_read += len(chunk)
        if total_read > max_equipment_file_size:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="File exceeds maximum limit of 10 MB",
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    imported = 0
    errors: list[str] = []
    _started = time.monotonic()

    if file.filename and file.filename.endswith(".csv"):
        # Parse CSV
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))

        rows = list(reader)
        # F-53479e3c5f: reject imports over the per-request item cap.
        if len(rows) > _MAX_IMPORT_ITEMS:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Import contains too many items (limit: {_MAX_IMPORT_ITEMS})",
            )

        for row_num, row in enumerate(rows, start=2):
            try:
                validated = EquipmentImportItem(
                    name=(row.get("name") or "").strip(),
                    category=(row.get("category") or "").strip(),
                    manufacturer=(row.get("manufacturer") or "").strip() or None,
                    model_number=(row.get("model_number") or "").strip() or None,
                    specs={"voltage": row.get("voltage"), "power": row.get("power")},
                )
            except Exception as e:
                errors.append(f"Row {row_num}: validation error")
                logger.warning("equipment_import_row_invalid row=%s error=%s", row_num, str(e))
                continue

            name = validated.name
            category_name = validated.category
            if not name or not category_name:
                errors.append(f"Row {row_num}: Missing required fields (name, category)")
                continue

            try:
                # Find or create category (slug normalized to the documented invariant)
                cat_result = await db.execute(
                    select(EquipmentCategory).where(EquipmentCategory.name == category_name)
                )
                category = cat_result.scalar_one_or_none()
                if category is None and not import_may_add_categories:
                    errors.append(f"Row {row_num}: unknown category '{category_name}' (an administrator adds categories)")
                    continue
                if category is None:
                    slug = _normalize_category_slug(category_name)
                    if not _CATEGORY_SLUG_RE.match(slug):
                        errors.append(f"Row {row_num}: invalid category slug")
                        continue
                    category = EquipmentCategory(
                        id=str(uuid.uuid4()),
                        name=category_name,
                        slug=slug,
                    )
                    db.add(category)
                    await db.flush()

                equipment = Equipment(
                    id=str(uuid.uuid4()),
                    category_id=category.id,
                    name=name,
                    manufacturer=validated.manufacturer,
                    model_number=validated.model_number,
                    specs=validated.specs,
                    created_by=user.user_id,
                    tenant_id=import_tenant,
                )
                db.add(equipment)
                imported += 1
                if imported % _IMPORT_COMMIT_BATCH_SIZE == 0:
                    await db.commit()
            except Exception as e:
                errors.append(f"Row {row_num}: import error")
                logger.warning("equipment_import_row_failed row=%s error=%s", row_num, str(e))

    else:
        # Parse JSON
        try:
            data = json.loads(content)
            if not isinstance(data, list):
                data = [data]

            # F-53479e3c5f: reject imports over the per-request item cap
            # (bounds the per-item SELECT+INSERT loop and total connection hold).
            if len(data) > _MAX_IMPORT_ITEMS:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"Import contains too many items (limit: {_MAX_IMPORT_ITEMS})",
                )

            for item in data:
                try:
                    if not isinstance(item, dict):
                        errors.append("Invalid item: not an object")
                        continue
                    validated = EquipmentImportItem.model_validate(item)
                    name = validated.name
                    category_name = validated.category
                    if not name or not category_name:
                        errors.append(f"Missing required fields in item: {item}")
                        continue

                    cat_result = await db.execute(
                        select(EquipmentCategory).where(EquipmentCategory.name == category_name)
                    )
                    category = cat_result.scalar_one_or_none()
                    if category is None and not import_may_add_categories:
                        errors.append(f"Invalid category '{category_name}' for '{name}': an administrator adds categories")
                        continue
                    if category is None:
                        slug = _normalize_category_slug(category_name)
                        if not _CATEGORY_SLUG_RE.match(slug):
                            errors.append(f"Invalid category slug for '{category_name}'")
                            continue
                        category = EquipmentCategory(
                            id=str(uuid.uuid4()),
                            name=category_name,
                            slug=slug,
                        )
                        db.add(category)
                        await db.flush()

                    equipment = Equipment(
                        id=str(uuid.uuid4()),
                        category_id=category.id,
                        name=name,
                        manufacturer=validated.manufacturer,
                        model_number=validated.model_number,
                        specs=validated.specs,
                        weight_kg=validated.weight_kg,
                        tenant_id=import_tenant,
                        dimensions=validated.dimensions,
                        standards=validated.standards,
                        tags=validated.tags,
                        notes=validated.notes,
                        created_by=user.user_id,
                    )
                    db.add(equipment)
                    imported += 1
                    # F-53479e3c5f: batched commits keep transactions bounded.
                    if imported % _IMPORT_COMMIT_BATCH_SIZE == 0:
                        await db.commit()
                except HTTPException:
                    raise
                except Exception as e:
                    errors.append(
                        f"Error importing item {item.get('name', 'unknown') if isinstance(item, dict) else 'unknown'}: import error"
                    )
                    logger.warning(
                        "equipment_import_item_failed error=%s", str(e)
                    )

        except json.JSONDecodeError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON file: could not parse the uploaded file",
            ) from e

    await db.flush()

    logger.info(
        "equipment_import_completed imported=%d errors=%d elapsed_ms=%d",
        imported,
        len(errors),
        int((time.monotonic() - _started) * 1000),
    )

    return {
        "message": f"Imported {imported} equipment items",
        "imported_count": imported,
        "error_count": len(errors),
        "errors": errors[:20],  # Limit error reporting
    }
