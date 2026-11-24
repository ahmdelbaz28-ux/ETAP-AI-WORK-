"""cad_bim/cad_models.py — Data contracts and Pydantic schemas for CAD & BIM engine.

Defines schemas for electrical single-line diagrams (SLD), title block metadata,
study traceability, and durable artifact representations.
"""

from __future__ import annotations

import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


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
        default="AhmedETAP Verified Engineering Study",
        description="Formal validation watermark",
    )


class BusCadElement(BaseModel):
    """Busbar representation in electrical CAD."""

    bus_id: str
    name: str
    voltage_kv: float
    voltage_pu: float = 1.0
    angle_deg: float = 0.0
    x: float = 0.0
    y: float = 0.0
    length: float = 30.0


class TransformerCadElement(BaseModel):
    """Two-winding transformer representation."""

    transformer_id: str
    name: str
    from_bus: str
    to_bus: str
    rating_mva: float
    primary_kv: float
    secondary_kv: float
    loading_pct: float = 0.0


class BranchCadElement(BaseModel):
    """Feeder line or cable representation."""

    branch_id: str
    from_bus: str
    to_bus: str
    length_km: float = 1.0
    current_ka: float = 0.0
    r_pu: float = 0.0
    x_pu: float = 0.0


class BreakerCadElement(BaseModel):
    """Circuit breaker representation."""

    breaker_id: str
    bus_id: str
    rating_ka: float = 25.0
    status: str = "closed"  # "closed" | "open"


class SLDExportRequest(BaseModel):
    """Request payload to generate a complete Single-Line Diagram DXF."""

    study_run_id: str
    title_block: Optional[TitleBlockMetadata] = None
    buses: list[BusCadElement] = Field(default_factory=list)
    transformers: list[TransformerCadElement] = Field(default_factory=list)
    branches: list[BranchCadElement] = Field(default_factory=list)
    breakers: list[BreakerCadElement] = Field(default_factory=list)
    dxf_version: str = Field(default="R2018", description="AutoCAD DXF version: R2018, R2010, R2000")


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
