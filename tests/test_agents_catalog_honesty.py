"""W-08 — Agents catalog truth & live feature-flag derivation tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

import api.feature_flags as feature_flags_mod
from api.routes import app
from api.shared_handlers import AGENT_COUNT, AGENTS, get_agents_catalog


def test_agents_catalog_count_and_pilot_gated_entries() -> None:
    """Public AGENTS catalog keeps 25 entries and marks gated capabilities as pilot-gated."""
    assert len(AGENTS) == 25
    assert AGENT_COUNT == 25

    catalog = get_agents_catalog()
    assert len(catalog) == 25

    by_id = {entry["id"]: entry for entry in catalog}
    assert by_id["etap-gui-agent"]["status"] == "pilot-gated"
    assert by_id["scada-agent"]["status"] == "pilot-gated"
    assert by_id["digital-twin-agent"]["status"] == "pilot-gated"
    opf_key = "optimal_power_flow" if "optimal_power_flow" in by_id else "opf-agent"
    # GA Phase 2 promoted optimal_power_flow (enabled=True/rollout=100); the catalog
    # must honestly reflect that as "active" (same mechanism asserted two tests below).
    assert by_id[opf_key]["status"] == "active"
    assert by_id["cable-sizing-agent"]["status"] == "active"
    assert by_id["harmonic-agent"]["status"] == "active"
    assert by_id["motorstarting-agent"]["status"] == "active"


def test_agents_catalog_reflects_promoted_db_snapshot_and_never_ungates_pilot() -> None:
    """Promoted GA flags turn active dynamically while GATED_CAPABILITY_KEYS stay pilot-gated."""
    prev_init = feature_flags_mod._FLAGS_INITIALIZED_FROM_DB
    prev_snapshot = {k: dict(v) for k, v in feature_flags_mod._RUNTIME_FLAGS_SNAPSHOT.items()}
    try:
        feature_flags_mod._FLAGS_INITIALIZED_FROM_DB = True
        feature_flags_mod._RUNTIME_FLAGS_SNAPSHOT["earth_grid"] = {
            "enabled": True,
            "status": "ga",
        }
        # Even if DB snapshot had enabled=True for a gated capability, GATED_CAPABILITY_KEYS blocks it
        feature_flags_mod._RUNTIME_FLAGS_SNAPSHOT["etap_gui"] = {
            "enabled": True,
            "status": "ga",
        }

        catalog = {a["id"]: a for a in get_agents_catalog()}
        assert catalog["earth-grid-agent"]["status"] == "active"
        assert catalog["etap-gui-agent"]["status"] == "pilot-gated"
        assert catalog["scada-agent"]["status"] == "pilot-gated"
        assert catalog["digital-twin-agent"]["status"] == "pilot-gated"
    finally:
        feature_flags_mod._FLAGS_INITIALIZED_FROM_DB = prev_init
        feature_flags_mod._RUNTIME_FLAGS_SNAPSHOT.clear()
        feature_flags_mod._RUNTIME_FLAGS_SNAPSHOT.update(prev_snapshot)


def test_agents_rest_endpoints_reflect_honest_pilot_gated_status() -> None:
    """GET /api/v1/agents and GET /api/v1/agents/{id} expose truthful catalog statuses."""
    with TestClient(app) as client:
        res_all = client.get("/api/v1/agents")
        assert res_all.status_code == 200
        body = res_all.json()
        assert body["count"] == 25
        by_id = {item["id"]: item for item in body["agents"]}
        assert by_id["etap-gui-agent"]["status"] == "pilot-gated"
        assert by_id["scada-agent"]["status"] == "pilot-gated"
        assert by_id["digital-twin-agent"]["status"] == "pilot-gated"

        res_gui = client.get("/api/v1/agents/etap-gui-agent")
        assert res_gui.status_code == 200
        assert res_gui.json()["agent"]["status"] == "pilot-gated"
