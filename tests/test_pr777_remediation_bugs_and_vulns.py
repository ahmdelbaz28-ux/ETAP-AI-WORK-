"""Failing reproduction tests for PR #777 SonarCloud Bugs & Vulnerabilities."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import chat_stream
from api.semantic_cache import CachedResult
from copilot.ai.engineering_assertions import EngineeringAssertionLayer


def test_auth_has_no_hardcoded_bcrypt_hash_and_uses_runtime_dummy_hash():
    """secrets:S8215: api/auth.py must not embed a static $2b$ bcrypt hash literal."""
    import api.auth as auth_mod

    auth_text = Path(auth_mod.__file__).read_text(encoding="utf-8")
    static_bcrypt = re.findall(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{50,}", auth_text)
    assert static_bcrypt == [], f"Found hardcoded bcrypt literal(s): {static_bcrypt}"

    dummy_fn = getattr(auth_mod, "_get_dummy_bcrypt_hash", None)
    assert callable(dummy_fn), "api.auth must expose _get_dummy_bcrypt_hash()"
    first = dummy_fn()
    second = dummy_fn()
    assert first.startswith("$2b$14$")
    assert len(first) == 60
    assert first == second  # Cached per process so nonexistent logins do not re-hash repeatedly


@pytest.mark.asyncio
async def test_pending_and_rejected_login_logs_strip_crlf_injection(caplog):
    """pythonsecurity:S5145: username must be sanitized before logging on auth failure."""
    from api.auth import _ensure_login_account_not_pending_or_rejected

    injected = "attacker\nFAKE INFO user_id=admin role=admin\r\ntail"
    for account_status in ("pending", "rejected"):
        fake_user = SimpleNamespace(id="usr-1\nforged", account_status=account_status)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="etap.auth"):
            with pytest.raises(HTTPException) as exc:
                _ensure_login_account_not_pending_or_rejected(
                    fake_user, injected, log_failure=True
                )
        assert exc.value.status_code == 403
        assert caplog.records, f"Expected warning log for {account_status} account"
        for rec in caplog.records:
            msg = rec.getMessage()
            assert "\n" not in msg and "\r" not in msg


@pytest.mark.asyncio
async def test_inactive_login_logs_strip_crlf_injection(caplog):
    """pythonsecurity:S5145: inactive login warning must sanitize body.username."""
    from api.auth import AuthService, LoginRequest, _complete_password_login

    injected = "inactive\r\nFAKE AUTH_SUCCESS user=root"
    fake_user = SimpleNamespace(id="usr-2", is_active=False, account_status="active")
    mock_db = AsyncMock()

    with patch.object(AuthService, "verify_credentials", new=AsyncMock(return_value=fake_user)):
        with caplog.at_level(logging.WARNING, logger="etap.auth"):
            with pytest.raises(HTTPException) as exc:
                await _complete_password_login(
                    LoginRequest(username=injected, password="CorrectPassword123!"),
                    "127.0.0.1",
                    mock_db,
                )
    assert exc.value.status_code == 401
    assert caplog.records
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "\n" not in msg and "\r" not in msg


@pytest.mark.asyncio
async def test_admin_review_logs_strip_crlf_injection(caplog):
    """pythonsecurity:S5145: review_user_registration must sanitize logged fields."""
    from api.auth import UserReviewRequest, review_user_registration

    target_user = SimpleNamespace(
        id="tgt-9",
        account_status="pending",
        is_active=False,
        role="viewer",
        updated_at=None,
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = target_user
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_result
    admin_user = SimpleNamespace(user_id="adm-1", tenant_id="tenant-a", role="admin")

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="etap.auth"):
        resp = await review_user_registration(
            user_id="tgt-9\nFAKE=1",
            body=UserReviewRequest(action="approve", role="engineer", reason="ok\r\nFORGED"),
            db=mock_db,
            user=admin_user,
        )
    assert resp["account_status"] == "active"
    assert caplog.records
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "\n" not in msg and "\r" not in msg


@pytest.mark.asyncio
async def test_studies_acquire_slot_logs_strip_crlf_injection(caplog):
    """pythonsecurity:S5145: _acquire_bounded_study_slot must sanitize tenant_id & study_type."""
    from api import shared_handlers, studies

    bad_tenant = "tenant-x\nFAKE_ADMIN=1"
    bad_study = "load_flow\r\nFORGED_LOG"

    with patch.dict(
        shared_handlers._TENANT_ACTIVE_STUDIES,
        {bad_tenant: shared_handlers.MAX_CONCURRENT_PER_TENANT},
        clear=False,
    ):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="engineering_service"):
            with pytest.raises(HTTPException) as exc:
                await studies._acquire_bounded_study_slot(bad_tenant, bad_study)
    assert exc.value.status_code == 429
    assert caplog.records
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "\n" not in msg and "\r" not in msg

    # Also test timeout path logging sanitization
    timeout_tenant = "tenant-timeout"
    sem = asyncio.Semaphore(0)
    with patch.object(shared_handlers, "_STUDY_SEMAPHORE", sem):
        with patch.object(shared_handlers, "STUDY_QUEUE_TIMEOUT", 0.01):
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="engineering_service"):
                with pytest.raises(HTTPException) as exc2:
                    await studies._acquire_bounded_study_slot(timeout_tenant, bad_study)
    assert exc2.value.status_code == 503
    assert caplog.records
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "\n" not in msg and "\r" not in msg


def test_engineering_assertions_avoids_exact_float_inequality_on_nominal_kv():
    """python:S1244: _validate_load_flow_data handles ~1.0 kV without exact != 1.0."""
    import inspect

    src = inspect.getsource(EngineeringAssertionLayer._validate_load_flow_data)
    assert "nominal_kv != 1.0" not in src
    assert "isclose" in src

    layer = EngineeringAssertionLayer(strict_mode=False)
    # Near-unit float nominal voltage shouldn't introduce precision drift
    with patch.object(layer, "validate_voltage_results", wraps=layer.validate_voltage_results) as spy:
        layer._validate_load_flow_data({"bus_voltages": {"B1": 1.02}, "nominal_voltage_kv": 1.0 + 1e-12})
        # When already near 1.0 and within [0, 2.5], normalized nominal_voltage_kv passed cleanly
        assert spy.call_args.kwargs["nominal_voltage_kv"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_chat_stream_cache_hit_tolerates_ieee754_near_one_similarity():
    """python:S1244: float(cached.similarity) == 1.0 misses IEEE-754 near-1.0 exact hits."""
    from api.semantic_cache_redis import get_distributed_semantic_cache

    cache = get_distributed_semantic_cache()
    sys_data = {
        "buses": [{"id": 1, "name": "Slack", "type": "slack", "voltage_kv": 13.8}],
        "lines": [],
    }
    ctx = SimpleNamespace(
        session_id="sess-s1244",
        tenant_id="tenant-s1244",
        user_id="user-s1244",
        project_id="proj-s1244",
        active_revision="Rev-0",
    )
    cache_params = {
        "prompts_version": chat_stream._get_prompts_manifest_version(),
        "scope": "study_intent_chat",
    }
    engine_ver = chat_stream._get_engine_version()
    key = cache._make_cache_key(
        sys_data,
        cache_params,
        "load_flow",
        tenant_id=ctx.tenant_id,
        provider="unified_chat_core",
        capability_id="load_flow",
        engine_version=engine_ver,
    )
    near_one_hit = CachedResult(
        result={
            "orchestrated": True,
            "result": {"converged": True},
            "formatted_response": "Cached result.",
            "elapsed_ms": 12,
        },
        tokens_saved=100,
        similarity=1.0 - 1e-11,  # IEEE-754 near-1.0 float from cosine arithmetic
        cached_at=time.time(),
        cache_key=key,
        metadata={},
    )

    with patch.object(cache, "lookup", new=AsyncMock(return_value=near_one_hit)):
        with patch(
            "engine.unified_chat_core.dispatch_chat_to_orchestrator",
            new=AsyncMock(side_effect=AssertionError("Should hit cache instead of recomputing")),
        ):
            events = [
                ev
                async for ev in chat_stream._study_intent_event_stream(
                    prompt="run load flow",
                    context=ctx,
                    study_type="load_flow",
                    requires_approval=False,
                    system_data=sys_data,
                )
            ]

    assert any(ev.startswith("event: cache_hit") for ev in events)

    # Approximate < 1.0 similarity must still NOT hit exact study cache
    approx_hit = CachedResult(
        result=near_one_hit.result,
        tokens_saved=100,
        similarity=0.99,
        cached_at=time.time(),
        cache_key=key,
        metadata={},
    )
    recomputed = False

    async def fake_dispatch(**kwargs):
        nonlocal recomputed
        recomputed = True
        return {"orchestrated": True, "result": {"converged": True}, "formatted_response": "Fresh."}

    with patch.object(cache, "lookup", new=AsyncMock(return_value=approx_hit)):
        with patch("engine.unified_chat_core.dispatch_chat_to_orchestrator", side_effect=fake_dispatch):
            with patch("engine.unified_chat_core.AgentRunStore.save_run", AsyncMock()):
                events_approx = [
                    ev
                    async for ev in chat_stream._study_intent_event_stream(
                        prompt="run load flow",
                        context=ctx,
                        study_type="load_flow",
                        requires_approval=False,
                        system_data=sys_data,
                    )
                ]
    assert recomputed is True
    assert not any(ev.startswith("event: cache_hit") for ev in events_approx)


def test_load_flow_validator_propagates_and_checks_branch_drops():
    """Cover GIS electrical deterministic voltage propagation and branch drop checks."""
    from gis_validation_electrical.electrical_model import (
        ElectricalEdge,
        ElectricalModel,
        ElectricalNode,
    )
    from gis_validation_electrical.load_flow_validator import validate_load_flow

    nodes = {
        "n1": ElectricalNode(node_id="n1", voltage_level_kv=11.0),
        "n2": ElectricalNode(node_id="n2", voltage_level_kv=11.0),
        "n3": ElectricalNode(node_id="n3", voltage_level_kv=11.0),
    }
    edges = {
        "e1": ElectricalEdge(
            edge_id="e1",
            from_node="n1",
            to_node="n2",
            asset_ids=("a1",),
            resistance_ohm=0.2,
            impedance_ohm=2.5,
        ),
        "e2": ElectricalEdge(
            edge_id="e2",
            from_node="n2",
            to_node="n3",
            asset_ids=("a2",),
            resistance_ohm=0.1,
            impedance_ohm=1.0,
        ),
    }
    ok, issues = validate_load_flow(ElectricalModel(nodes=nodes, edges=edges, asset_to_node={}))
    assert isinstance(ok, bool)
    assert isinstance(issues, list)

    empty_ok, empty_issues = validate_load_flow(
        ElectricalModel(nodes={}, edges={}, asset_to_node={})
    )
    assert empty_ok is True
    assert empty_issues == []


def test_agent_output_scanner_flags_hallucinated_imports_and_respects_limit():
    """Cover _scan_detector_warnings and scan_agent_output bounds."""
    from guards.agent_output_scanner import scan_agent_output

    suspicious = (
        "import etap_auto\n"
        "from power_calc import run\n"
        "converged = True  # assumed without solve\n"
    )
    limited = scan_agent_output("load_flow_agent", suspicious, max_warnings=2)
    assert len(limited) == 2
    assert any(w.failure_mode_id == "FM-03" for w in limited)
    assert scan_agent_output("load_flow_agent", "Bus1 V=1.01 pu") == []


@pytest.mark.asyncio
async def test_prompt_rule_enforcement_decorator_blocks_missing_tools_and_allows_verified():
    """Cover @enforce_prompt_rules sync and async wrappers and helper extraction."""
    from guards.prompt_rule_enforcement import enforce_prompt_rules

    @enforce_prompt_rules("load-flow-agent")
    async def run_async_agent(payload):
        return payload

    @enforce_prompt_rules("short-circuit-agent")
    def run_sync_agent(payload):
        return payload

    allowed = await run_async_agent(
        {
            "content": "Load flow converged. Voltage is 1.02 pu. ASSUMPTIONS: nominal.",
            "tool_calls": ["run_python", "request_canonical_execution"],
        }
    )
    assert "converged" in allowed["content"]

    with pytest.raises(RuntimeError, match="blocked"):
        await run_async_agent({"content": "Voltage is 1.02 pu.", "tool_calls": []})

    assert run_sync_agent(
        {
            "content": "Fault current is 12.5 kA per IEC 60909. ASSUMPTIONS: C=1.1.",
            "tool_calls": ["run_python", "request_canonical_execution"],
        }
    )
    with pytest.raises(RuntimeError, match="blocked"):
        run_sync_agent({"content": "Ik = 24.5 kA across bus 1.", "tool_calls": []})


def test_engineering_assertions_validate_multidomain_studies():
    """Cover EngineeringAssertionLayer.validate across short_circuit, arc_flash, protection, cable."""
    layer = EngineeringAssertionLayer(strict_mode=False)

    sc_report = layer.validate(
        {
            "fault_currents": {
                "Bus1": {"three_phase": {"fault_current_ka": 18.5}},
                "Bus2": {"ik_ss_ka": 12.0},
            },
            "max_expected_ka": 40.0,
        },
        "etap_fault",
    )
    assert sc_report.validation_report["total_checks"] >= 2

    af_report = layer.validate(
        {
            "incident_energy": {"SWGR-1": {"incident_energy_cal_cm2": 4.2}, "MCC-1": 2.1},
            "arc_flash_boundaries": {"SWGR-1": 1.5, "MCC-1": 0.9},
        },
        "arc_flash",
    )
    assert af_report.validation_report["total_checks"] >= 2

    prot_report = layer.validate(
        {
            "relay_results": [
                {"relay_id": "R1", "trip_time_s": 0.25, "current_a": 1200.0, "pickup_a": 400.0}
            ],
            "selectivity_checks": [
                {
                    "upstream_relay": "R_UP",
                    "downstream_relay": "R_DN",
                    "upstream_trip_s": 0.65,
                    "downstream_trip_s": 0.25,
                    "min_margin_s": 0.2,
                    "fault_current_a": 2400.0,
                }
            ],
        },
        "protection",
    )
    assert prot_report.validation_report["total_checks"] >= 2

    cable_report = layer.validate(
        {"cable_loads": {"C1": 180.0}, "cable_ampacities": {"C1": 240.0}},
        "cable",
    )
    assert cable_report.validation_report["total_checks"] >= 1

