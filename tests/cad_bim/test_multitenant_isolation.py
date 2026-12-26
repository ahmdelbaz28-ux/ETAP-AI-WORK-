"""Stage 10 Security — Multi-Tenant Isolation, RBAC, & Pipe ACL Enforcement."""

from __future__ import annotations

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.agent_executor as agent_exec
from api.dependencies import (
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
    CurrentUser,
    get_current_user_from_header,
)
from api.routes import app
from api.session_ownership import Actor
from api.session_ownership import set_auto_approve as _policy_set_auto_approve
from cad_bim.storage_service import CadStorageService
from cad_bim.transport.pairing_manager import PairingManager
from cad_bim.transport.security import PipeCallerPrincipal, PipeSecurityError, validate_pipe_acl


def _user(uid: str, tenant_id: str, role: str = "engineer") -> CurrentUser:
    return CurrentUser(
        user_id=uid,
        username=uid,
        email=f"{uid}@{tenant_id}.example",
        tenant_id=tenant_id,
        role=role,
        is_active=True,
    )


def _headers(user: CurrentUser) -> dict[str, str]:
    token = pyjwt.encode(
        {
            "sub": user.user_id,
            "user_id": user.user_id,
            "username": user.username,
            "email": user.email,
            "tenant_id": user.tenant_id,
            "role": user.role,
        },
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_storage_and_pairing_tokens_strictly_isolated_per_tenant(tmp_path):
    """Artifacts and desktop pairing tokens are strictly partitioned by tenant_id."""
    svc = CadStorageService(base_local_dir=tmp_path)
    key_a, _ = await svc.save_artifact("tenant-alpha", "run-1", "sld.dxf", b"ALPHA_DXF", "application/dxf")
    key_b, _ = await svc.save_artifact("tenant-beta", "run-1", "sld.dxf", b"BETA_DXF", "application/dxf")

    assert key_a.startswith("artifacts/tenant-alpha/")
    assert key_b.startswith("artifacts/tenant-beta/")
    assert key_a != key_b

    pm = PairingManager()
    tok_a = pm.generate_token(tenant_id="tenant-alpha", user_id="u-a", client_software="AutoCAD")
    assert len(pm.list_tokens("tenant-alpha")) >= 1
    beta_tokens = [t.token for t in pm.list_tokens("tenant-beta")]
    assert tok_a.token not in beta_tokens


def test_cross_tenant_study_execution_and_artifacts_denied():
    """Tenant B cannot execute on Tenant A system_data or list Tenant A artifacts."""
    user_b = _user("eng-b", "tenant-beta", "engineer")
    session_id = "sess_iso_beta_01"
    # Bind auto-approval to the acting user via the public API (audit 2026-12:
    # flags are bound to (tenant, owner, session) — bare-sid writes no longer
    # authorise anyone).
    _policy_set_auto_approve(
        session_id,
        Actor(
            user_id=user_b.user_id,
            role=user_b.role,
            is_admin=False,
            tenant_id=user_b.tenant_id or "",
        ),
        True,
    )

    agent_exec.reset_agent_exec_state()
    agent_exec.register_executor("canonical_orchestrator", agent_exec._canonical_orchestrator_executor)
    app.dependency_overrides[get_current_user_from_header] = lambda: user_b
    try:
        with TestClient(app) as client:
            # Canonical Load Flow request carrying Tenant A's system dict -> rejected fail-closed
            plan_resp = client.post(
                "/api/v1/agent-exec/plan",
                json={
                    "session_id": session_id,
                    "tool": "canonical_orchestrator",
                    "requested_tool": "canonical_orchestrator",
                    "args": {
                        "capability_id": "LOAD_FLOW",
                        "goal": "Unauthorized cross-tenant system access",
                        "system": {
                            "tenant_id": "tenant-alpha",
                            "base_mva": 100.0,
                            "buses": [{"id": "B1", "nominal_kv": 11.0}],
                            "lines": [],
                        },
                    },
                    "source": {"kind": "project_data", "ref": "alpha_model"},
                },
                headers=_headers(user_b),
            )
            assert plan_resp.status_code == 200, plan_resp.text
            exec_resp = client.post(
                "/api/v1/agent-exec/execute",
                json={"plan_id": plan_resp.json()["plan_id"]},
                headers={**_headers(user_b), "Idempotency-Key": "idem_cross_tenant_1"},
            )
            # Gateway raises ValueError on cross-tenant access (400/403/500 fail-closed)
            assert exec_resp.status_code >= 400 or exec_resp.json().get("success") is False
    finally:
        agent_exec.reset_agent_exec_state()
        app.dependency_overrides.pop(get_current_user_from_header, None)


def test_named_pipe_acl_rejects_unauthenticated_and_non_admin():
    """Named Pipe ACL validation fails closed for unauthenticated or non-admin callers."""
    with pytest.raises(PipeSecurityError, match="PIPE_ACL_DENIED"):
        validate_pipe_acl(None)

    non_admin = PipeCallerPrincipal(username="guest", sid="S-1-5-32-546", is_admin=False, token_verified=True)
    with pytest.raises(PipeSecurityError, match="PIPE_ACL_DENIED"):
        validate_pipe_acl(non_admin)
