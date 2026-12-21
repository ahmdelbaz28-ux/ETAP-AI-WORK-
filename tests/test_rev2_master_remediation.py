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

    # 1. Missing/uncertified compliance & immutable simplified compliance guard
    from types import SimpleNamespace

    with pytest.raises(ValueError, match="Modification of compliance"):
        calc_res.compliance = None

    uncertified = SimpleNamespace(compliance=None)
    with pytest.raises(ValueError, match="Cannot generate certified Arc Flash label"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=uncertified)

    # 2. Non-compliant simplified result fails closed
    with pytest.raises(ValueError, match="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=calc_res)

    # 3 & 4. Certified result operands must still reject NaN/inf fail-closed
    from fault_analysis.arc_flash_engine import CertifiedArcFlashResult

    cert_nan = object.__new__(CertifiedArcFlashResult)
    cert_nan.voltage_kv = calc_res.voltage_kv
    cert_nan.bolted_fault_current_ka = calc_res.bolted_fault_current_ka
    cert_nan.arc_duration_sec = calc_res.arc_duration_sec
    cert_nan.working_distance_mm = calc_res.working_distance_mm
    cert_nan.arc_flash_boundary_mm = calc_res.arc_flash_boundary_mm
    cert_nan.ppe_level = calc_res.ppe_level
    cert_nan.ppe_description = calc_res.ppe_description
    cert_nan.compliance = "COMPLIANT_IEEE_1584_2018"
    cert_nan.model_type = "certified_ieee_1584_2018"
    cert_nan.provenance_hash = ""
    cert_nan.incident_energy_cal_cm2 = float("nan")
    with pytest.raises(ValueError, match="must be finite"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=cert_nan)

    # 4. Infinite boundary
    cert_nan.incident_energy_cal_cm2 = 5.0
    cert_nan.arc_flash_boundary_mm = float("inf")
    with pytest.raises(ValueError, match="must be finite"):
        ArcFlashLabelSpec.from_calculation_result(equipment_name="Bus-A", result=cert_nan)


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


def test_browser_cua_interceptor_failure_fails_closed():
    """Verify that route interceptor failure aborts execution fail-closed."""
    from agents.browser_cua_executor import BrowserCUAExecutor

    executor = BrowserCUAExecutor(headless=True)
    mock_page = MagicMock()
    mock_page.route.side_effect = RuntimeError("Playwright route interception unsupported")
    mock_browser = MagicMock()
    mock_browser.new_page.return_value = mock_page

    mock_p = MagicMock()
    mock_p.chromium.launch.return_value = mock_browser

    mock_sync_pw = MagicMock()
    mock_sync_pw.return_value.__enter__.return_value = mock_p

    with patch("agents.browser_cua_executor._import_playwright", return_value=(mock_sync_pw, None)):
        res = executor.execute_loop(objective="Test safety failure")
        assert res.success is False
        assert "route interceptor installation failed" in res.aborted_reason
        mock_browser.close.assert_called_once()


def test_tenant_admin_cannot_set_platform_byok_key():
    """Verify that tenant admins cannot set platform-wide API keys, and non-admins cannot configure keys."""
    from fastapi import FastAPI

    from api.dependencies import CurrentUser, get_api_key, get_current_user_from_header
    from api.settings import router as settings_router

    test_app = FastAPI()
    test_app.include_router(settings_router)
    test_app.dependency_overrides[get_api_key] = lambda: "valid-key"

    # 1. Non-admin user (engineer) cannot set API keys (HTTP 403)
    engineer_user = CurrentUser(
        user_id="user_eng_1",
        username="engineer1",
        email="eng@tenant.com",
        role="engineer",
        tenant_id="tenant-cust-001",
    )
    test_app.dependency_overrides[get_current_user_from_header] = lambda: engineer_user
    client = TestClient(test_app)

    res = client.post(
        "/api/v1/settings/keys/openai",
        json={"api_key": "sk-12345678", "is_platform": False},
    )
    assert res.status_code == 403
    assert "Only tenant administrators can configure API keys" in res.json()["detail"]

    # 2. Tenant admin cannot set is_platform=True (HTTP 403)
    admin_user = CurrentUser(
        user_id="user_admin_1",
        username="admin1",
        email="admin@tenant.com",
        role="admin",
        tenant_id="tenant-cust-001",
    )
    test_app.dependency_overrides[get_current_user_from_header] = lambda: admin_user

    res_platform = client.post(
        "/api/v1/settings/keys/openai",
        json={"api_key": "sk-12345678", "is_platform": True},
    )
    assert res_platform.status_code == 403
    assert "cannot configure platform-wide keys" in res_platform.json()["detail"]


def test_safety_and_siem_endpoints_require_safety_roles():
    """Safety and SIEM endpoints must enforce explicit human safety roles (admin, auditor, safety_officer)."""
    from fastapi import FastAPI

    from api.agents import router as agents_router
    from api.dependencies import CurrentUser, get_current_user_from_header

    test_app = FastAPI()
    test_app.include_router(agents_router)

    # 1. Viewer is blocked (HTTP 403) from safety audit and SIEM endpoints
    viewer_user = CurrentUser(
        user_id="user_v",
        username="viewer1",
        email="viewer@test.com",
        role="viewer",
        tenant_id="tenant-123",
    )
    test_app.dependency_overrides[get_current_user_from_header] = lambda: viewer_user
    client = TestClient(test_app)

    res_audit = client.get("/api/v1/agents/etap-gui/safety/audit/verify")
    assert res_audit.status_code == 403

    res_siem = client.get("/api/v1/agents/etap-gui/siem/health")
    assert res_siem.status_code == 403

    # 2. Safety role (safety_officer) is permitted (HTTP 200)
    safety_user = CurrentUser(
        user_id="user_s",
        username="safety1",
        email="safety@test.com",
        role="safety_officer",
        tenant_id="tenant-123",
    )
    test_app.dependency_overrides[get_current_user_from_header] = lambda: safety_user

    res_safety_ok = client.get("/api/v1/agents/etap-gui/safety/health")
    assert res_safety_ok.status_code == 200

    res_siem_ok = client.get("/api/v1/agents/etap-gui/siem/health")
    assert res_siem_ok.status_code == 200


def test_llm_proxy_environment_fails_closed():
    """Verify that ui/api/llm-proxy.js fails closed when environment is missing or unknown."""
    import json
    import subprocess
    from pathlib import Path

    proxy_js = Path(__file__).resolve().parent.parent / "ui" / "api" / "llm-proxy.js"
    assert proxy_js.exists()

    js_path_literal = json.dumps(str(proxy_js))
    script = f"""
    import fs from 'fs';
    const code = fs.readFileSync({js_path_literal}, 'utf8');
    const fnCode = code.match(/const VALID_ENVIRONMENTS[\\s\\S]*?return rawEnv !== "development"[\\s\\S]*?\\n\\}}/)[0];
    const testFn = new Function('process', fnCode + '; return isProductionEnv;');

    const isProdMissing = testFn({{ env: {{}} }})();
    if (isProdMissing !== true) throw new Error('Missing env must be true');

    const isProdUnknown = testFn({{ env: {{ NODE_ENV: 'custom_staging_unknown' }} }})();
    if (isProdUnknown !== true) throw new Error('Unknown env must be true');

    const isProdDev = testFn({{ env: {{ NODE_ENV: 'development' }} }})();
    if (isProdDev !== false) throw new Error('Development env must be false');
    console.log('OK');
    """

    res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "OK" in res.stdout
