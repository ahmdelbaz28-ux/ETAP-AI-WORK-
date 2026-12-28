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


def test_iec104_client_and_server_refactored_helpers():
    """Cover IEC104ClientAdapter and IEC104ServerAdapter helper methods."""
    import threading
    from types import SimpleNamespace

    from scada_protocols.common.config import AdapterRole, Iec104Config
    from scada_protocols.iec104.client import IEC104ClientAdapter
    from scada_protocols.iec104.server import IEC104ServerAdapter

    class _FakePoint:
        def __init__(self, ioa: int, t: object):
            self.io_address = ioa
            self.type = t
            self.value = None
            self.read_cb = None
            self.transmitted = []

        def on_receive(self, callable):
            self.recv_cb = callable

        def on_before_read(self, callable):
            self.read_cb = callable

        def transmit(self, cause=None):
            self.transmitted.append(cause)

    class _FakeStation:
        def __init__(self):
            self.pts = {}

        def add_point(self, io_address: int, type: object, report_ms: int = 0):
            p = _FakePoint(io_address, type)
            self.pts[io_address] = p
            return p

    class _FakeConn:
        def __init__(self):
            self.is_connected = True
            self.calls = []
            self.stations = {}

        def add_station(self, common_address: int):
            st = _FakeStation()
            self.stations[common_address] = st
            return st

        def interrogation(self, common_address: int):
            self.calls.append(common_address)

    fake_conn = _FakeConn()
    fake_c104 = SimpleNamespace(
        Init=SimpleNamespace(ALL="ALL"),
        Type=SimpleNamespace(M_ME_NC_1="T_SHORT", M_SP_NA_1="T_SINGLE"),
        Cot=SimpleNamespace(SPONTANEOUS="SPONT"),
        Point=object,
        Information=object,
        IncomingMessage=object,
        ResponseState=SimpleNamespace(NONE=0),
    )

    cfg = Iec104Config(
        common_address=1,
        point_map=[
            {
                "ca": 1,
                "ioa": 1001,
                "element_id": "BUS1",
                "measurement_type": "VOLTAGE_PU",
                "type_id": "UNKNOWN_CUSTOM",
            }
        ],
    )
    cli = IEC104ClientAdapter(cfg, role=AdapterRole.CLIENT)
    cli._client = SimpleNamespace(add_connection=lambda **kw: fake_conn)
    cli._setup_connection(fake_c104, {"name": "rtu1", "host": "127.0.0.1", "port": 2404})
    assert "rtu1" in cli._connections
    assert 1001 in cli._points["rtu1"]
    cli._interrogate_connection("rtu1", fake_conn)
    assert fake_conn.calls == [1]

    cli._stop_event = threading.Event()
    cli._stop_event.set()
    assert cli._sleep_interruptible(1.0) is False

    srv = IEC104ServerAdapter(cfg, role=AdapterRole.SERVER, provider=lambda: {1001: 1.01})
    srv._c104 = fake_c104
    srv._server = SimpleNamespace(add_station=lambda common_address: _FakeStation())
    srv._register_station_points(1, srv.point_map.all_points())
    assert 1001 in srv._points_by_ioa
    srv._transmit_snapshot()
    pt_obj = srv._points_by_ioa[1001]
    assert pt_obj.transmitted == ["SPONT"]
    assert callable(pt_obj.read_cb)
    pt_obj.read_cb(pt_obj)


def test_etap_component_importer_parses_cables_and_transformers():
    """Cover ETAPComponentImporter cable/transformer XML extraction helpers."""
    from integrations.etap_component_importer import ETAPComponentImporter

    xml_doc = """
    <ETAPProject>
      <Cable Name="CBL-MV-1" Conductor="Copper" Insulation="XLPE" KV="11" Size="185" R="0.12" X="0.09" Ampacity="350" Manufacturer="Nexans" Model="N185" />
      <Transformer Name="TR-1" MVA="20" PriKV="132" SecKV="11" Z="8.5" XR="12" VectorGroup="YNd11" Manufacturer="ABB" />
    </ETAPProject>
    """
    records = ETAPComponentImporter().parse_xml_content(xml_doc)
    by_type = {r["type"]: r for r in records}
    assert by_type["cable"]["name"] == "CBL-MV-1"
    assert by_type["cable"]["specs"]["cross_section_mm2"] == pytest.approx(185.0)
    assert by_type["transformer"]["name"] == "TR-1"
    assert by_type["transformer"]["specs"]["rated_power_kva"] == pytest.approx(20000.0)


@pytest.mark.asyncio
async def test_semantic_cache_redis_extract_hscan_and_scope_matching():
    """Cover DistributedSemanticCache._extract_hscan_items and _matches_identity_scope."""
    from api.semantic_cache_redis import DistributedSemanticCache

    cache = DistributedSemanticCache()
    fake_redis = AsyncMock()
    fake_redis.hget = AsyncMock(return_value='{"k": 1}')

    assert await cache._extract_hscan_items(fake_redis, {"a": "1"}) == [("a", "1")]
    assert await cache._extract_hscan_items(fake_redis, [("b", "2")]) == [("b", "2")]
    assert await cache._extract_hscan_items(fake_redis, ["c"]) == [("c", '{"k": 1}')]
    assert await cache._extract_hscan_items(fake_redis, "unexpected") == []

    entry = {
        "agent_handle": "load_flow",
        "tenant_id": "t1",
        "provider": "native",
        "capability_id": "lf",
        "capability_version": "1.0.0",
    }
    checks = (("capability_id", "LF", True), ("capability_version", "1.0.0", False))
    assert cache._matches_identity_scope(entry, "load_flow", "t1", "native", checks) is True
    assert cache._matches_identity_scope(entry, "short_circuit", "t1", "native", checks) is False
    assert cache._matches_identity_scope(entry, "load_flow", "other", "native", checks) is False


@pytest.mark.asyncio
async def test_auth_integrity_error_and_jwt_blacklist_helpers():
    """Cover UserService._handle_create_integrity_error, _blacklist_raw_jwt, _revoke_logout_bearer_header."""
    from api.auth import (
        UserService,
        _blacklist_raw_jwt,
        _create_access_token,
        _revoke_logout_bearer_header,
    )

    with pytest.raises(HTTPException) as e_tenant:
        UserService._handle_create_integrity_error(
            Exception("FOREIGN KEY constraint failed: users.tenant_id"),
            "alice",
            "alice@example.com",
            "t1",
        )
    assert e_tenant.value.status_code == 500

    with pytest.raises(HTTPException) as e_fk:
        UserService._handle_create_integrity_error(
            Exception("FOREIGN KEY constraint failed"),
            "alice",
            "alice@example.com",
            "t1",
        )
    assert e_fk.value.status_code == 500

    with pytest.raises(HTTPException) as e_dup:
        UserService._handle_create_integrity_error(
            Exception("UNIQUE constraint failed: users.username"),
            "alice",
            "alice@example.com",
            "t1",
        )
    assert e_dup.value.status_code == 409

    token = _create_access_token(user_id="usr-logout", role="engineer", tenant_id="t1")
    assert await _blacklist_raw_jwt("not-a-jwt", swallow_all_errors=True) is False
    assert await _revoke_logout_bearer_header("Basic abc") is False
    assert await _revoke_logout_bearer_header(f"Bearer {token}") is True


def test_agent_executor_and_scada_helper_functions():
    """Cover refactored helpers in api/agent_executor.py and api/scada.py."""
    from api.agent_executor import (
        ToolPlan,
        _is_cad_export_plan,
        _persist_plan_idempotently,
        _resolve_plan_ui_hint,
        _sanitize_plan_args,
    )
    from api.scada import (
        ControlActionType,
        ControlCommandRequest,
        _collect_prod_telemetry_points,
        _collect_sim_telemetry_points,
        _enforce_propose_interlocks,
    )

    cleaned = _sanitize_plan_args({"note": "hello", "num": 42})
    assert cleaned["num"] == 42
    assert _is_cad_export_plan("cad_bim_export", "cad_bim_export", {}) is True
    assert _is_cad_export_plan("load_flow", "load_flow", {}) is False
    assert _resolve_plan_ui_hint("scada_control") == {"open": "scada"}
    assert _resolve_plan_ui_hint("gis_edit") == {"open": "gis"}
    assert _resolve_plan_ui_hint("load_flow") == {"open": "grid"}
    assert _resolve_plan_ui_hint("cad_drafting") == {"open": "cad"}
    assert _resolve_plan_ui_hint("unknown_tool") is None

    plan_no_key = ToolPlan(tool="load_flow", args={"k": 1}, session_id="s1")
    res_plain, dedup_plain = _persist_plan_idempotently(
        plan_no_key, lambda: {"ok": True}, "t1", "u1"
    )
    assert res_plain == {"ok": True} and dedup_plain is False

    plan_with_key = ToolPlan(
        tool="load_flow", args={"k": 1}, session_id="s1", idempotency_key="idem-pr777-1"
    )
    first_res, first_dedup = _persist_plan_idempotently(
        plan_with_key, lambda: {"id": "p1"}, "tenant-idem-a", "user-idem-a"
    )
    second_res, second_dedup = _persist_plan_idempotently(
        plan_with_key, lambda: {"id": "p2"}, "tenant-idem-a", "user-idem-a"
    )
    assert first_dedup is False and first_res["id"] == "p1"
    assert second_dedup is True and second_res["deduplicated"] is True

    assert isinstance(_collect_prod_telemetry_points(), list)
    sim_points = _collect_sim_telemetry_points()
    assert any(p["tag"] == "BUS1.V" for p in sim_points)

    cmd = ControlCommandRequest(
        device_id="CB-1",
        action_type=ControlActionType.BREAKER_OPEN,
        target_value=0,
        reason="Test breaker open interlock",
    )
    with pytest.raises(HTTPException) as exc_net:
        _enforce_propose_interlocks(cmd, {}, network_data={}, coordination_data={})
    assert exc_net.value.status_code == 422


@pytest.mark.asyncio
async def test_auth_mfa_challenge_login_and_issue_tokens_branches():
    """Cover _issue_login_tokens_response and _complete_mfa_challenge_login paths."""
    from api.auth import (
        LoginRequest,
        MfaService,
        _complete_mfa_challenge_login,
        _issue_login_tokens_response,
    )

    mock_db = AsyncMock()
    user_obj = SimpleNamespace(
        id="usr-mfa-1",
        role="engineer",
        tenant_id="tenant-mfa",
        is_active=True,
        account_status="active",
        last_login=None,
    )

    with patch("api.auth._reset_rate_limit", new=AsyncMock()):
        tok_resp = await _issue_login_tokens_response(user_obj, "mfa_user", mock_db)
    assert tok_resp.access_token and tok_resp.refresh_token and tok_resp.mfa_required is False

    bad_req = LoginRequest(username="mfa_user", password="x", mfa_challenge_token="bad-chal")
    with patch.object(MfaService, "verify_challenge", return_value=None):
        with pytest.raises(HTTPException) as exc1:
            await _complete_mfa_challenge_login(bad_req, mock_db)
    assert exc1.value.status_code == 401

    none_res = MagicMock()
    none_res.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = none_res
    with patch.object(MfaService, "verify_challenge", return_value="missing-id"):
        with pytest.raises(HTTPException) as exc2:
            await _complete_mfa_challenge_login(bad_req, mock_db)
    assert exc2.value.status_code == 401

    inactive_user = SimpleNamespace(id="usr-inact", is_active=False, account_status="active")
    inact_res = MagicMock()
    inact_res.scalar_one_or_none.return_value = inactive_user
    mock_db.execute.return_value = inact_res
    with patch.object(MfaService, "verify_challenge", return_value="usr-inact"):
        with pytest.raises(HTTPException) as exc3:
            await _complete_mfa_challenge_login(bad_req, mock_db)
    assert exc3.value.status_code == 401

    ok_res = MagicMock()
    ok_res.scalar_one_or_none.return_value = user_obj
    mock_db.execute.return_value = ok_res
    mock_login_resp = MagicMock(access_token="acc", refresh_token="ref", mfa_required=False)
    with patch.object(MfaService, "verify_challenge", return_value="usr-mfa-1"):
        with patch.object(
            MfaService, "verify_and_issue_tokens", new=AsyncMock(return_value=mock_login_resp)
        ):
            with patch("api.auth._blacklist_token", new=AsyncMock()):
                out = await _complete_mfa_challenge_login(bad_req, mock_db)
    assert out.access_token == "acc"


@pytest.mark.asyncio
async def test_agent_executor_gates_and_studies_slot_edge_paths():
    """Cover _enforce_submit_plan_gates, _acquire_bounded_study_slot cancellation, _decrement_tenant_active_study."""
    from api import shared_handlers, studies
    from api.agent_executor import ToolPlan, _enforce_submit_plan_gates

    plan = ToolPlan(tool="powershell", args={}, session_id="sess-gates")
    default_user = SimpleNamespace(user_id="u1", tenant_id="default", role="engineer")
    with pytest.raises(HTTPException) as e_ten:
        await _enforce_submit_plan_gates(plan, "powershell", "powershell", {}, {}, None, default_user)
    assert e_ten.value.status_code == 403

    valid_user = SimpleNamespace(user_id="u1", tenant_id="tenant-real", role="engineer")
    with patch("api.agent_executor._emit", new=AsyncMock()):
        with pytest.raises(HTTPException) as e_deny:
            await _enforce_submit_plan_gates(
                plan, "powershell", "powershell", {"deny_in_agent_exec": True}, {}, None, valid_user
            )
    assert e_deny.value.status_code == 403

    viewer_user = SimpleNamespace(user_id="u2", tenant_id="tenant-real", role="viewer")
    cad_plan = ToolPlan(tool="cad_bim_export", args={}, session_id="sess-cad")
    with pytest.raises(HTTPException) as e_cad:
        await _enforce_submit_plan_gates(
            cad_plan, "cad_bim_export", "cad_bim_export", {}, {}, None, viewer_user
        )
    assert e_cad.value.status_code == 403

    with patch("api.agent_executor._emit", new=AsyncMock()):
        with patch("api.agent_executor._source_enforcement_required", return_value=True):
            with pytest.raises(HTTPException) as e_src:
                await _enforce_submit_plan_gates(
                    ToolPlan(tool="load_flow", args={}, session_id="sess-src"),
                    "load_flow",
                    "load_flow",
                    {},
                    {},
                    None,
                    valid_user,
                )
    assert e_src.value.status_code == 422

    class _CancelSem:
        async def acquire(self):
            raise asyncio.CancelledError

    with patch.object(shared_handlers, "_STUDY_SEMAPHORE", _CancelSem()):
        with pytest.raises(asyncio.CancelledError):
            await studies._acquire_bounded_study_slot("tenant-cancel-test", "load_flow\nfake")


@pytest.mark.asyncio
async def test_etap_draw_verify_full_network_draw_paths():
    """Cover _verify_full_network_draw baseline missing and passed branches."""
    from api.etap_draw import _verify_full_network_draw
    from etap_integration.post_draw_verifier import NetworkVerificationResult

    mock_db = AsyncMock()
    none_res = MagicMock()
    none_res.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = none_res
    action = SimpleNamespace(id="act-1", status="pending", args={"project_id": "proj-missing"})
    user = SimpleNamespace(user_id="adm-1", tenant_id="t1")

    with patch("api.etap_draw.record_approval_event"):
        missing_out = await _verify_full_network_draw(mock_db, action, user, 2, 2)
    assert missing_out["success"] is False
    assert action.status == "failed"

    proj_obj = SimpleNamespace(id="proj-ok", system_config={"buses": [{"id": 1}]})
    ok_res = MagicMock()
    ok_res.scalar_one_or_none.return_value = proj_obj
    mock_db.execute.return_value = ok_res
    action_ok = SimpleNamespace(id="act-2", status="pending", args={"project_id": "proj-ok"})
    pass_verif = NetworkVerificationResult(passed=True, status="verified")
    with patch(
        "api.etap_draw.dispatch_load_flow_verification",
        new=AsyncMock(return_value=pass_verif),
    ):
        ok_out = await _verify_full_network_draw(mock_db, action_ok, user, 2, 2)
    assert ok_out["success"] is True
    assert action_ok.status == "completed"


def test_scada_protocols_iec104_and_modbus_lifecycle_branches():
    """Cover start/stop lifecycle branches on IEC104 and ModbusServerAdapter._cancel_loop_tasks."""
    import sys
    from types import SimpleNamespace

    from scada_protocols.common.config import AdapterRole, Iec104Config, ModbusConfig
    from scada_protocols.iec104.client import IEC104ClientAdapter
    from scada_protocols.iec104.server import IEC104ServerAdapter
    from scada_protocols.modbus.server import ModbusServerAdapter

    class _DummyThreadSafeConn:
        is_connected = False

        def add_station(self, common_address: int):
            return SimpleNamespace(
                add_point=lambda **kw: SimpleNamespace(
                    on_receive=lambda **k: None,
                    on_before_read=lambda **k: None,
                    transmit=lambda **k: None,
                )
            )

    class _DummyC104Client:
        def __init__(self, **kw):
            pass

        def add_connection(self, **kw):
            return _DummyThreadSafeConn()

        def start(self):
            pass

        def stop(self):
            pass

    class _DummyC104Server:
        def __init__(self, **kw):
            pass

        def add_station(self, common_address: int):
            return SimpleNamespace(
                add_point=lambda **kw: SimpleNamespace(on_before_read=lambda **k: None, transmit=lambda **k: None)
            )

        def start(self):
            pass

        def stop(self):
            pass

    fake_c104 = SimpleNamespace(
        Client=_DummyC104Client,
        Server=_DummyC104Server,
        Init=SimpleNamespace(ALL="ALL"),
        Type=SimpleNamespace(M_ME_NC_1="T_SHORT", M_SP_NA_1="T_SINGLE"),
        Cot=SimpleNamespace(SPONTANEOUS="SPONT"),
        Quality=SimpleNamespace(Invalid=0, NonTopical=0, Overflow=0),
        Point=object,
        Information=object,
        IncomingMessage=object,
        ResponseState=SimpleNamespace(NONE=0),
    )

    cfg = Iec104Config(
        clients=[{"name": "rtu1", "host": "127.0.0.1", "port": 2404}],
        point_map=[{"ca": 1, "ioa": 1001, "element_id": "BUS1", "measurement_type": "VOLTAGE_PU", "type_id": "M_ME_NC_1"}],
    )
    with patch.dict(sys.modules, {"c104": fake_c104}):
        cli = IEC104ClientAdapter(cfg, role=AdapterRole.CLIENT)
        cli.start_client()
        cli.stop_client()

        srv = IEC104ServerAdapter(cfg, role=AdapterRole.SERVER, provider=lambda: {1001: 1.0})
        srv.start_server()
        srv.stop_server()

    modbus = ModbusServerAdapter(ModbusConfig(server_host="127.0.0.1", server_port=0), role=AdapterRole.SERVER)
    loop = asyncio.new_event_loop()
    try:
        coro = asyncio.sleep(10)
        task = loop.create_task(coro)
        modbus._refresh_task = task
        modbus._cancel_loop_tasks(loop)
        loop.run_until_complete(asyncio.gather(task, return_exceptions=True))
    finally:
        loop.close()
    # Closed loop early return
    modbus._cancel_loop_tasks(loop)


@pytest.mark.asyncio
async def test_auth_verify_mfa_and_complete_password_login_paths():
    """Cover _verify_mfa_and_issue_tokens and _complete_password_login MFA/missing branches."""
    from api.auth import (
        AuthService,
        LoginRequest,
        _complete_password_login,
        _verify_mfa_and_issue_tokens,
    )

    mock_db = AsyncMock()
    no_secret_user = SimpleNamespace(
        id="u-no-mfa", role="viewer", tenant_id="t1", is_active=True, mfa_enabled=True, totp_secret=None
    )
    with pytest.raises(HTTPException) as e_cfg:
        await _verify_mfa_and_issue_tokens(no_secret_user, "123456", "mfa_u", mock_db)
    assert e_cfg.value.status_code == 400

    secret_user = SimpleNamespace(
        id="u-mfa", role="engineer", tenant_id="t1", is_active=True, mfa_enabled=True, totp_secret="JBSWY3DPEHPK3PXP"
    )
    with patch("security.mfa._totp_code", return_value="654321"):
        with pytest.raises(HTTPException) as e_bad:
            await _verify_mfa_and_issue_tokens(secret_user, "000000", "mfa_u", mock_db)
    assert e_bad.value.status_code == 401

    with patch("security.mfa._totp_code", side_effect=RuntimeError("boom")):
        with pytest.raises(HTTPException) as e_err:
            await _verify_mfa_and_issue_tokens(secret_user, "654321", "mfa_u", mock_db)
    assert e_err.value.status_code == 500

    with patch("security.mfa._totp_code", return_value="654321"):
        with patch("api.auth._reset_rate_limit", new=AsyncMock()):
            ok_login = await _verify_mfa_and_issue_tokens(secret_user, "654321", "mfa_u", mock_db)
    assert ok_login.access_token

    with patch.object(AuthService, "verify_credentials", new=AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as e_miss:
            await _complete_password_login(LoginRequest(username="ghost", password="x"), "1.2.3.4", mock_db)
    assert e_miss.value.status_code == 401

    with patch.object(AuthService, "verify_credentials", new=AsyncMock(return_value=secret_user)):
        chal = await _complete_password_login(LoginRequest(username="mfa_u", password="x"), "1.2.3.4", mock_db)
    assert chal.mfa_required is True and chal.mfa_challenge_token


@pytest.mark.asyncio
async def test_etap_draw_execute_full_network_draw_and_errors():
    """Cover _execute_full_network_draw empty/invalid/ETAPRestError/success branches."""
    from api.etap_draw import _execute_full_network_draw
    from etap_integration.etap_rest import ETAPRestError

    mock_db = AsyncMock()
    user = SimpleNamespace(user_id="adm-1", tenant_id="t-draw")

    act_empty = SimpleNamespace(id="d1", status="approved", args={"chunks": []})
    with pytest.raises(HTTPException) as e_empty:
        await _execute_full_network_draw(mock_db, act_empty, user, None, "/resolve")
    assert e_empty.value.status_code == 422

    act_bad = SimpleNamespace(id="d2", status="approved", args={"chunks": [{"invalid": 1}]})
    with pytest.raises(HTTPException) as e_bad:
        await _execute_full_network_draw(mock_db, act_bad, user, None, "/resolve")
    assert e_bad.value.status_code == 422

    valid_chunk = {
        "project_id": "proj-1",
        "items": [{"element_type": "bus", "name": "Bus1", "properties": {"base_kv": 11.0}}],
        "reason": "Draw substation main bus cleanly",
    }
    act_err = SimpleNamespace(id="d3", status="approved", args={"project_id": "proj-1", "chunks": [valid_chunk]})
    with patch("api.etap_draw.get_rest_client_from_env", return_value=MagicMock()):
        with patch("api.etap_draw.record_approval_event"):
            with patch(
                "etap_integration.draw_plan_builder.execute_draw_plans_atomic",
                new=AsyncMock(side_effect=ETAPRestError("UNAVAILABLE", "ETAP offline")),
            ):
                with pytest.raises(HTTPException) as e_unavail:
                    await _execute_full_network_draw(mock_db, act_err, user, None, "/resolve")
    assert e_unavail.value.status_code == 503

    act_ok = SimpleNamespace(id="d4", status="approved", args={"project_id": "proj-1", "chunks": [valid_chunk]})
    with patch("api.etap_draw.get_rest_client_from_env", return_value=MagicMock()):
        with patch("etap_integration.draw_plan_builder.execute_draw_plans_atomic", new=AsyncMock(return_value=[{"ok": True}])):
            with patch(
                "api.etap_draw._verify_full_network_draw",
                new=AsyncMock(return_value={"success": True, "project_id": "proj-1", "verification": {"status": "verified"}}),
            ):
                with patch("api.etap_draw._store_idempotent", new=AsyncMock()):
                    out_ok = await _execute_full_network_draw(mock_db, act_ok, user, "idem-1", "/resolve")
    assert out_ok["success"] is True


@pytest.mark.asyncio
async def test_rag_redis_langwatch_scada_and_iec104_error_paths():
    """Cover remaining helper branches across rag_retriever_redis, langwatch, api/scada, studies, iec104."""
    import numpy as np

    from api import rag_retriever_redis, scada, studies
    from integrations.langwatch_integration import langwatch_tracker, track_llm_call
    from scada_protocols.common.config import AdapterRole, Iec104Config
    from scada_protocols.iec104.client import IEC104ClientAdapter

    rag = rag_retriever_redis.DistributedRAGRetriever(similarity_threshold=0.0)
    fake_r = AsyncMock()
    fake_r.hget = AsyncMock(return_value='{"summary":"s"}')
    assert await rag._extract_hscan_items(fake_r, "rk", {"k": "v"}) == [("k", "v")]
    assert await rag._extract_hscan_items(fake_r, "rk", [("a", "b")]) == [("a", "b")]
    assert await rag._extract_hscan_items(fake_r, "rk", ["c"]) == [("c", '{"summary":"s"}')]
    assert await rag._extract_hscan_items(fake_r, "rk", 123) == []

    emb = np.ones(4, dtype=np.float32)
    entry_json = '{"agent_handle":"load_flow","tokens_set":["bus"],"embedding":[1,1,1,1],"summary":"sum","metadata":{"m":1}}'
    assert rag._score_entry_match("k1", entry_json, ["bus"], emb, "short_circuit") is None
    with patch.object(rag, "_calculate_similarity", return_value=0.95):
        hit = rag._score_entry_match("k1", entry_json, ["bus"], emb, "load_flow")
    assert hit is not None and hit.result_id == "k1"

    class _FakeTraceCtx:
        def __init__(self):
            self.updates = []
            self.exceptions = []

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def update(self, **kw):
            self.updates.append(kw)

        def record_exception(self, exc):
            self.exceptions.append(exc)

    @track_llm_call("test_sync_lw", capture_input=True, capture_output=True)
    def sync_lw(x, fail=False):
        if fail:
            raise ValueError("lw fail")
        return f"ok:{x}"

    @track_llm_call("test_async_lw", capture_input=True, capture_output=True)
    async def async_lw(x, fail=False):
        if fail:
            raise ValueError("lw async fail")
        return f"aok:{x}"

    fake_ctx = _FakeTraceCtx()
    with patch.object(langwatch_tracker, "get_context_manager", return_value=fake_ctx):
        with patch.object(langwatch_tracker, "enabled", True):
            assert sync_lw("hi") == "ok:hi"
            with pytest.raises(ValueError, match="lw fail"):
                sync_lw("hi", fail=True)
            assert await async_lw("hi") == "aok:hi"
            with pytest.raises(ValueError, match="lw async fail"):
                await async_lw("hi", fail=True)
    assert len(fake_ctx.exceptions) == 2

    # api/scada _collect_prod_telemetry_points with populated measurements
    meas = SimpleNamespace(
        element_id="B1",
        measurement_type=SimpleNamespace(name="VOLTAGE"),
        quality=SimpleNamespace(name="GOOD"),
        value=11.0,
        timestamp=1.0,
        source_timestamp=1.0,
    )
    fake_scada_db = SimpleNamespace(measurements={"m1": meas})
    with patch("api.scada._get_wired_scada_db", return_value=fake_scada_db):
        pts = scada._collect_prod_telemetry_points()
    assert pts and pts[0]["tag"] == "B1.VOLTAGE"

    # api/studies _extract_trusted_identity missing tenant/role errors
    with pytest.raises(HTTPException) as e_tid:
        studies._extract_trusted_identity(
            SimpleNamespace(state=SimpleNamespace()),
            SimpleNamespace(user_id="u1", tenant_id="", role="engineer"),
        )
    assert e_tid.value.status_code == 400
    with pytest.raises(HTTPException) as e_role:
        studies._extract_trusted_identity(
            SimpleNamespace(state=SimpleNamespace()),
            SimpleNamespace(user_id="u1", tenant_id="t-ok", role=""),
        )
    assert e_role.value.status_code == 401

    # iec104 error & edge branches
    cfg = Iec104Config(
        clients=[{"name": "bad", "host": "127.0.0.1", "port": 2404}],
        point_map=[{"ca": 1, "ioa": 99, "element_id": "X", "measurement_type": "VOLTAGE_PU", "type_id": "NOPE"}],
    )
    cli = IEC104ClientAdapter(cfg, role=AdapterRole.CLIENT)
    bad_conn = MagicMock()
    bad_conn.is_connected = lambda: False
    cli._interrogate_connection("c1", bad_conn)
    pos_conn = MagicMock()
    pos_conn.is_connected = True
    pos_conn.interrogation.side_effect = [TypeError("positional only"), None]
    cli._interrogate_connection("c2", pos_conn)
    fake_c104_bad = SimpleNamespace(
        Init=SimpleNamespace(ALL="ALL"),
        Type=SimpleNamespace(),
        Point=object,
        Information=object,
        IncomingMessage=object,
        ResponseState=SimpleNamespace(NONE=0),
    )
    cli._client = SimpleNamespace(add_connection=lambda **kw: None)
    cli._setup_connection(fake_c104_bad, {"name": "none-cli"})
    cli._register_station_point(fake_c104_bad, MagicMock(), "rtu", 2, SimpleNamespace(ca=1, ioa=1))
    assert cli._resolve_asdu_type(fake_c104_bad, SimpleNamespace(type_id="X", measurement_type="UNKNOWN", ioa=99)) is None


@pytest.mark.asyncio
async def test_final_coverage_branches_draw_single_auth_review_assertions_and_guards():
    """Cover _execute_single_draw, _on_chunk, auth review errors, assertion parsers, and prompt rule branches."""
    from api import agent_executor, auth, etap_draw
    from etap_integration.etap_rest import ETAPRestError
    from guards.prompt_rule_enforcement import enforce_prompt_rules

    # 1. api/etap_draw: _execute_single_draw & _on_chunk callback inside _execute_full_network_draw
    mock_db = AsyncMock()
    user = SimpleNamespace(user_id="adm-draw", tenant_id="t-draw")
    valid_args = {
        "project_id": "p1",
        "items": [{"element_type": "bus", "name": "B1", "properties": {"base_kv": 11.0}}],
        "reason": "Single draw bus test",
    }

    bad_single = SimpleNamespace(id="s1", status="approved", args={"bad": 1})
    with pytest.raises(HTTPException) as e_sbad:
        await etap_draw._execute_single_draw(mock_db, bad_single, user, None, "/r")
    assert e_sbad.value.status_code == 422

    err_client = MagicMock()
    err_client.apply_draw = AsyncMock(side_effect=ETAPRestError("BAD_INPUT", "bad elem"))
    err_single = SimpleNamespace(id="s2", status="approved", args=valid_args)
    with patch("api.etap_draw.get_rest_client_from_env", return_value=err_client):
        with pytest.raises(HTTPException) as e_serr:
            await etap_draw._execute_single_draw(mock_db, err_single, user, None, "/r")
    assert e_serr.value.status_code == 502

    rb_fail_res = MagicMock()
    rb_fail_res.readback_verified = False
    rb_fail_res.drawing_id = "drw-fail"
    rb_fail_res.model_dump.return_value = {"readback_verified": False}
    rb_client = MagicMock()
    rb_client.apply_draw = AsyncMock(return_value=rb_fail_res)
    rb_single = SimpleNamespace(id="s3", status="approved", args=valid_args)
    with patch("api.etap_draw.get_rest_client_from_env", return_value=rb_client):
        with patch("api.etap_draw.record_approval_event"):
            with patch("api.etap_draw._store_idempotent", new=AsyncMock()):
                rb_out = await etap_draw._execute_single_draw(mock_db, rb_single, user, "ik", "/r")
    assert rb_out["success"] is False and rb_single.status == "failed"

    rb_fail_res.readback_verified = True
    rb_ok_single = SimpleNamespace(id="s4", status="approved", args=valid_args)
    with patch("api.etap_draw.get_rest_client_from_env", return_value=rb_client):
        with patch("api.etap_draw._store_idempotent", new=AsyncMock()):
            ok_single_out = await etap_draw._execute_single_draw(mock_db, rb_ok_single, user, "ik", "/r")
    assert ok_single_out["success"] is True and rb_ok_single.status == "completed"

    async def fake_exec_atomic(_client, _plans, on_chunk_completed):
        await on_chunk_completed(0, {}, ["B1"])
        return [{"chunk": 0}]

    act_fn = SimpleNamespace(id="fn1", status="approved", args={"project_id": "p1", "chunks": [valid_args]})
    with patch("api.etap_draw.get_rest_client_from_env", return_value=MagicMock()):
        with patch("etap_integration.draw_plan_builder.execute_draw_plans_atomic", side_effect=fake_exec_atomic):
            with patch(
                "api.etap_draw._verify_full_network_draw",
                new=AsyncMock(return_value={"success": False, "project_id": "p1", "verification": {"status": "failed", "reason": "vdiff"}}),
            ):
                with patch("api.etap_draw._store_idempotent", new=AsyncMock()):
                    fn_out = await etap_draw._execute_full_network_draw(mock_db, act_fn, user, "ik2", "/r")
    assert fn_out["success"] is False and act_fn.args["completed_chunks"] == 1

    # 2. api/auth: review_user_registration self/404/non-pending/reject + logout error branches
    adm = SimpleNamespace(user_id="adm-self", tenant_id="t1", role="admin")
    with pytest.raises(HTTPException) as e_self:
        await auth.review_user_registration(
            "adm-self", auth.UserReviewRequest(action="approve"), mock_db, adm
        )
    assert e_self.value.status_code == 403

    r_none = MagicMock()
    r_none.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = r_none
    with pytest.raises(HTTPException) as e_nf:
        await auth.review_user_registration(
            "missing-u", auth.UserReviewRequest(action="reject", reason="no"), mock_db, adm
        )
    assert e_nf.value.status_code == 404

    r_act = MagicMock()
    r_act.scalar_one_or_none.return_value = SimpleNamespace(id="u-act", account_status="active")
    mock_db.execute.return_value = r_act
    with pytest.raises(HTTPException) as e_np:
        await auth.review_user_registration(
            "u-act", auth.UserReviewRequest(action="reject", reason="no"), mock_db, adm
        )
    assert e_np.value.status_code == 400

    r_pend = MagicMock()
    r_pend.scalar_one_or_none.return_value = SimpleNamespace(
        id="u-pend", account_status="pending", is_active=False, role="viewer", updated_at=None
    )
    mock_db.execute.return_value = r_pend
    rej_out = await auth.review_user_registration(
        "u-pend", auth.UserReviewRequest(action="reject", reason="incomplete"), mock_db, adm
    )
    assert rej_out["account_status"] == "rejected"

    with patch("api.auth._blacklist_raw_jwt", side_effect=HTTPException(status_code=401, detail="bad")):
        with pytest.raises(HTTPException):
            await auth._revoke_logout_bearer_header("Bearer invalid.tok.here")

    # 3. api/agent_executor: _attach_plan_historical_context + 409 conflict
    payload = {}
    fake_rag = MagicMock()
    fake_rag.retrieve = AsyncMock(return_value=[SimpleNamespace(to_dict=lambda: {"summary": "prior"})])
    with patch("api.feature_flags.is_feature_enabled", return_value=True):
        with patch("api.rag_retriever_redis.get_distributed_rag_retriever", return_value=fake_rag):
            await agent_executor._attach_plan_historical_context(payload, {"k": 1}, "load_flow", "t1")
    assert payload.get("historical_context") == [{"summary": "prior"}]

    with patch("api.agent_executor._PLAN_IDEMPOTENCY_STORE.get_or_record", side_effect=agent_executor._resolve_policy and __import__("engine.resilience", fromlist=["IdempotencyConflictError"]).IdempotencyConflictError("dup")):
        with pytest.raises(HTTPException) as e_idemp:
            agent_executor._persist_plan_idempotently(
                agent_executor.ToolPlan(tool="load_flow", args={}, session_id="s", idempotency_key="k"),
                lambda: {},
                "t1",
                "u1",
            )
    assert e_idemp.value.status_code == 409

    # 4. copilot/ai/engineering_assertions: defensive parser helpers
    layer = EngineeringAssertionLayer(strict_mode=False)
    assert layer._bus_voltage_entry_magnitude("not-a-float") == pytest.approx(0.0)
    assert layer._extract_nested_fault_current({"line_to_ground": {"fault_current_ka": 9.5}}) == pytest.approx(9.5)
    assert layer._extract_fault_current_ka(14.0) == pytest.approx(14.0)
    assert layer._extract_fault_current_ka({"ik_ss_ka": "bad"}) == pytest.approx(0.0)
    assert layer._parse_energy_entry({"energy": "bad"}) == pytest.approx(0.0)
    assert layer._parse_energy_entry("bad") is None
    assert layer._parse_float_mapping("bad") is None
    assert layer._parse_float_mapping({"b": "bad"}) == {"b": 0.0}
    layer._validate_relay_trip_entries([{"trip_time_s": "bad"}])
    layer._validate_selectivity_pairs(["not-a-dict", {"upstream_trip_s": "bad"}])

    # 5. guards/prompt_rule_enforcement: attribute tool_calls & string return & SHOULD_FIX warnings
    @enforce_prompt_rules("load-flow-agent")
    async def attr_agent():
        return SimpleNamespace(
            content="Bus voltage 1.01 pu.",
            tool_calls=[
                SimpleNamespace(name="run_python"),
                SimpleNamespace(name="request_canonical_execution"),
            ],
        )

    @enforce_prompt_rules("weather-agent")
    def str_agent():
        return "Sunny 25C"

    attr_res = await attr_agent()
    assert "voltage" in attr_res.content
    assert str_agent() == "Sunny 25C"


@pytest.mark.asyncio
async def test_studies_errors_scada_project_load_and_iec104_server_error_paths():
    """Cover api/studies helpers, api/scada project load, langwatch _send_trace, and iec104 error branches."""
    from api import scada, shared_handlers, studies
    from integrations import langwatch_integration
    from scada_protocols.common.config import AdapterRole, Iec104Config
    from scada_protocols.iec104.client import IEC104ClientAdapter
    from scada_protocols.iec104.server import IEC104ServerAdapter

    # 1. api/studies error translation and helpers
    shared_handlers._TENANT_ACTIVE_STUDIES["t-rel"] = 1
    with patch.object(shared_handlers, "_STUDY_SEMAPHORE", asyncio.Semaphore(0)):
        studies._release_study_slot_sync("t-rel")
    assert "t-rel" not in shared_handlers._TENANT_ACTIVE_STUDIES

    for err_msg, code in [
        ("AUTHENTICATION_REQUIRED", 401),
        ("MAKER_CHECKER_VIOLATION", 403),
        ("CAPABILITY_NOT_FOUND", 400),
        ("SCHEMA_VALIDATION_FAILED: bad field", 400),
        ("MISSING_REQUIRED_SYSTEM_DATA", 422),
        ("some unhandled rejection", 422),
    ]:
        with pytest.raises(HTTPException) as e_rej:
            studies._raise_for_rejected_study(SimpleNamespace(status="rejected", errors=[err_msg]))
        assert e_rej.value.status_code == code

    with pytest.raises(HTTPException) as e_unsuc:
        studies._raise_for_unsuccessful_study(
            SimpleNamespace(status="failed", success=False, errors=["bus_id B9 not found"])
        )
    assert e_unsuc.value.status_code == 422

    sr = studies.StudyResult(
        study_type="arc_flash",
        status="completed",
        converged=True,
        results={},
        data={},
    )
    studies._apply_arc_flash_study_disclaimer(sr, "arc_flash")
    assert sr.disclaimer and "disclaimer" in sr.data

    with pytest.raises(HTTPException) as e_miss_p:
        studies._normalize_study_inputs(None, None)
    assert e_miss_p.value.status_code == 422

    # 2. api/scada _load_project_network_and_coordination
    mock_db = AsyncMock()
    # Launch-audit R16: the tenant-isolation hardening (F-857bc7ae25) reads
    # ``proj.tenant_id`` on every project load — the fake must carry the
    # caller's tenant (or None for a platform project) to mirror a real row.
    proj = SimpleNamespace(
        tenant_id="t1",
        system_config={"buses": [], "protection_settings": {"BAY-1": {"pickup": 100}}},
    )
    r_proj = MagicMock()
    r_proj.scalar_one_or_none.return_value = proj
    mock_db.execute.return_value = r_proj
    cmd = scada.ControlCommandRequest(
        device_id="CB-1",
        project_id="proj-s1",
        bay_id="BAY-1",
        action_type=scada.ControlActionType.BREAKER_OPEN,
        target_value=0,
        reason="Test load",
    )
    net_d, coord_d = await scada._load_project_network_and_coordination(mock_db, cmd, "t1")
    assert net_d and coord_d == {"pickup": 100}

    r_none = MagicMock()
    r_none.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = r_none
    net_m, coord_m = await scada._load_project_network_and_coordination(mock_db, cmd, "t1")
    assert net_m is None and coord_m is None

    # 3. integrations/langwatch_integration _send_trace
    lw = langwatch_integration.LangWatchTracker()
    mock_trace = MagicMock()
    with patch.object(lw, "_get_client", return_value=MagicMock()):
        # create=True: the module-level ``langwatch`` name exists only when the
        # optional SDK is installed (CI installs it; minimal envs do not).
        with patch.object(
            langwatch_integration,
            "langwatch",
            SimpleNamespace(trace=MagicMock(return_value=mock_trace)),
            create=True,
        ):
            lw._send_trace("op", "in", "out", {"a": 1}, "gpt-4o", "agent")
    mock_trace.update.assert_called()

    # 4. iec104 client + server error paths
    cfg = Iec104Config(
        clients=[{"name": "err", "host": "127.0.0.1", "port": 2404}],
        point_map=[{"ca": 1, "ioa": 1001, "element_id": "BUS1", "measurement_type": "VOLTAGE_PU", "type_id": "BAD_TYPE"}],
    )
    cli = IEC104ClientAdapter(cfg, role=AdapterRole.CLIENT)
    bad_station = MagicMock()
    bad_station.add_point.side_effect = RuntimeError("add_point boom")
    cli._points["err"] = {}
    cli._register_station_point(
        SimpleNamespace(Type=SimpleNamespace(M_ME_NC_1="T_SHORT"), Point=object, Information=object, IncomingMessage=object, ResponseState=SimpleNamespace(NONE=0)),
        bad_station,
        "err",
        1,
        SimpleNamespace(ca=1, ioa=1001, type_id="M_ME_NC_1", measurement_type="VOLTAGE_PU"),
    )
    fail_recv_pt = MagicMock()
    fail_recv_pt.on_receive.side_effect = RuntimeError("on_receive boom")
    bad_station.add_point.side_effect = None
    bad_station.add_point.return_value = fail_recv_pt
    cli._register_station_point(
        SimpleNamespace(Type=SimpleNamespace(M_ME_NC_1="T_SHORT"), Point=object, Information=object, IncomingMessage=object, ResponseState=SimpleNamespace(NONE=0)),
        bad_station,
        "err",
        1,
        SimpleNamespace(ca=1, ioa=1001, type_id="M_ME_NC_1", measurement_type="VOLTAGE_PU"),
    )

    srv = IEC104ServerAdapter(cfg, role=AdapterRole.SERVER, provider=lambda: {9999: 1.0, 1001: 2.0})
    failing_pt = MagicMock()
    failing_pt.on_before_read.side_effect = RuntimeError("before_read boom")
    failing_pt.transmit.side_effect = RuntimeError("transmit boom")
    srv._c104 = SimpleNamespace(
        Type=SimpleNamespace(),
        Cot=SimpleNamespace(SPONTANEOUS="SPONT"),
        Quality=SimpleNamespace(Invalid=0, NonTopical=0, Overflow=0),
    )
    srv._server = SimpleNamespace(add_station=lambda common_address: SimpleNamespace(add_point=lambda **kw: failing_pt))
    srv._register_station_points(
        1,
        [SimpleNamespace(ca=1, ioa=1001, type_id="NOPE", measurement_type="UNKNOWN")],
    )
    srv._c104.Type = SimpleNamespace(M_ME_NC_1="T_SHORT")
    srv._register_station_points(
        1,
        [SimpleNamespace(ca=1, ioa=1001, type_id="M_ME_NC_1", measurement_type="VOLTAGE_PU")],
    )
    srv._transmit_snapshot()






