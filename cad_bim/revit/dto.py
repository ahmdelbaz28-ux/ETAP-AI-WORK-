"""cad_bim/revit/dto.py — Standardized Revit <-> AhmedETAP Data Transfer Objects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class RevitElementDTO(BaseModel):
    """Data Transfer Object representing a single Revit model element (metric mm coordinates)."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="Unique Revit element identifier")
    name: str = Field(..., description="Element display name")
    category: str = Field(..., description="Revit category display or BuiltIn name")
    family: str = Field(default="", description="Family name")
    type: str = Field(default="", description="Symbol / Type name")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Extracted element parameters")
    location: Optional[dict[str, float]] = Field(default=None, description="XYZ coordinates in millimeters")
    geometry: Optional[dict[str, Any]] = Field(default=None, description="Geometry bounds/metadata")
    level: Optional[str] = Field(default=None, description="Associated Revit level")
    workset: Optional[str] = Field(default=None, description="Workset assignment")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ElectricalAssetDTO(BaseModel):
    """Normalized electrical engineering asset extracted from a Revit element (no guessed ratings)."""

    model_config = ConfigDict(extra="ignore")

    element_id: str = Field(..., description="Original Revit element ID")
    ahmedetap_element_id: str = Field(default="", description="Deterministic AhmedEtap_ElementId")
    asset_type: str = Field(..., description="Classified electrical asset type")
    name: str = Field(..., description="Asset name")
    voltage_rating_v: Optional[float] = Field(default=None, description="Voltage rating in Volts")
    power_rating_w: Optional[float] = Field(default=None, description="Active/apparent power in Watts/VA")
    current_rating_a: Optional[float] = Field(default=None, description="Current rating in Amperes")
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    serial_number: Optional[str] = None
    connections: list[str] = Field(default_factory=list)
    location_mm: Optional[dict[str, float]] = Field(default=None, description="XYZ position in mm")
    data_gaps: list[str] = Field(default_factory=list, description="Explicit missing electrical parameters")
    electrical_parameters: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SyncStatusDTO(BaseModel):
    """Tracks synchronization outcome, incremental counts, and ExportFidelity."""

    model_config = ConfigDict(extra="ignore")

    sync_id: str
    project_id: str
    status: str
    progress: float = 0.0
    total_elements: int = 0
    processed_elements: int = 0
    successful_elements: int = 0
    failed_elements: int = 0
    unsupported_elements: int = 0
    fidelity: str = Field(default="LOSSLESS", description="ExportFidelity classification")
    start_time: datetime = Field(default_factory=lambda: datetime.now(UTC))
    end_time: Optional[datetime] = None
    error_details: Optional[dict[str, str]] = None
    message: Optional[str] = None


class ModelMetadataDTO(BaseModel):
    """Revit model structural and telemetry metadata."""

    model_config = ConfigDict(extra="ignore")

    model_id: str
    project_name: str
    project_number: Optional[str] = None
    revit_version: str = "2024"
    model_units: str = "Metric_mm"
    total_elements: int = 0
    electrical_elements: int = 0
    geometry_elements: int = 0
    file_size: int = 0


class RevitProjectDTO(BaseModel):
    """Revit project sync descriptor bound to AhmedETAP workspace."""

    model_config = ConfigDict(extra="ignore")

    project_id: str
    project_name: str
    revit_file_path: Optional[str] = None
    sync_enabled: bool = True
    last_sync: Optional[datetime] = None
    status: str = "active"
    owner: Optional[str] = None


class RevitSyncLogDTO(BaseModel):
    """Structured audit log entry produced during Revit sync."""

    model_config = ConfigDict(extra="ignore")

    log_id: str
    sync_id: str
    project_id: str
    operation_type: str
    element_id: Optional[str] = None
    status: str
    message: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    duration_ms: Optional[int] = None
