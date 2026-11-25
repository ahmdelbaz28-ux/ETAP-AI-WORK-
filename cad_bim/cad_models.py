"""cad_bim/cad_models.py — Data contracts and Pydantic schemas for CAD & BIM engine.

Defines schemas for electrical single-line diagrams (SLD), title block metadata,
study traceability, durable artifact representations, cloud-desktop transport envelopes,
pairing tokens, and IEC 60364-5-52 conduit sizing.
"""

from __future__ import annotations

import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


# ============================================================================
# Title Block & Drawing Entities (Phase 1)
# ============================================================================


STAMP_VERIFIED = "AhmedETAP Verified Engineering Study — inputs verified"
STAMP_PRELIMINARY = "AhmedETAP Engineering Study — PRELIMINARY (contains labeled assumptions)"
STAMP_INCOMPLETE = "AhmedETAP Engineering Study — INCOMPLETE (data gaps marked)"


class TitleBlockMetadata(BaseModel):
    """Metadata for the engineering Title Block stamped on the drawing."""

    project_name: str = Field(default="AhmedETAP Electrical Network", description="Project or substation name")
    client_name: str = Field(default="Industrial Utility", description="Client or facility name")
    study_run_id: str = Field(..., description="Unique ID of the verified electrical study (Load Flow / Short Circuit)")
    solver_type: str = Field(default="Newton-Raphson (IEEE 3002.7)", description="Mathematical solver used for study")
    designed_by: str = Field(default="AhmedETAP Engineer", description="Engineer who generated the study")
    approved_by: str = Field(default="Platform Lead", description="Approving authority or lead")
    revision: str = Field(default="Rev 1.0", description="Revision tag")
    date_str: str = Field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        description="ISO date string",
    )
    verification_stamp: str = Field(
        default=STAMP_INCOMPLETE,
        description="Validation watermark computed from input completeness and assumptions",
    )


class BusCadElement(BaseModel):
    """Busbar representation in electrical CAD."""

    bus_id: str
    name: str
    voltage_kv: float
    voltage_pu: Optional[float] = None
    angle_deg: Optional[float] = None
    x: float = 0.0
    y: float = 0.0
    length: float = 30.0
    assumptions: list[str] = Field(default_factory=list)
    data_markers: list[str] = Field(default_factory=list)


class TransformerCadElement(BaseModel):
    """Two-winding transformer representation."""

    transformer_id: str
    name: str
    from_bus: str
    to_bus: str
    rating_mva: float
    primary_kv: float
    secondary_kv: float
    loading_pct: Optional[float] = None
    assumptions: list[str] = Field(default_factory=list)
    data_markers: list[str] = Field(default_factory=list)


class BranchCadElement(BaseModel):
    """Feeder line or cable representation."""

    branch_id: str
    from_bus: str
    to_bus: str
    length_km: Optional[float] = None
    current_ka: Optional[float] = None
    r_pu: Optional[float] = None
    x_pu: Optional[float] = None
    assumptions: list[str] = Field(default_factory=list)
    data_markers: list[str] = Field(default_factory=list)


class BreakerCadElement(BaseModel):
    """Circuit breaker representation."""

    breaker_id: str
    bus_id: str
    rating_ka: float
    status: str = "closed"  # "closed" | "open"
    assumptions: list[str] = Field(default_factory=list)
    data_markers: list[str] = Field(default_factory=list)


class SLDExportRequest(BaseModel):
    """Request payload to generate a complete Single-Line Diagram DXF."""

    study_run_id: str
    title_block: Optional[TitleBlockMetadata] = None
    buses: list[BusCadElement] = Field(default_factory=list)
    transformers: list[TransformerCadElement] = Field(default_factory=list)
    branches: list[BranchCadElement] = Field(default_factory=list)
    breakers: list[BreakerCadElement] = Field(default_factory=list)
    dxf_version: str = Field(default="R2018", description="AutoCAD DXF version: R2018, R2010, R2000")
    is_empty_study: bool = False
    data_gaps: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    sld_skeleton_only: bool = False
    reconciliation: Optional[dict[str, Any]] = None


class CadArtifactRecord(BaseModel):
    """Persisted artifact record metadata."""

    artifact_id: str
    tenant_id: str
    study_run_id: str
    artifact_type: str  # 'dxf', 'preview_png', 'ifc'
    file_key: str
    file_size: int
    metadata_json: Optional[dict[str, Any]] = None
    created_by: Optional[str] = None
    created_at: str
    download_url: Optional[str] = None


# ============================================================================
# Cloud-Desktop Transport & Pairing Models (Phase 2)
# ============================================================================


class PairingTokenInfo(BaseModel):
    """Cryptographic pairing token for desktop bridge authentication."""

    token: str
    tenant_id: str
    user_id: str
    created_at: str
    expires_at: str
    status: str = "active"  # "active" | "paired" | "revoked" | "expired"
    paired_client_id: Optional[str] = None
    client_software: Optional[str] = None  # "AutoCAD" | "Revit" | "DesktopBridge"
    remote_ip: Optional[str] = None


class GeneratePairingTokenRequest(BaseModel):
    """Request to generate a pairing token."""

    client_software: str = Field(default="AutoCAD", description="Target desktop software: AutoCAD or Revit")
    ttl_hours: int = Field(default=12, ge=1, le=72, description="Token validity in hours (1-72)")


class ApprovalRecord(BaseModel):
    """Dual-control approval record for SAFETY_CRITICAL / CRITICAL_PASSTHROUGH bridge actions (Gate T3)."""

    id: str = Field(..., description="Unique approval ID")
    issued_by: str = Field(..., description="Approver user ID")
    issued_by_role: str = Field(..., description="Approver role: admin or lead_engineer")
    approved_for_tenant: str = Field(..., description="Tenant ID authorized")
    action: str = Field(..., description="Approved command action")
    created_at: str = Field(..., description="ISO-8601 UTC creation timestamp")
    expires_at: str = Field(..., description="ISO-8601 UTC expiry timestamp (<= 15 min)")
    payload_sha256: str = Field(..., description="SHA-256 hex digest of canonical payload")
    consumed_at: Optional[str] = Field(default=None, description="ISO-8601 UTC timestamp when consumed (consume-once)")


class DesktopCommandEnvelope(BaseModel):
    """Strict JSON envelope for cloud-to-desktop and desktop-to-cloud commands."""

    protocol_version: str = Field(default="1.0", description="Envelope protocol version")
    command_id: str = Field(..., description="Unique command tracking ID")
    study_run_id: str = Field(..., description="Source electrical study run ID")
    target_software: str = Field(..., description="Target software: AutoCAD or Revit")
    action: str = Field(..., description="Action: draw_sld, sync_bim, query_status, ping")
    idempotency_key: str = Field(..., description="Unique key to prevent duplicated execution")
    payload: dict[str, Any] = Field(default_factory=dict, description="Command payload data")
    approval_id: Optional[str] = Field(default=None, description="Dual-control ApprovalRecord ID when required")
    source_kind: str = Field(default="user", description="Caller origin: user | planner | agent")
    timestamp: str = Field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat(),
        description="ISO timestamp",
    )


class DesktopCommandResponse(BaseModel):
    """Acknowledgement or result returned by desktop bridge."""

    command_id: str
    status: str = Field(..., description="ACK, COMPLETED, FAILED")
    entities_processed: int = 0
    error: Optional[str] = None
    timestamp: str = Field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )


# ============================================================================
# Revit Spatial, Conduit Sizing & BIM Models (Phase 2)
# ============================================================================


class CableSizingItem(BaseModel):
    """Cable item for conduit fill and space sizing calculations."""

    cable_id: str
    cross_section_mm2: float = Field(..., gt=0, description="Conductor cross-section in mm2")
    outer_diameter_mm: float = Field(..., gt=0, description="Overall cable outer diameter in mm")
    quantity: int = Field(default=1, ge=1, description="Number of identical cables")
    cores: int = Field(default=1, ge=1, description="Number of cores: 1 (single-core), 3, 4, 5")
    insulation: str = Field(default="XLPE", description="Insulation type: XLPE, PVC")


class ConduitSizingRequest(BaseModel):
    """Request for conduit sizing according to IEC 60364-5-52 or NEC."""

    cables: list[CableSizingItem]
    conduit_type: str = Field(default="PVC_RIGID", description="Conduit material: PVC_RIGID, STEEL_RIGID, EMT")
    standard: str = Field(default="IEC", description="Engineering standard: IEC (IEC 60364-5-52) or NEC (Chapter 9)")
    max_fill_override_pct: Optional[float] = Field(None, ge=10.0, le=70.0, description="Optional custom fill limit")


class ConduitSizingResult(BaseModel):
    """Calculated conduit sizing result conforming to IEC 60364-5-52."""

    recommended_nominal_mm: float
    inner_diameter_mm: float
    total_cable_area_mm2: float
    conduit_internal_area_mm2: float
    fill_percentage: float
    max_allowed_fill_percentage: float
    grouping_derating_factor: float
    standard_applied: str
    is_compliant: bool
    available_sizes_evaluated: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class BimElementItem(BaseModel):
    """3D BIM electrical component item."""

    element_id: str
    ahmedetap_element_id: str = Field(..., description="Deterministic unique identifier (AhmedEtap_ElementId)")
    category: str = Field(..., description="Conduit, CableTray, ElectricalEquipment, PanelBoard")
    name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    coordinates_start: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    coordinates_end: Optional[list[float]] = None
    sizing_info: Optional[dict[str, Any]] = None


class BimSyncPayload(BaseModel):
    """Full 3D BIM synchronization payload for Revit Bridge or IFC export."""

    study_run_id: str
    project_name: str
    elements: list[BimElementItem] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    verification_stamp: str = Field(default=STAMP_INCOMPLETE)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat()
    )
