"""tests/cad_bim/test_category_mapper.py — Stage 7 69-Category Mapper Verification Suite."""

from __future__ import annotations

from cad_bim.revit import (
    CATEGORY_TO_MODEL_MAP,
    PARAMETER_TRANSFORMATIONS,
    CategoryMapper,
    ETAPModelType,
)


def test_all_categories():
    """Verify exact 69-category coverage mapped across ETAPModelType members."""
    mapper = CategoryMapper()
    assert len(CATEGORY_TO_MODEL_MAP) == 69
    for cat, expected in CATEGORY_TO_MODEL_MAP.items():
        resolved = mapper.get_target_model(cat)
        assert isinstance(resolved, ETAPModelType)
        assert resolved == expected
    assert mapper.get_target_model("electrical equipment") == ETAPModelType.ELECTRICAL
    assert mapper.get_target_model("NonExistentRevitCategory") is None


def test_equipment_classification():
    """Verify all 10 canonical equipment classes classify accurately from name/category."""
    mapper = CategoryMapper()
    cases = [
        ("Main Distribution Transformer TX-1", "Transformers", "Transformer"),
        ("MV Switchgear 13.8kV", "Electrical Equipment", "Switchgear"),
        ("Main Switchboard LV-MSB", "Electrical Equipment", "Switchboard"),
        ("Lighting Panelboard LP-1", "Electrical Panel", "Panelboard"),
        ("Pump MCC-01", "Motor Control Centers", "MotorControlCenter"),
        ("Datacenter PDU-A", "Electrical Equipment", "PowerDistributionUnit"),
        ("Critical UPS-120kVA", "UPS Systems", "UninterruptiblePowerSupply"),
        ("Emergency Generator DG-1", "Generators", "Generator"),
        ("Capacitor Bank CAP-1", "Electrical Equipment", "ElectricalEquipment"),
        ("Switchroom 101", "Rooms", "SpatialElement"),
    ]
    classified = {mapper.classify_equipment_type(name, cat) for name, cat, _ in cases}
    expected = {exp for _, _, exp in cases}
    assert classified == expected
    assert len(expected) == 10


def test_param_transforms():
    """Verify 30+ Revit parameters transform with explicit SI/metric units."""
    mapper = CategoryMapper()
    assert len(PARAMETER_TRANSFORMATIONS) >= 30
    transformed = mapper.transform_for_etap(
        {
            "id": "E-1",
            "name": "TX-1",
            "category": "Transformers",
            "parameters": {
                "Voltage": 13800,
                "Power": 2500000,
                "Current": 104.6,
                "Height": 2400,
                "Width": 1800,
                "Weight": 4200,
                "Frequency": 60,
                "CustomTag": "SUB-01",
            },
        }
    )["parameters"]
    assert transformed["VoltageRating_V"] == 13800
    assert transformed["PowerRating_W"] == 2500000
    assert transformed["CurrentRating_A"] == 104.6
    assert transformed["Height_mm"] == 2400
    assert transformed["Width_mm"] == 1800
    assert transformed["Weight_kg"] == 4200
    assert transformed["Frequency_Hz"] == 60
    assert transformed["revit_CustomTag"] == "SUB-01"


def test_validation():
    """Verify unsupported categories fail closed and missing params flag review cleanly."""
    mapper = CategoryMapper()

    bad_cat = mapper.validate_mapping({"id": "X1", "name": "Foo", "category": "UnknownAlienCat"})
    assert bad_cat["valid"] is False
    assert bad_cat["recommended_action"] == "skip"

    missing_tx = mapper.validate_mapping(
        {
            "id": "TX-GAP",
            "name": "Distribution Transformer TX-1",
            "category": "Transformers",
            "parameters": {"Voltage": 13800},
        }
    )
    assert missing_tx["valid"] is True
    assert missing_tx["recommended_action"] == "flag_for_review"
    assert "PowerRating" in missing_tx["missing_parameters"]


def test_transform_output():
    """Verify transform_for_etap output schema matches AhmedETAP contracts."""
    mapper = CategoryMapper()
    out = mapper.transform_for_etap(
        {
            "id": "PANEL-1",
            "name": "LV Panel LP-1",
            "category": "Electrical Panel",
            "parameters": {"Voltage": 400, "Amperage": 250},
            "location": {"x": 1500.0, "y": 2400.0, "z": 1200.0},
            "level": "Level 0",
            "workset": "Electrical",
        }
    )
    assert out["id"] == "PANEL-1"
    assert out["etap_model_type"] == "electrical"
    assert out["is_electrical"] is True
    assert out["requires_gis"] is False
    assert out["location"] == {"x": 1500.0, "y": 2400.0, "z": 1200.0}
    assert out["priority"] == 1
