"""tests/test_service_key_tenant_and_registration.py — P1-I / P1-J contracts.

Launch remediation (verified defects):
* P1-I: the single shared ENGINEERING_SERVICE_API_KEY granted full API access
  with NO tenant identity (hf-space/app.py + api/shared_handlers.verify_api_key).
* P1-J: public registration assigned the SHARED default tenant — every unscoped
  user's data was mutually visible through the ``tenant_id or _DEFAULT_TENANT_ID``
  fallbacks.

Contracts verified here (code-level, no live DB):
* STRICT mode (default): a matched shared key WITHOUT SERVICE_KEY_TENANT_ID is
  refused (503) — misconfiguration is loud, never silently privileged.
* STRICT mode WITH binding: verify passes and resolve_trusted_identity resolves
  the service principal to the CONFIGURED tenant.
* LEGACY_SHARED_KEY_MODE=true: old behavior preserved (hash-derived tenant) with
  a loud warning.
* Registration: two public signups get DISTINCT dedicated tenants (no shared
  default), invited flow unchanged.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import api.shared_handlers as sh
from api.shared_handlers import resolve_trusted_identity

KEY = "test-shared-service-key-material-p1i"


def _fake_request(path: str = "/api/v1/studies/run", api_key: str = KEY) -> SimpleNamespace:
    return SimpleNamespace(
        url=SimpleNamespace(path=path),
        headers={"x-api-key": api_key},
        method="POST",
        client=SimpleNamespace(host="127.0.0.1"),
    )


@pytest.fixture(autouse=True)
def _clean_binding_state(monkeypatch):
    monkeypatch.delenv("SERVICE_KEY_TENANT_ID", raising=False)
    monkeypatch.delenv("LEGACY_SHARED_KEY_MODE", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_API_KEY", raising=False)
    monkeypatch.delenv("HF_API_KEY", raising=False)
    sh._SERVICE_KEY_TENANT_BINDING.clear()
    yield
    sh._SERVICE_KEY_TENANT_BINDING.clear()


def test_strict_mode_refuses_unbound_shared_key():
    """Default (STRICT): shared key matches but no SERVICE_KEY_TENANT_ID → 503."""
    import os

    os.environ["ENGINEERING_SERVICE_API_KEY"] = KEY
    with pytest.raises(HTTPException) as exc:
        sh.verify_api_key(_fake_request(), env_var="ENGINEERING_SERVICE_API_KEY")
    assert exc.value.status_code == 503
    assert "SERVICE_KEY_TENANT_ID" in exc.value.detail


def test_strict_mode_with_binding_resolves_configured_tenant():
    import os

    os.environ["ENGINEERING_SERVICE_API_KEY"] = KEY
    os.environ["SERVICE_KEY_TENANT_ID"] = "tenant_service_ops_01"
    # Must NOT raise now
    sh.verify_api_key(_fake_request(), env_var="ENGINEERING_SERVICE_API_KEY")
    eff_user, eff_tenant, eff_role = resolve_trusted_identity(user=None, api_key=KEY)
    assert eff_tenant == "tenant_service_ops_01"
    assert eff_role == "service_principal"
    assert eff_user.startswith("service_principal:")


def test_legacy_mode_preserves_old_behavior_with_loud_path():
    import os

    os.environ["ENGINEERING_SERVICE_API_KEY"] = KEY
    os.environ["LEGACY_SHARED_KEY_MODE"] = "true"
    sh.verify_api_key(_fake_request(), env_var="ENGINEERING_SERVICE_API_KEY")
    eff_user, eff_tenant, _role = resolve_trusted_identity(user=None, api_key=KEY)
    # Hash-derived service tenant (pre-remediation behavior)
    assert eff_tenant.startswith("service_tenant_")


def test_binding_never_applies_to_wrong_key():
    import os

    os.environ["ENGINEERING_SERVICE_API_KEY"] = KEY
    os.environ["SERVICE_KEY_TENANT_ID"] = "tenant_service_ops_01"
    sh.verify_api_key(_fake_request(), env_var="ENGINEERING_SERVICE_API_KEY")
    other_key = KEY + "-different"
    _u, eff_tenant, _r = resolve_trusted_identity(user=None, api_key=other_key)
    assert eff_tenant.startswith("service_tenant_")  # NOT the bound tenant


def test_registration_public_signups_get_distinct_tenants(monkeypatch):
    """P1-J: two public registrations must land in DISTINCT dedicated tenants."""
    from api.auth import _DEFAULT_TENANT_ID

    src = Path("api/auth.py").read_text()
    # The public-signup branch must no longer assign the shared default tenant.
    assert 'assigned_tenant_id = f"t_{uuid.uuid4().hex}"' in src, (
        "public registration must assign a dedicated per-user tenant (P1-J)"
    )
    # And the shared default must not be ASSIGNED in that branch anymore
    # (comments mentioning it are fine — the defect was the assignment).
    branch = src.split("# Public registration allowed in non-invite mode")[1].split("    # Determine initial account_status")[0]
    assert "assigned_tenant_id = _DEFAULT_TENANT_ID" not in branch, (
        "public registration still assigns the shared default tenant (P1-J defect)"
    )


def test_migration_031_contract_quarantines_default_tenant_rows():
    repo = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "m031", repo / "migrations" / "versions" / "031_quarantine_default_tenant_rows.py"
    )
    m031 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m031)
    assert m031.down_revision == "030_force_rls_tenant_tables"
    # Quarantine tenant is explicit and NOT the shared default.
    assert m031._QUARANTINE_TENANT_ID != m031._DEFAULT_TENANT_ID
    # Users are re-assigned per-user (owner-preserving), not quarantined blindly.
    assert "tenant_' || id" in m031.__doc__ or "tenant_' || id" in Path(
        repo / "migrations" / "versions" / "031_quarantine_default_tenant_rows.py"
    ).read_text()
    # Downgrade is the EXACT inverse (rollback contract: CI runs
    # `alembic downgrade -1`) — matches only 031's own move signature.
    dsrc = (repo / "migrations" / "versions" / "031_quarantine_default_tenant_rows.py").read_text()
    assert "WHERE tenant_id = 't_' || replace(id::text, '-', '')" in dsrc  # users: self-signature only
    assert "WHERE tenant_id = 't_' || replace(created_by::text, '-', '')" in dsrc  # creator-preserving
    assert "intentionally unsupported" not in dsrc  # must not refuse (CI rollback test)


def test_projects_fallback_documented_not_removed():
    """The historical fallback remains ONLY as a pre-migration defense — the fix
    lives at registration + quarantine (directive's chosen architecture)."""
    src = Path("api/projects.py").read_text()
    assert "_DEFAULT_TENANT_ID" in src  # defense-in-depth retained
    # Registration no longer FEEDS the fallback with new users (P1-J above).
