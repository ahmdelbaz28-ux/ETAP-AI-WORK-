"""
tests/test_rev2_master_remediation.py — Comprehensive tests for REV 2.0 master remediations.
"""

import math
import os
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.session_stream import consume_ws_ticket, issue_ws_ticket, reset_ws_tickets
from fault_analysis.arc_flash_engine import ArcFlashEngine, ArcFlashResult
from fault_analysis.arc_flash_labels import ArcFlashLabelSpec
from services.api_key_store import api_key_store


def test_api_key_store_forbids_custom_base_url_on_standard_providers(tmp_path, monkeypatch):
    """Standard providers (openai, anthropic, gemini) must not accept custom base_url."""
    from services.api_key_store import APIKeyStore

    store = APIKeyStore(db_path=str(tmp_path / "test_keys.db"))

    # Attempting to set custom base_url on standard openai provider must fail
    with pytest.raises(ValueError, match="standard provider and does not accept a custom base_url"):
        store.set_key("openai", "sk-test12345678", base_url="https://attacker.com/v1")


def test_api_key_store_allows_custom_base_url_on_custom_endpoint_providers(tmp_path, monkeypatch):
    """Custom endpoint providers (e.g. openai-compatible) require and accept custom base_url."""
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", "test-secret-key-for-unit-tests-32chars")
    from services.api_key_store import APIKeyStore

    store = APIKeyStore(db_path=str(tmp_path / "test_keys.db"))

    # Custom endpoint provider accepts valid public base_url
    res = store.set_key(
        "openai-compatible", "sk-custom12345", base_url="https://api.together.xyz/v1"
    )
    assert res is True
    cfg = store.get_key("openai-compatible")
    assert cfg is not None
    assert cfg.base_url == "https://api.together.xyz/v1"


def test_arc_flash_labels_reject_nan_and_missing_compliance():
    """ArcFlashLabelSpec must reject NaN, non-finite operands, and missing/non-compliant metadata."""
    engine = ArcFlashEngine()
    calc_res = engine.calculate(
        voltage_kv=0.48,
        bolted_fault_current_ka=20.0,
        arc_duration_sec=0.1,
        working_distance_mm=457.0,
        arc_gap_mm=25.0,
    )
    calc_res.ppe_level = "1"
    calc_res.ppe_description = "4 cal/cm²"

    # 1. Missing compliance
    calc_res.compliance = None
    with pytest.raises(ValueError, match="missing compliance metadata"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=calc_res)

    # 2. Non-compliant simplified
    calc_res.compliance = "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
    with pytest.raises(ValueError, match="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=calc_res)

    # 3. NaN incident energy
    calc_res.compliance = "COMPLIANT_IEEE_1584_2018"
    calc_res.incident_energy_cal_cm2 = float("nan")
    with pytest.raises(ValueError, match="must be finite"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=calc_res)

    # 4. Infinite boundary
    calc_res.incident_energy_cal_cm2 = 5.0
    calc_res.arc_flash_boundary_mm = float("inf")
    with pytest.raises(ValueError, match="must be finite"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=calc_res)


def test_ws_ticket_preserves_role_and_tenant_id():
    """WebSocket tickets must round-trip role and tenant_id claims securely."""
    reset_ws_tickets()
    issued = issue_ws_ticket(
        session_id="session_123",
        user_id="user_abc",
        ttl_seconds=60,
        role="engineer",
        tenant_id="tenant_xyz",
    )
    ticket_str = issued["ticket"]
    assert ticket_str

    consumed = consume_ws_ticket(ticket_str, "session_123")
    assert consumed is not None
    assert consumed["session_id"] == "session_123"
    assert consumed["user_id"] == "user_abc"
    assert consumed["role"] == "engineer"
    assert consumed["tenant_id"] == "tenant_xyz"

    # Single-use: consuming again must return None
    consumed_again = consume_ws_ticket(ticket_str, "session_123")
    assert consumed_again is None


def test_abac_viewer_read_policy_actions_restricted():
    """Viewer role in ABAC must only be granted read/view actions."""
    from security.abac import create_default_etap_abac_engine

    engine = create_default_etap_abac_engine()
    subject = {"id": "u1", "role": "viewer", "tenant_id": "t1"}
    resource = {"id": "r1", "type": "study", "tenant_id": "t1"}
    env = {"client_ip": "198.51.100.1"}

    # Read action allowed
    assert (
        engine.evaluate(subject=subject, action="read", resource=resource, environment=env) is True
    )

    # Delete action NOT allowed for viewer
    assert (
        engine.evaluate(subject=subject, action="delete", resource=resource, environment=env)
        is False
    )


def test_cua_url_validation_rejects_ssrf():
    """CUA URL validator must reject loopback, link-local, and private addresses."""
    import importlib.util
    from pathlib import Path

    app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location("hf_space_app", str(app_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _validate_cua_url = mod._validate_cua_url

    # Loopback
    res = _validate_cua_url("http://127.0.0.1:8080/dashboard")
    assert res is not None
    assert res.status_code == 400

    # Cloud metadata
    res = _validate_cua_url("http://169.254.169.254/latest/meta-data")
    assert res is not None
    assert res.status_code == 400

    # Private IP
    res = _validate_cua_url("http://10.0.0.5:3000")
    assert res is not None
    assert res.status_code == 400
