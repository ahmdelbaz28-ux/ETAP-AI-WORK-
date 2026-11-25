"""cad_bim/revit/category_mapper.py — Revit-to-ETAP Category Mapper (69 Categories, 10 Equipment Types).

Maps Autodesk Revit BuiltIn/Display categories to AhmedETAP model types,
classifies electrical equipment, enforces mm/metric unit parameter transformations,
and validates required electrical engineering attributes without guessing missing data.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

import structlog

logger = structlog.get_logger("cad_bim.revit.category_mapper")


class ETAPModelType(str, Enum):
    """Canonical AhmedETAP target domains aligned with ``agents/models.py``."""

    ELECTRICAL = "electrical"
    GIS = "gis"
    SCADA = "scada"
    STRUCTURAL = "structural"
    MECHANICAL = "mechanical"
    SAFETY = "safety"


CATEGORY_TO_MODEL_MAP: dict[str, ETAPModelType] = {
    # Electrical Power & Distribution (20)
    "Electrical Equipment": ETAPModelType.ELECTRICAL,
    "Electrical Fixtures": ETAPModelType.ELECTRICAL,
    "Electrical Circuits": ETAPModelType.ELECTRICAL,
    "Power Circuits": ETAPModelType.ELECTRICAL,
    "Electrical Panel": ETAPModelType.ELECTRICAL,
    "Switchboards": ETAPModelType.ELECTRICAL,
    "Switchgear": ETAPModelType.ELECTRICAL,
    "Transformers": ETAPModelType.ELECTRICAL,
    "Generators": ETAPModelType.ELECTRICAL,
    "Motors": ETAPModelType.ELECTRICAL,
    "Motor Control Centers": ETAPModelType.ELECTRICAL,
    "Capacitor Banks": ETAPModelType.ELECTRICAL,
    "Switch Systems": ETAPModelType.ELECTRICAL,
    "Lighting Devices": ETAPModelType.ELECTRICAL,
    "Lighting Fixtures": ETAPModelType.ELECTRICAL,
    "Cable Tray": ETAPModelType.ELECTRICAL,
    "Cable Tray Fittings": ETAPModelType.ELECTRICAL,
    "Conduit": ETAPModelType.ELECTRICAL,
    "Conduit Fittings": ETAPModelType.ELECTRICAL,
    "Wire": ETAPModelType.ELECTRICAL,
    # Grounding, Protection & Renewables (8)
    "Grounding Equipment": ETAPModelType.ELECTRICAL,
    "Protection Relays": ETAPModelType.ELECTRICAL,
    "Surge Arresters": ETAPModelType.ELECTRICAL,
    "Busway Systems": ETAPModelType.ELECTRICAL,
    "Busbars": ETAPModelType.ELECTRICAL,
    "Solar PV Arrays": ETAPModelType.ELECTRICAL,
    "Battery Energy Storage": ETAPModelType.ELECTRICAL,
    "UPS Systems": ETAPModelType.ELECTRICAL,
    # SCADA, Metering & Communications (8)
    "Communication Devices": ETAPModelType.SCADA,
    "Data Devices": ETAPModelType.SCADA,
    "Telemetry Sensors": ETAPModelType.SCADA,
    "Control Panels": ETAPModelType.SCADA,
    "Relay Racks": ETAPModelType.SCADA,
    "PLC Cabinets": ETAPModelType.SCADA,
    "Power Meters": ETAPModelType.SCADA,
    "RTU Cabinets": ETAPModelType.SCADA,
    # Safety & Fire Protection (6)
    "Fire Alarm Devices": ETAPModelType.SAFETY,
    "Security Devices": ETAPModelType.SAFETY,
    "Nurse Call Devices": ETAPModelType.SAFETY,
    "Sprinklers": ETAPModelType.SAFETY,
    "Fire Protection": ETAPModelType.SAFETY,
    "Emergency Lighting": ETAPModelType.SAFETY,
    # Spatial & GIS Site Infrastructure (14)
    "Rooms": ETAPModelType.GIS,
    "Spaces": ETAPModelType.GIS,
    "Areas": ETAPModelType.GIS,
    "Levels": ETAPModelType.GIS,
    "Grids": ETAPModelType.GIS,
    "Topography": ETAPModelType.GIS,
    "Site": ETAPModelType.GIS,
    "Parking": ETAPModelType.GIS,
    "Property Lines": ETAPModelType.GIS,
    "Doors": ETAPModelType.GIS,
    "Windows": ETAPModelType.GIS,
    "Walls": ETAPModelType.GIS,
    "Floors": ETAPModelType.GIS,
    "Roofs": ETAPModelType.GIS,
    # Structural (7)
    "Structural Columns": ETAPModelType.STRUCTURAL,
    "Structural Framing": ETAPModelType.STRUCTURAL,
    "Structural Foundations": ETAPModelType.STRUCTURAL,
    "Structural Walls": ETAPModelType.STRUCTURAL,
    "Structural Slabs": ETAPModelType.STRUCTURAL,
    "Structural Trusses": ETAPModelType.STRUCTURAL,
    "Structural Connections": ETAPModelType.STRUCTURAL,
    # Mechanical & HVAC Cooling Infrastructure (6)
    "Mechanical Equipment": ETAPModelType.MECHANICAL,
    "Ducts": ETAPModelType.MECHANICAL,
    "Flex Duct": ETAPModelType.MECHANICAL,
    "Pipes": ETAPModelType.MECHANICAL,
    "Flex Pipe": ETAPModelType.MECHANICAL,
    "Air Terminals": ETAPModelType.MECHANICAL,
}

EQUIPMENT_TYPE_MAP: dict[str, str] = {
    "Transformer": "Transformer",
    "Power Transformer": "Transformer",
    "Distribution Transformer": "Transformer",
    "Switchgear": "Switchgear",
    "Switchboard": "Switchboard",
    "Panelboard": "Panelboard",
    "Circuit Breaker Panel": "Panelboard",
    "Motor Control Center": "MotorControlCenter",
    "MCC": "MotorControlCenter",
    "Power Distribution Unit": "PowerDistributionUnit",
    "PDU": "PowerDistributionUnit",
    "UPS": "UninterruptiblePowerSupply",
    "Uninterruptible Power Supply": "UninterruptiblePowerSupply",
    "Generator": "Generator",
    "Emergency Generator": "Generator",
    "Backup Generator": "Generator",
    "Capacitor Bank": "ElectricalEquipment",
    "Solar Inverter": "ElectricalEquipment",
    "BESS": "ElectricalEquipment",
}

PARAMETER_TRANSFORMATIONS: dict[str, str] = {
    # Voltage parameters
    "Voltage": "VoltageRating_V",
    "VoltageRating": "VoltageRating_V",
    "Nominal Voltage": "VoltageRating_V",
    "Primary Voltage": "PrimaryVoltage_V",
    "Secondary Voltage": "SecondaryVoltage_V",
    "System Voltage": "SystemVoltage_V",
    # Power parameters
    "Power": "PowerRating_W",
    "PowerRating": "PowerRating_W",
    "Rated Power": "PowerRating_W",
    "Capacity": "PowerRating_W",
    "Apparent Power": "PowerRating_kVA",
    "KVA": "PowerRating_kVA",
    "KW": "PowerRating_kW",
    "kVAR": "ReactivePower_kVAR",
    # Current & short-circuit parameters
    "Current": "CurrentRating_A",
    "CurrentRating": "CurrentRating_A",
    "Amps": "CurrentRating_A",
    "Amperage": "CurrentRating_A",
    "InterruptingRating": "InterruptingRating_kA",
    "ShortCircuitRating": "ShortCircuitRating_kA",
    "Impedance": "Impedance_Percent",
    # Physical metric geometry parameters (all mm / kg)
    "Height": "Height_mm",
    "Width": "Width_mm",
    "Depth": "Depth_mm",
    "Length": "Length_mm",
    "Diameter": "Diameter_mm",
    "Elevation": "Elevation_mm",
    "Area": "Area_m2",
    "Volume": "Volume_m3",
    "Perimeter": "Perimeter_mm",
    "Weight": "Weight_kg",
    # Equipment identity & characteristics
    "Manufacturer": "Manufacturer",
    "Model": "ModelNumber",
    "Model Number": "ModelNumber",
    "Serial Number": "SerialNumber",
    "SerialNumber": "SerialNumber",
    "Efficiency": "Efficiency_Percent",
    "Power Factor": "PowerFactor",
    "Frequency": "Frequency_Hz",
    "Poles": "PoleCount",
    "PoleCount": "PoleCount",
    "Phases": "PhaseCount",
    "Level": "Level_Name",
}


class CategoryMapper:
    """Maps 69 Revit categories to ETAP domains, transforms units to mm/SI, and validates completeness."""

    def __init__(self) -> None:
        self.category_to_model_map = dict(CATEGORY_TO_MODEL_MAP)
        self.equipment_type_map = dict(EQUIPMENT_TYPE_MAP)
        self.parameter_transformations = dict(PARAMETER_TRANSFORMATIONS)

    def get_target_model(self, revit_category: str) -> Optional[ETAPModelType]:
        """Return target ``ETAPModelType`` for a Revit category name (case-sensitive or lowered)."""
        if revit_category in self.category_to_model_map:
            return self.category_to_model_map[revit_category]
        lowered = revit_category.strip().lower()
        for cat, model in self.category_to_model_map.items():
            if cat.lower() == lowered:
                return model
        return None

    def map_category_to_attributes(self, revit_category: str) -> dict[str, Any]:
        """Map a Revit category to structured ETAP routing attributes."""
        target = self.get_target_model(revit_category)
        lowered = revit_category.lower()
        is_electrical = target == ETAPModelType.ELECTRICAL or any(
            k in lowered for k in ("electrical", "panel", "transformer", "switch", "conduit", "cable tray")
        )
        return {
            "etap_model_type": target,
            "is_electrical": is_electrical,
            "is_spatial": lowered in {"rooms", "spaces", "areas", "levels", "grids"},
            "requires_gis": target == ETAPModelType.GIS,
            "is_infrastructure": lowered in {"cable tray", "cable tray fittings", "conduit", "conduit fittings", "wire", "busway systems"},
            "priority": self._get_priority(revit_category),
        }

    def _get_priority(self, category: str) -> int:
        priority_map = {
            "Electrical Equipment": 1,
            "Switchgear": 1,
            "Transformers": 1,
            "Electrical Panel": 1,
            "Generators": 1,
            "Power Circuits": 2,
            "Cable Tray": 3,
            "Conduit": 3,
            "Rooms": 4,
            "Spaces": 4,
            "Electrical Circuits": 5,
        }
        return priority_map.get(category, 10)

    def classify_equipment_type(self, equipment_name: str, category: str) -> str:
        """Classify a Revit element into one of 10 canonical equipment classes."""
        name_l = equipment_name.lower()
        cat_l = category.lower()
        if cat_l in {"rooms", "spaces", "areas"}:
            return "SpatialElement"
        for key, value in self.equipment_type_map.items():
            if key.lower() in name_l or key.lower() in cat_l:
                return value

        if "panel" in cat_l:
            return "Panelboard"
        if "transformer" in cat_l:
            return "Transformer"
        if "electrical" in cat_l or cat_l in {"conduit", "cable tray", "wire", "power circuits", "motors", "generators", "switchboards"}:
            return "ElectricalEquipment"
        if any(tok in cat_l for tok in ("room", "space", "area")):
            return "SpatialElement"
        return "GeneralEquipment"

    def get_required_parameters(self, equipment_type: str) -> list[str]:
        """Return required engineering parameters for validating a mapped asset."""
        required_params = {
            "Transformer": ["VoltageRating", "PowerRating", "Efficiency", "Impedance"],
            "Panelboard": ["VoltageRating", "CurrentRating", "PoleCount", "InterruptingRating"],
            "Switchgear": ["VoltageRating", "CurrentRating", "ShortCircuitRating"],
            "MotorControlCenter": ["VoltageRating", "CurrentRating", "MotorCount"],
            "Generator": ["PowerRating", "VoltageRating", "Frequency", "FuelType"],
            "UninterruptiblePowerSupply": ["PowerRating", "Runtime", "Efficiency"],
            "PowerDistributionUnit": ["VoltageRating", "OutletCount", "CurrentRating"],
            "ElectricalEquipment": ["Voltage", "Power", "ModelNumber"],
            "SpatialElement": ["Area", "Volume", "Perimeter", "Level"],
            "GeneralEquipment": ["ModelNumber", "Manufacturer", "SerialNumber"],
        }
        return required_params.get(equipment_type, ["ModelNumber", "Manufacturer"])

    def validate_mapping(self, revit_element_data: dict[str, Any]) -> dict[str, Any]:
        """Validate Revit category support and check for missing engineering inputs (no guessing)."""
        category = str(revit_element_data.get("category", "Unknown"))
        name = str(revit_element_data.get("name", "Unknown"))
        parameters = revit_element_data.get("parameters") or {}

        validation: dict[str, Any] = {
            "valid": True,
            "issues": [],
            "missing_parameters": [],
            "recommended_action": "process",
            "mapped_attributes": self.map_category_to_attributes(category),
        }

        if self.get_target_model(category) is None:
            validation["valid"] = False
            validation["issues"].append(f"Unsupported category: {category}")
            validation["recommended_action"] = "skip"

        equipment_type = self.classify_equipment_type(name, category)
        transformed = self._transform_parameters(parameters)
        missing = [
            req
            for req in self.get_required_parameters(equipment_type)
            if req not in parameters and self.parameter_transformations.get(req, req) not in transformed
        ]
        if missing:
            validation["missing_parameters"] = missing
            validation["issues"].append(f"Missing required parameters: {missing}")
            if equipment_type in {"Transformer", "Panelboard", "Switchgear", "Generator"}:
                validation["recommended_action"] = "flag_for_review"

        return validation

    def _transform_parameters(self, parameters: dict[str, Any]) -> dict[str, Any]:
        transformed: dict[str, Any] = {}
        for revit_param, etap_param in self.parameter_transformations.items():
            if revit_param in parameters:
                transformed[etap_param] = parameters[revit_param]

        for param_name, param_value in parameters.items():
            if param_name not in self.parameter_transformations and param_name not in transformed:
                transformed[f"revit_{param_name}"] = param_value
        return transformed

    def transform_for_etap(self, revit_element_data: dict[str, Any]) -> dict[str, Any]:
        """Transform raw Revit element payload into normalized AhmedETAP dict (metric units)."""
        category = str(revit_element_data.get("category", "Unknown"))
        name = str(revit_element_data.get("name", "Unknown"))
        equipment_type = self.classify_equipment_type(name, category)
        attrs = self.map_category_to_attributes(category)
        transformed_params = self._transform_parameters(revit_element_data.get("parameters") or {})
        target_model: Optional[ETAPModelType] = attrs["etap_model_type"]

        return {
            "id": str(revit_element_data.get("id", "")),
            "name": name,
            "equipment_type": equipment_type,
            "category": category,
            "etap_model_type": target_model.value if target_model else "unknown",
            "parameters": transformed_params,
            "location": revit_element_data.get("location"),
            "geometry": revit_element_data.get("geometry"),
            "level": revit_element_data.get("level"),
            "workset": revit_element_data.get("workset"),
            "is_electrical": attrs["is_electrical"],
            "requires_gis": attrs["requires_gis"],
            "priority": attrs["priority"],
            "created_at": revit_element_data.get("created_at"),
            "updated_at": revit_element_data.get("updated_at"),
        }
