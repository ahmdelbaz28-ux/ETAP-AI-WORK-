"""tests/cad_bim/test_electrical_extractor.py — Stage 7 Electrical Asset Extractor Suite."""

from __future__ import annotations

from cad_bim.revit import ElectricalAssetDTO, RevitElectricalExtractor, RevitElementDTO


def test_extraction():
    """Verify ElectricalAssetDTO extraction, deterministic IDs, and honest data_gaps."""
    extractor = RevitElectricalExtractor()
    elements = [
        RevitElementDTO(
            id="EL-TX-01",
            name="Power Transformer T1",
            category="Transformers",
            parameters={
                "Primary Voltage": 13800,
                "KW": 2000,
                "Amps": 83.7,
                "Manufacturer": "ABB",
                "Model": "Resibloc-2MVA",
                "Connections": ["MV-SWGR-1", "LV-MDB-1"],
            },
            location={"x": 2000.0, "y": 4000.0, "z": 0.0},
        ),
        RevitElementDTO(
            id="EL-GAP-02",
            name="Generator G-Incomplete",
            category="Generators",
            parameters={},
        ),
        RevitElementDTO(
            id="NON-ELEC-01",
            name="Exterior Wall",
            category="Walls",
            parameters={"Height": 4000},
        ),
    ]

    assets = extractor.extract_batch(elements)
    assert len(assets) == 2  # Wall excluded cleanly
    tx, gen = assets
    assert isinstance(tx, ElectricalAssetDTO)
    assert tx.asset_type == "Transformer"
    assert tx.voltage_rating_v == 13800.0
    assert tx.power_rating_w == 2_000_000.0
    assert tx.current_rating_a == 83.7
    assert tx.connections == ["MV-SWGR-1", "LV-MDB-1"]
    assert tx.ahmedetap_element_id == "AHMEDETAP_TRANSFORMER_EL_TX_01"
    assert tx.data_gaps == []

    # Missing generator ratings reported transparently — zero fabricated 1500kVA/400V values
    assert gen.voltage_rating_v is None
    assert gen.power_rating_w is None
    assert "EL-GAP-02:INSUFFICIENT_DATA:VoltageRating_V" in gen.data_gaps
    assert "EL-GAP-02:INSUFFICIENT_DATA:PowerRating_W" in gen.data_gaps
