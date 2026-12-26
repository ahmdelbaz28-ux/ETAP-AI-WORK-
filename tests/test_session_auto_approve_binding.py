"""
Regression tests for the security audit 2026-12 HIGH finding:

    "Session ownership auto-approve flag keyed by bare session_id — all
    consumers (agents.py, approvals.py, agent_executor.py) trust session_id
    from the request body, so any engineer can bypass human approval,
    including the two-person rule for destructive actions.

    Chain: GET /chat/runs/current returns the latest run for the whole
    tenant (no user scoping) and leaks the victim's session_id -> engineer
    flips auto-approve -> destructive CUA actions execute with zero human
    approval."

Fix: flags are bound to (tenant, owner, session) at set time; reads fail
closed without matching caller context; /chat/runs/current is user-scoped.
"""

from __future__ import annotations

import pytest

from api.session_ownership import (
    Actor,
    OwnershipDenied,
    is_auto_approve,
    reset_session_ownership,
    set_auto_approve,
)


@pytest.fixture(autouse=True)
def _clean_state():
    reset_session_ownership()
    yield
    reset_session_ownership()


def _engineer(uid: str, tid: str = "tenant-a") -> Actor:
    return Actor(user_id=uid, role="engineer", is_admin=False, tenant_id=tid)


def test_flag_is_bound_to_owner_and_honoured_for_same_owner():
    set_auto_approve("sess-x", _engineer("alice"), True)
    assert is_auto_approve("sess-x", tenant_id="tenant-a", user_id="alice") is True


def test_other_user_cannot_read_the_flag_fail_closed():
    set_auto_approve("sess-x", _engineer("alice"), True)
    # Bob in the same tenant knows the session id — must NOT inherit approval
    assert is_auto_approve("sess-x", tenant_id="tenant-a", user_id="bob") is False
    # Bob in another tenant likewise
    assert is_auto_approve("sess-x", tenant_id="tenant-b", user_id="bob") is False


def test_bare_session_id_read_fails_closed():
    set_auto_approve("sess-x", _engineer("alice"), True)
    # Legacy consumers that pass only the session id must get False
    assert is_auto_approve("sess-x") is False


def test_no_flag_at_all_fails_closed():
    assert is_auto_approve("sess-unknown") is False
    assert is_auto_approve("sess-unknown", tenant_id="tenant-a", user_id="alice") is False


def test_cross_tenant_owner_cannot_read_flag():
    set_auto_approve("sess-x", _engineer("alice", "tenant-a"), True)
    # Same user id but a different tenant scope does not match
    assert is_auto_approve("sess-x", tenant_id="tenant-b", user_id="alice") is False


def test_second_user_cannot_flip_someone_elses_session():
    set_auto_approve("sess-victim", _engineer("alice"), True)
    # Bob tries to flip the victim session (he is not the owner)
    with pytest.raises(OwnershipDenied) as exc:
        set_auto_approve("sess-victim", _engineer("bob"), True)
    assert exc.value.code == "FORBIDDEN"
    # And the flag still reads True only for Alice
    assert is_auto_approve("sess-victim", tenant_id="tenant-a", user_id="alice") is True
    assert is_auto_approve("sess-victim", tenant_id="tenant-a", user_id="bob") is False


def test_service_path_requires_tenant_scope():
    set_auto_approve("sess-x", _engineer("alice", "tenant-a"), True)
    # CUA executor (service principal) within the right tenant may honour it
    assert is_auto_approve("sess-x", tenant_id="tenant-a") is True
    # Wrong tenant — fail closed
    assert is_auto_approve("sess-x", tenant_id="tenant-b") is False


def test_admin_override_binds_to_known_owner():
    # Alice owns the session
    set_auto_approve("sess-x", _engineer("alice"), True)
    admin = Actor(user_id="root", role="admin", is_admin=True, tenant_id="tenant-a")
    set_auto_approve("sess-x", admin, False)
    assert is_auto_approve("sess-x", tenant_id="tenant-a", user_id="alice") is False
    assert is_auto_approve("sess-x", tenant_id="tenant-a", user_id="bob") is False
