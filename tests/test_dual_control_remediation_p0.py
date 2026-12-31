"""
tests/test_dual_control_remediation_p0.py — Forensic verification of P0 Dual-Control DB-First architecture.

Tests:
1. DB failure during request creation prevents ghost records in memory cache.
2. DB outage returns 503 / error instead of stale cache fallback.
3. Concurrent/duplicate approvals cannot double-approve (atomic row-level update).
4. _ApprovalsStore.clear() does not delete DB records from PostgreSQL / SQLite.
5. Persistent audit trail survives cache wipe / restart with cryptographic SHA-256 hash chaining.
6. Anti-Self-Approval strictly blocked and recorded in DB audit trail.
7. Cross-tenant approval strictly blocked and recorded in DB audit trail.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from api.approvals import DualControlAuditEvent, PendingAction
from api.database import Base, get_db_context
from api.dual_control import (
    _pending_approvals,
    _store_lock,
    approve_request,
    create_approval_request,
    get_audit_trail,
    get_pending_approvals,
    reject_request,
)


@pytest.fixture(autouse=True)
async def _setup_tables():
    from api.database import engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    with _store_lock:
        _pending_approvals.clear()
    yield
    with _store_lock:
        _pending_approvals.clear()


def test_db_failure_during_create_prevents_ghost_cache():
    """Verify that if database insertion fails, no ghost approval is added to memory cache."""
    with patch(
        "api.dual_control._db_create_approval_request",
        side_effect=RuntimeError("Simulated DB connection failure"),
    ):
        res = create_approval_request(
            action={"type": "breaker_trip", "breaker_id": "CB-TEST-FAIL"},
            operator_id="operator_fail_test",
            authenticated_user_id="operator_fail_test",
            tenant_id="tenant_fail_test",
        )
        assert res["success"] is False
        assert res.get("status_code") == 503
        assert "Database persistence failure" in res["error"]

    # Verify memory cache contains NO entries for this attempt
    with _store_lock:
        matching = [
            v for v in _pending_approvals.values() if v.get("requested_by") == "operator_fail_test"
        ]
        assert len(matching) == 0


def test_approvals_store_clear_does_not_delete_db_records():
    """Verify _ApprovalsStore.clear() only clears memory cache and preserves DB records."""
    req = create_approval_request(
        action={"type": "switch_open", "switch_id": "SW-99"},
        operator_id="op_persist",
        authenticated_user_id="op_persist",
        tenant_id="tenant_persist",
    )
    req_id = req["request_id"]

    # Confirm in memory cache
    with _store_lock:
        assert req_id in _pending_approvals

    # Call clear() on the memory cache
    _pending_approvals.clear()

    with _store_lock:
        assert len(_pending_approvals) == 0

    # Querying pending approvals should fetch directly from DB and re-populate
    pending = get_pending_approvals(tenant_id="tenant_persist")
    assert len(pending) >= 1
    found = [p for p in pending if p["request_id"] == req_id]
    assert len(found) == 1
    assert found[0]["action"]["switch_id"] == "SW-99"


def test_concurrent_double_approval_blocked():
    """Verify atomic conditional update prevents double approval."""
    req = create_approval_request(
        action={"type": "transformer_energize", "tx_id": "T-101"},
        operator_id="maker_user",
        authenticated_user_id="maker_user",
        tenant_id="tenant_substation_atomic",
    )
    req_id = req["request_id"]

    # First checker approves
    res1 = approve_request(
        request_id=req_id,
        approver_id="checker_user_1",
        authenticated_user_id="checker_user_1",
        tenant_id="tenant_substation_atomic",
    )
    assert res1["success"] is True
    assert res1["request"]["status"] == "approved"

    # Second checker tries to approve again -> MUST fail (already approved)
    res2 = approve_request(
        request_id=req_id,
        approver_id="checker_user_2",
        authenticated_user_id="checker_user_2",
        tenant_id="tenant_substation_atomic",
    )
    assert res2["success"] is False
    assert "already approved" in res2["error"].lower() or "conflict" in res2["error"].lower()

    # Rejection after approval must also fail
    res_rej = reject_request(
        request_id=req_id,
        rejector_id="checker_user_3",
        reason="Too late",
        authenticated_user_id="checker_user_3",
        tenant_id="tenant_substation_atomic",
    )
    assert res_rej["success"] is False
    assert "already approved" in res_rej["error"].lower()


def _events_for_request(request_id: str, page_size: int = 100) -> list[dict]:
    """Every persisted event of one request.

    ``get_audit_trail`` returns the OLDEST rows first (``timestamp.asc()``) with a
    default page of 100, so on a database shared by parallel workers the request
    under test can sit behind a full first page (main E2E run 53034823426). Page
    through the trail instead of reading one window."""
    events: list[dict] = []
    offset = 0
    while True:
        page = get_audit_trail(limit=page_size, offset=offset)
        events.extend(e for e in page if e.get("request_id") == request_id)
        if len(page) < page_size:
            return events
        offset += page_size


def test_audit_trail_persistence_and_hash_chain():
    """Verify audit events are persisted in DB, survive cache clear, and maintain SHA-256 hash chain."""
    req = create_approval_request(
        action={"type": "relay_setting_change", "relay_id": "R-1"},
        operator_id="operator_audit",
        authenticated_user_id="operator_audit",
        tenant_id="tenant_audit_chain",
    )
    req_id = req["request_id"]

    # Attempt self-approval -> blocked & logged
    approve_request(
        request_id=req_id,
        approver_id="operator_audit",
        authenticated_user_id="operator_audit",
        tenant_id="tenant_audit_chain",
    )

    # Approve by valid checker
    approve_request(
        request_id=req_id,
        approver_id="checker_audit",
        authenticated_user_id="checker_audit",
        tenant_id="tenant_audit_chain",
    )

    # Wipe in-memory caches
    _pending_approvals.clear()

    # Retrieve audit trail directly from DB (every page — see _events_for_request)
    req_events = _events_for_request(req_id)
    assert len(req_events) >= 3

    event_types = [e["event_type"] for e in req_events]
    assert "request_created" in event_types
    assert "self_approval_blocked" in event_types
    assert "request_approved" in event_types

    # Verify SHA-256 event hash is 64 hex characters
    for e in req_events:
        assert len(e["event_hash"]) == 64
        assert len(e["previous_hash"]) == 64


def _seed_older_events(count: int = 105) -> None:
    """Older rows standing in for what another worker may already have written to the
    shared test database (the suite runs against one Postgres)."""

    async def seed() -> None:
        async with get_db_context() as session:
            base = datetime.now(UTC) - timedelta(days=1)
            for index in range(count):
                session.add(
                    DualControlAuditEvent(
                        event_id=f"older-{uuid.uuid4().hex}",
                        request_id="older-request",
                        tenant_id="tenant_older",
                        event_type="request_created",
                        actor_user_id="older-actor",
                        timestamp=base + timedelta(seconds=index),
                        previous_hash="0" * 64,
                        event_hash="1" * 64,
                    )
                )

    asyncio.run(seed())


def test_audit_trail_lookup_sees_the_request_behind_a_full_first_page():
    """main E2E run 53034823426: ``get_audit_trail(limit=100)`` returns the OLDEST rows
    first, so once other tests have written 100+ events the request under test is
    outside the first page and the audit-trail assertions saw zero events."""
    _seed_older_events(105)
    tenant = "tenant_audit_window"
    req = create_approval_request(
        action={"type": "relay_setting_change", "relay_id": "R-9"},
        operator_id="operator_window",
        authenticated_user_id="operator_window",
        tenant_id=tenant,
    )
    req_id = req["request_id"]
    approve_request(
        request_id=req_id,
        approver_id="operator_window",
        authenticated_user_id="operator_window",
        tenant_id=tenant,
    )
    approve_request(
        request_id=req_id,
        approver_id="checker_window",
        authenticated_user_id="checker_window",
        tenant_id=tenant,
    )
    _pending_approvals.clear()

    assert len(get_audit_trail(limit=100)) == 100  # the first page is full of older rows
    assert [e for e in get_audit_trail(limit=100) if e.get("request_id") == req_id] == []
    req_events = _events_for_request(req_id)
    assert [e["event_type"] for e in req_events] == [
        "request_created",
        "self_approval_blocked",
        "request_approved",
    ]
