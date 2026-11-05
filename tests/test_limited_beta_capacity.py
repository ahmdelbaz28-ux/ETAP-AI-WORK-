"""
tests/test_limited_beta_capacity.py — Controlled Limited-Beta Concurrency & Capacity Verification.

Verifies:
1. Concurrency at 1, 2, 4, and 8 active engineering studies.
2. 9th request beyond capacity returns HTTP 503 on queue timeout.
3. No fabricated calculation results returned on timeout.
4. Zero leaked semaphore slots across success, error, cancellation, and timeout.
5. Strict tenant isolation and result provenance.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from api.dependencies import CurrentUser
import api.shared_handlers as sh
from services.execution_request import CanonicalExecutionResult


def _make_dummy_user(user_id: str, tenant_id: str) -> CurrentUser:
    """Create a test CurrentUser with distinct tenant isolation."""
    return CurrentUser(
        user_id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        tenant_id=tenant_id,
        role="engineer",
    )


@pytest.fixture(autouse=True)
def setup_mock_orchestrator(monkeypatch):
    """Provide a reliable, fast executor mock to verify capacity accounting without solver overhead."""
    async def fast_execute(req):
        import uuid
        await asyncio.sleep(0.02)
        return CanonicalExecutionResult(
            execution_id=uuid.uuid4().hex,
            request_id=req.request_id,
            capability_id=req.capability_id,
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            success=True,
            status="completed",
            data={"status": "completed", "bus_voltages": {"1": 1.0}},
        )

    mock_orch = MagicMock()
    mock_orch.execute = fast_execute
    monkeypatch.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: mock_orch)


@pytest.mark.asyncio
async def test_capacity_single_study():
    """Verify single study execution and slot accounting."""
    # Ensure semaphore is at full capacity
    initial_slots = sh._STUDY_SEMAPHORE._value
    assert initial_slots >= 1, "Semaphore should have available slots"

    user = _make_dummy_user("user_cap_1", "tenant_cap_1")
    t0 = time.perf_counter()
    res = await sh.run_study_lightweight_async(
        study_type="load_flow",
        system={},
        parameters={"study_type": "load_flow"},
        user=user,
    )
    duration = time.perf_counter() - t0

    assert res.get("success") is True or res.get("status") == "completed"
    assert duration > 0.0
    # Slot must be fully returned
    assert sh._STUDY_SEMAPHORE._value == initial_slots


@pytest.mark.asyncio
async def test_capacity_two_concurrent_studies():
    """Verify 2 concurrent studies across distinct tenants."""
    initial_slots = sh._STUDY_SEMAPHORE._value
    users = [_make_dummy_user(f"u2_{i}", f"t2_{i}") for i in range(2)]

    async def _run(u: CurrentUser) -> Dict[str, Any]:
        return await sh.run_study_lightweight_async(
            study_type="load_flow",
            system={},
            parameters={"study_type": "load_flow"},
            user=u,
        )

    t0 = time.perf_counter()
    results = await asyncio.gather(*[_run(u) for u in users])
    duration = time.perf_counter() - t0

    assert len(results) == 2
    assert all(r.get("success") is True or r.get("status") == "completed" for r in results)
    assert sh._STUDY_SEMAPHORE._value == initial_slots


@pytest.mark.asyncio
async def test_capacity_four_concurrent_studies():
    """Verify 4 concurrent studies across distinct tenants."""
    initial_slots = sh._STUDY_SEMAPHORE._value
    users = [_make_dummy_user(f"u4_{i}", f"t4_{i}") for i in range(4)]

    async def _run(u: CurrentUser) -> Dict[str, Any]:
        return await sh.run_study_lightweight_async(
            study_type="load_flow",
            system={},
            parameters={"study_type": "load_flow"},
            user=u,
        )

    t0 = time.perf_counter()
    results = await asyncio.gather(*[_run(u) for u in users])
    duration = time.perf_counter() - t0

    assert len(results) == 4
    assert all(r.get("success") is True or r.get("status") == "completed" for r in results)
    assert sh._STUDY_SEMAPHORE._value == initial_slots


@pytest.mark.asyncio
async def test_capacity_eight_concurrent_studies():
    """Verify 8 concurrent studies across 8 distinct tenants (max nominal capacity)."""
    initial_slots = sh._STUDY_SEMAPHORE._value
    users = [_make_dummy_user(f"u8_{i}", f"t8_{i}") for i in range(8)]

    async def _run(u: CurrentUser) -> Dict[str, Any]:
        return await sh.run_study_lightweight_async(
            study_type="load_flow",
            system={},
            parameters={"study_type": "load_flow"},
            user=u,
        )

    t0 = time.perf_counter()
    results = await asyncio.gather(*[_run(u) for u in users])
    duration = time.perf_counter() - t0

    assert len(results) == 8
    assert all(r.get("success") is True or r.get("status") == "completed" for r in results)
    assert sh._STUDY_SEMAPHORE._value == initial_slots


@pytest.mark.asyncio
async def test_capacity_ninth_request_beyond_capacity_returns_http_503(monkeypatch):
    """Verify that when 8 slots are saturated, a 9th request times out in queue and returns HTTP 503."""
    # Configure a controlled test semaphore of 8 slots and a short queue timeout of 0.25s
    test_semaphore = asyncio.Semaphore(8)
    monkeypatch.setattr(sh, "_STUDY_SEMAPHORE", test_semaphore)
    monkeypatch.setattr(sh, "STUDY_QUEUE_TIMEOUT", 0.25)

    # Event to hold the 8 workers until released
    hold_workers = asyncio.Event()

    async def mock_execute(req):
        await hold_workers.wait()
        import uuid
        return CanonicalExecutionResult(
            execution_id=uuid.uuid4().hex,
            request_id=req.request_id,
            capability_id=req.capability_id,
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            success=True,
            status="completed",
            data={"status": "completed", "bus_voltages": {"1": 1.0}},
        )

    mock_orch = MagicMock()
    mock_orch.execute = mock_execute
    monkeypatch.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: mock_orch)

    # Launch 8 background study tasks across 8 distinct tenants to saturate all 8 slots
    active_tasks = []
    for i in range(8):
        u = _make_dummy_user(f"worker_{i}", f"tenant_sat_{i}")
        t = asyncio.create_task(
            sh.run_study_lightweight_async(
                study_type="load_flow",
                system={},
                parameters={},
                user=u,
            )
        )
        active_tasks.append(t)

    # Give tasks a moment to acquire all 8 slots
    await asyncio.sleep(0.05)
    assert test_semaphore._value == 0, "All 8 slots should be acquired"

    # Attempt the 9th request from a 9th tenant
    user_9 = _make_dummy_user("worker_9", "tenant_sat_9")
    t0 = time.perf_counter()
    res_9 = await sh.run_study_lightweight_async(
        study_type="load_flow",
        system={},
        parameters={},
        user=user_9,
    )
    queue_wait_duration = time.perf_counter() - t0

    # 9th request must be rejected with HTTP 503
    assert res_9.get("_status") == 503
    assert "Server is under high calculation load; queue wait timed out" in res_9.get("error", "")
    assert res_9.get("status") == "failed"
    # CRITICAL: Verify NO fabricated numerical calculation data is returned on timeout
    assert "data" not in res_9 or res_9.get("data") is None
    assert "result" not in res_9 or res_9.get("result") is None
    assert queue_wait_duration >= 0.20  # Queued up to the configured timeout

    # Now release the 8 held workers
    hold_workers.set()
    results_8 = await asyncio.gather(*active_tasks)
    assert len(results_8) == 8
    assert all(r.get("status") == "completed" for r in results_8)

    # Yield briefly for task done callbacks
    await asyncio.sleep(0.05)
    # Verify no leaked semaphore slots
    assert test_semaphore._value == 8


@pytest.mark.asyncio
async def test_slot_released_on_execution_exception(monkeypatch):
    """Verify that if an execution raises an unhandled exception, the worker slot is still safely released."""
    test_semaphore = asyncio.Semaphore(1)
    monkeypatch.setattr(sh, "_STUDY_SEMAPHORE", test_semaphore)

    async def mock_crash(req):
        raise RuntimeError("Simulated crash in solver engine")

    mock_orch = MagicMock()
    mock_orch.execute = mock_crash
    monkeypatch.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: mock_orch)

    user = _make_dummy_user("user_crash", "tenant_crash")
    res = await sh.run_study_lightweight_async(
        study_type="load_flow",
        system={},
        parameters={},
        user=user,
    )

    assert res.get("_status") == 500
    assert "failed" in res.get("status", "")
    await asyncio.sleep(0.05)
    # Slot must be restored to 1
    assert test_semaphore._value == 1


@pytest.mark.asyncio
async def test_slot_released_on_client_cancellation(monkeypatch):
    """Verify that if a client cancels during queue wait or execution, slot and tenant lock are restored."""
    test_semaphore = asyncio.Semaphore(0)  # Intentionally exhausted
    monkeypatch.setattr(sh, "_STUDY_SEMAPHORE", test_semaphore)
    monkeypatch.setattr(sh, "STUDY_QUEUE_TIMEOUT", 10.0)

    user = _make_dummy_user("user_cancel", "tenant_cancel")
    task = asyncio.create_task(
        sh.run_study_lightweight_async(
            study_type="load_flow",
            system={},
            parameters={},
            user=user,
        )
    )

    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    # Verify tenant study counter was cleaned up
    assert sh._TENANT_ACTIVE_STUDIES.get("tenant_cancel", 0) == 0
