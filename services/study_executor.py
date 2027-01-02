"""
Study Executor — native engineering executor behind Canonical Execution Orchestrator (Phase 7).

Owns the native engineering execution pipeline behind the canonical contract:
validate spec -> build system -> dispatch via STUDY_DISPATCH ->
AI failure-mode scan (F-12) -> engineering assertions -> risk scoring -> serialize.

Architecture:
    API
     ↓
    ExecutionRequest
     ↓
    Canonical Execution Orchestrator
     ↓
    StudyExecutor (native executor)

Governance responsibilities (tenant isolation, identity, maker-checker approval,
idempotency, and audit event persistence) are managed by ExecutionOrchestrator.
StudyExecutor retains all reusable mathematical and physical calculation logic.

Backward compatibility:
    api/studies.py re-exports _run_native_study, _build_system_from_spec,
    _to_jsonable, and pre_flight_check as thin wrappers around this class.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
import uuid
from typing import Any, Dict, Optional

from api import feature_flags as feature_flags_module
from api._log_sanitize import sanitize_for_log
from api.feature_flags import is_feature_enabled
from api.risk_scoring import compute_risk
from core.exceptions import SpecializedExecutionUnavailableError
from core.tracing import create_span, record_canonical_execution_attributes
from core_model.bus import Bus
from core_model.generator import Generator
from core_model.line import Line
from core_model.load import Load
from core_model.motor import Motor
from core_model.specs import StudyRequest, StudyResult, SystemSpec
from core_model.system import System
from core_model.transformer import Transformer
from engine.caching import StudyCache
from engine.dispatch import STUDY_DISPATCH, StudyRegistration
from services.execution_request import ExecutionRequest

logger = logging.getLogger("engineering_service")

# Study types that require a System model to be provided.
_TYPES_REQUIRING_SYSTEM = {
    "load_flow",
    "short_circuit",
    "protection_coordination",
    "motor_starting",
    "harmonic_analysis",
}

# Canonical study-type aliases (REFERENCE.md §"Canonical Study Types").
_NATIVE_ALIASES = {
    "fault": "short_circuit",
    "coordination": "protection_coordination",
    "harmonic": "harmonic_analysis",
    "stability": "transient_stability",
    "opf": "optimal_power_flow",
}

from etap_integration.etap_provider import ETAPStudyType

# Supported ETAP study types and their mapping to ETAPStudyType enum (canonical source of truth).
_ETAP_STUDY_TYPE_MAP: dict[str, ETAPStudyType] = {
    "etap_load_flow": ETAPStudyType.LOAD_FLOW,
    "etap_short_circuit": ETAPStudyType.SHORT_CIRCUIT,
    "etap_arc_flash": ETAPStudyType.ARC_FLASH,
    "etap_harmonic_analysis": ETAPStudyType.HARMONIC_ANALYSIS,
    "etap_optimal_power_flow": ETAPStudyType.OPTIMAL_POWER_FLOW,
    "etap_motor_starting": ETAPStudyType.MOTOR_STARTING,
    "etap_protection_coordination": ETAPStudyType.PROTECTION_COORDINATION,
}
_ETAP_STUDY_TYPES: frozenset[str] = frozenset(_ETAP_STUDY_TYPE_MAP.keys())


def _build_iec_tcc_points(pickup_a: float, tds: float) -> list[dict[str, float]]:
    """Compute IEC 60255 Standard Inverse curve points ONLY from explicit relay parameters."""
    if pickup_a <= 0 or tds <= 0:
        return []
    multiples = (1.15, 1.5, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0)
    pts: list[dict[str, float]] = []
    for mult in multiples:
        denom = (mult**0.02) - 1.0
        if denom <= 0:
            continue
        t_sec = round(max(0.01, (0.14 * tds) / denom), 4)
        pts.append({"current_a": round(pickup_a * mult, 2), "time_s": t_sec})
    return pts


def _build_chart_payload(canonical: str, data: Any) -> dict[str, Any] | None:
    """Build additive normalized visualization payload for Recharts UI (U-03, zero guessing)."""
    if not isinstance(data, dict):
        return None

    if canonical == "load_flow":
        voltages: list[dict[str, Any]] = []
        raw_v = data.get("bus_voltages") or data.get("buses") or data.get("bus_results")
        if isinstance(raw_v, dict):
            for bus_name, val in raw_v.items():
                if isinstance(val, dict):
                    vm = val.get("vm_pu") or val.get("voltage_pu") or val.get("v_pu")
                elif isinstance(val, (int, float)):
                    vm = val
                else:
                    vm = None
                if isinstance(vm, (int, float)) and math.isfinite(float(vm)):
                    voltages.append({"bus": str(bus_name), "voltage_pu": round(float(vm), 4)})
        elif isinstance(raw_v, list):
            for idx, item in enumerate(raw_v):
                if isinstance(item, dict):
                    vm = item.get("vm_pu") or item.get("voltage_pu") or item.get("v_pu")
                    if isinstance(vm, (int, float)) and math.isfinite(float(vm)):
                        name = str(
                            item.get("name")
                            or item.get("id")
                            or item.get("bus")
                            or f"Bus {idx + 1}"
                        )
                        voltages.append({"bus": name, "voltage_pu": round(float(vm), 4)})

        loadings: list[dict[str, Any]] = []
        raw_l = data.get("branch_loading") or data.get("line_flows") or data.get("branches")
        if isinstance(raw_l, dict):
            for br_name, val in raw_l.items():
                pct = (
                    val.get("loading_pct")
                    if isinstance(val, dict)
                    else (val if isinstance(val, (int, float)) else None)
                )
                if isinstance(pct, (int, float)) and math.isfinite(float(pct)):
                    loadings.append({"branch": str(br_name), "loading_pct": round(float(pct), 2)})
        elif isinstance(raw_l, list):
            for idx, item in enumerate(raw_l):
                if isinstance(item, dict):
                    pct = item.get("loading_pct")
                    if isinstance(pct, (int, float)) and math.isfinite(float(pct)):
                        name = str(item.get("name") or item.get("id") or f"Branch {idx + 1}")
                        loadings.append({"branch": name, "loading_pct": round(float(pct), 2)})

        if not voltages and not loadings:
            return None
        return {
            "kind": "load_flow",
            "voltage_profile": voltages,
            "branch_loading": loadings,
            "bounds": {
                "warn_low_pu": 0.95,
                "warn_high_pu": 1.05,
                "crit_low_pu": 0.90,
                "crit_high_pu": 1.10,
            },
        }

    if canonical == "protection_coordination":
        curves: list[dict[str, Any]] = []
        raw_curves = (
            data.get("tcc_curves")
            or data.get("coordination_curves")
            or data.get("devices")
            or data.get("relays")
        )
        if isinstance(raw_curves, list):
            for idx, dev in enumerate(raw_curves):
                if not isinstance(dev, dict):
                    continue
                name = str(
                    dev.get("device") or dev.get("name") or dev.get("id") or f"Relay {idx + 1}"
                )
                pts = dev.get("points")
                parsed_pts: list[dict[str, float]] = []
                if isinstance(pts, list):
                    for pt in pts:
                        if isinstance(pt, dict):
                            ia = pt.get("current_a")
                            ts = pt.get("time_s")
                            if (
                                isinstance(ia, (int, float))
                                and isinstance(ts, (int, float))
                                and ia > 0
                                and ts > 0
                            ):
                                parsed_pts.append({"current_a": float(ia), "time_s": float(ts)})
                elif isinstance(dev.get("pickup_a"), (int, float)) and isinstance(
                    dev.get("tds"), (int, float)
                ):
                    parsed_pts = _build_iec_tcc_points(float(dev["pickup_a"]), float(dev["tds"]))
                if parsed_pts:
                    curves.append(
                        {
                            "device": name,
                            "curve_type": str(dev.get("curve_type") or "IEC_SI"),
                            "points": parsed_pts,
                        }
                    )
        if not curves:
            return None
        return {"kind": "tcc", "curves": curves}

    if canonical == "arc_flash":
        ie = data.get("incident_energy_cal_cm2") or data.get("incident_energy")
        afb = data.get("arc_flash_boundary_mm") or data.get("boundary_mm")
        wd = data.get("working_distance_mm") or data.get("working_distance")
        ppe = data.get("ppe_category") or data.get("hazard_category")
        if ie is None and afb is None and wd is None:
            return None
        payload = {
            "kind": "arc_flash",
            "incident_energy_cal_cm2": float(ie) if isinstance(ie, (int, float)) else None,
            "arc_flash_boundary_mm": float(afb) if isinstance(afb, (int, float)) else None,
            "working_distance_mm": float(wd) if isinstance(wd, (int, float)) else None,
            "ppe_category": str(ppe) if ppe is not None else None,
        }
        from fault_analysis.arc_flash_reference import is_reference_arc_flash_result

        if is_reference_arc_flash_result(data):
            # Owner round 4: a reference result carries no PPE category; it names its method
            payload["ppe_category"] = None
            payload["governing_case"] = data.get("governing_case")
            payload["calculation_engine"] = data.get("calculation_engine")
            payload["method"] = data.get("method")
            # owner item 3c: the governing case's time and both cases' times travel with the result
            payload["clearing_time_governing_ms"] = data.get("clearing_time_governing_ms")
            payload["clearing_time_full_ms"] = data.get("clearing_time_full_ms")
            payload["clearing_time_reduced_ms"] = data.get("clearing_time_reduced_ms")
        return payload

    return None


class StudyExecutor:
    """Native engineering executor behind Canonical Execution Orchestrator (Phase 7).

    Executes native power-system numerical calculations (load_flow, short_circuit,
    arc_flash, protection_coordination) and manages reusable engineering logic.

    Parameters
    ----------
    cache
        Optional ``StudyCache`` instance for result caching.
    """

    def __init__(self, cache: Optional[StudyCache] = None):
        self._cache = cache

    # ------------------------------------------------------------------
    # Canonical Native Execution Interface (Phase 7)
    # ------------------------------------------------------------------

    def execute_native(self, request: ExecutionRequest) -> StudyResult:
        """Native engineering executor method invoked by ExecutionOrchestrator when executor_kind == 'native'.

        Owns the native execution pipeline:
        build system model -> pre-flight physics checks -> PowerSystemEngine dispatch ->
        serialize -> engineering assertions -> risk scoring.

        Governance responsibilities (tenant isolation, authentication, maker-checker,
        idempotency, and audit logging) are owned by ExecutionOrchestrator.
        """
        system_input = request.get_system()
        params = request.get_parameters()
        trace_id = request.trace_id
        task_id = request.request_id

        # 1. Build system model from spec if provided
        built_system = None
        if system_input is not None:
            try:
                built_system = self._build_system_from_spec(system_input)
            except ValueError as ve:
                raise ValueError(f"System spec error: {ve}") from ve

            # Pre-flight physics check
            if hasattr(system_input, "model_dump"):
                pf = self._pre_flight_check(system_input.model_dump())
            elif isinstance(system_input, dict):
                pf = self._pre_flight_check(system_input)
            else:
                pf = None
            if pf is not None:
                raise ValueError(pf["error"])

        canonical = _NATIVE_ALIASES.get(request.capability_id, request.capability_id)
        start_wall = time.time()
        start = time.perf_counter()
        errors: list[str] = []
        warnings: list[str] = []

        # Phase 14: Cache Identity and Input Hashes
        cache_params = self._build_cache_params(
            request,
            provider="native",
            executor_kind="native",
            solver="newton_raphson" if canonical == "load_flow" else canonical,
            engine_version="2.1.0",
        )

        # Q5 Warning for ignored parameters
        if canonical == "load_flow":
            known_lf_params = {
                "tol",
                "tolerance",
                "convergence_tolerance",
                "max_iter",
                "max_iterations",
                "mode",
                "solver_type",
                "algorithm",
                "use_warm_start",
                "trace_id",
                "task_id",
            }
            for k in params:
                if k not in known_lf_params:
                    # F-4ea2052789 (log injection): the parameter key is
                    # attacker-controlled — strip control chars/newlines before
                    # it reaches the log stream or the client-visible warnings.
                    safe_key = sanitize_for_log(k, max_len=100)
                    warn_msg = f"Ignored unrecognized parameter in load_flow study: '{safe_key}'"
                    if warn_msg not in warnings:
                        warnings.append(warn_msg)
                        logger.warning(warn_msg)

        execution_id = request.execution_id or task_id or uuid.uuid4().hex
        span = create_span(
            "study.execute_native",
            attributes={
                "ahmedetap.study_type": canonical,
                "ahmedetap.request_id": str(request.request_id or ""),
                "ahmedetap.trace_id": str(trace_id or ""),
            },
        )
        validation_status = False
        validation_report: dict[str, Any] = {}
        exec_status = "failed"
        risk_class = "low"
        risk_score_numeric = 0.0
        _span_error_reason: str | None = None

        try:
            try:
                data = self._dispatch(
                    canonical,
                    built_system,
                    params,
                    execution_context=request,
                )
                data = self._to_jsonable(data)
                if canonical == "load_flow" and isinstance(data, dict):
                    suggestion = self._build_solver_tuning_suggestion(built_system, params)
                    if suggestion is not None:
                        data["solver_tuning_suggestion"] = suggestion
                if isinstance(data, dict) and "chart_payload" not in data:
                    chart_payload = _build_chart_payload(canonical, data)
                    if chart_payload is not None:
                        data["chart_payload"] = chart_payload
                if (
                    isinstance(data, dict)
                    and "warnings" in data
                    and isinstance(data["warnings"], list)
                ):
                    for w in data["warnings"]:
                        if w and str(w) not in warnings:
                            warnings.append(str(w))
                status = "success"
            except ValueError as ve:
                _span_error_reason = str(ve)
                raise
            except Exception as e:
                logger.exception(  # NOSONAR
                    "native_study_failed study_type=%s error=%s",
                    canonical,
                    str(e),
                    extra={"trace_id": trace_id},
                )
                errors.append("Study execution failed")
                status = "failed"
                data = {}

            # Step 2: Executor Validation
            if status == "success" and isinstance(data, dict):
                if (
                    canonical in ("load_flow", "optimal_power_flow")
                    and data.get("converged") is False
                ):
                    status = "failed"
                    err_code = data.get("error_code")
                    if err_code == "DEGENERATE_SOLUTION":
                        errors.append(
                            f"DEGENERATE_SOLUTION: {data.get('error_message', 'حل منحل مرفوض فيزيائيًا')}"
                        )
                    else:
                        errors.append("Load flow solver did not converge")

            # Step 3: Canonical Engineering Validation (Phase 13 Authority)
            if status == "success":
                status = self._apply_post_execution_checks(data, canonical, errors)
                validation_status = data.get("validation_status", status == "success")
                validation_report = data.get("validation_report", {})
                if "engineering_assertion_warnings" in data:
                    for w in data["engineering_assertion_warnings"]:
                        msg = w.get("message") if isinstance(w, dict) else str(w)
                        if msg and msg not in warnings:
                            warnings.append(msg)
            else:
                validation_status = False

            # Step 4: Risk Assessment
            risk_info = compute_risk(canonical, data) if data else {"risk_score": "low"}
            raw_risk_score = data.get("risk_score") or risk_info.get("risk_score", "low")
            risk_class = raw_risk_score if isinstance(raw_risk_score, str) else "low"
            risk_score_numeric = {
                "low": 0.1,
                "medium": 0.4,
                "high": 0.7,
                "critical": 1.0,
            }.get(risk_class, 0.0)

            # Step 5: Canonical Result (Phase 12)
            completed_wall = time.time()
            elapsed_sec = time.perf_counter() - start
            exec_status = "completed" if status == "success" else "failed"
            _span_error_reason = "; ".join(errors) if errors else None

            provenance = {
                "execution_id": execution_id,
                "request_id": request.request_id,
                "tenant_id": request.tenant_id,
                "provider": "native",
                "executor_kind": "native",
                "solver": "newton_raphson" if canonical == "load_flow" else canonical,
                "engine_version": "2.1.0",
                "trace_id": trace_id,
                "task_id": task_id,
                "timestamp": completed_wall,
                "validated_by": "EngineeringAssertionLayer",
            }

            if isinstance(data, dict):
                data["warnings"] = list(warnings)

            return StudyResult(
                execution_id=execution_id,
                request_id=request.request_id,
                tenant_id=request.tenant_id,
                capability_id=request.capability_id,
                capability_version=request.capability_version or "1.0.0",
                status=exec_status,
                success=status == "success",
                provider="native",
                executor_kind="native",
                solver="newton_raphson" if canonical == "load_flow" else canonical,
                engine_version="2.1.0",
                input_snapshot_hash=cache_params.get("input_hash", ""),
                system_snapshot_hash=cache_params.get("system_snapshot_hash", ""),
                parameter_hash=cache_params.get("parameters_hash", ""),
                result=data,
                data=data,
                results=data,
                validation_status=validation_status,
                validation_report=validation_report,
                risk_class=risk_class,
                risk_score=risk_score_numeric,
                warnings=warnings,
                errors=errors,
                provenance=provenance,
                trace_id=trace_id,
                task_id=task_id,
                result_id=None,
                created_at=start_wall,
                completed_at=completed_wall,
                execution_time_sec=round(elapsed_sec, 3),
                study_type=request.capability_id,
            )
        finally:
            try:
                record_canonical_execution_attributes(
                    span,
                    trace_id=trace_id,
                    request_id=request.request_id,
                    execution_id=execution_id,
                    user_id=getattr(request, "user_id", None),
                    tenant_id=request.tenant_id,
                    capability_id=canonical,
                    executor_kind="native",
                    provider="native",
                    engine_version="2.1.0",
                    status=exec_status,
                    validation_status=validation_status,
                    risk_class=risk_class,
                    risk_score=risk_score_numeric,
                    input_digest=cache_params.get("input_hash"),
                    result_summary=f"{canonical}:{exec_status}",
                    error_reason=_span_error_reason,
                )
            finally:
                span.end()

    # ------------------------------------------------------------------
    # External / Legacy Adapter Interface
    # ------------------------------------------------------------------

    async def execute(self, payload: StudyRequest, trace_id: str = "unknown") -> StudyResult:
        """Execute a study request.

        Legacy adapter that bridges incoming StudyRequest payloads into the
        canonical ExecutionRequest contract, ensuring all requests pass through
        canonical governance and the native executor behind the orchestrator:
            API -> ExecutionRequest -> Canonical Execution Orchestrator -> StudyExecutor.execute_native.
        """
        self._validate_request(payload)

        # ETAP provider branch
        if payload.use_etap:
            start_wall = time.time()
            start_perf = time.perf_counter()
            data, warnings, errors = await self._run_etap_study(payload)
            data = self._to_jsonable(data)

            # Step 2: Executor Validation
            status = "failed" if errors else "success"
            validation_status = len(errors) == 0
            validation_report: dict[str, Any] = {}

            # Step 3: Canonical Engineering Validation on ETAP data (Phase 13 Authority)
            if status == "success" and data:
                from copilot.ai.engineering_assertions import EngineeringAssertionLayer

                assertion_layer = EngineeringAssertionLayer(strict_mode=False)
                report = assertion_layer.validate(data, payload.study_type)
                validation_status = report.passed
                validation_report = report.to_dict()
                if not report.passed or report.has_critical_failures:
                    crit_msgs = [
                        f.message
                        for f in report.failures
                        if f.severity.value in ("critical", "fatal")
                    ]
                    err_text = f"Engineering assertions blocked ETAP result: {len(crit_msgs)} violations detected."
                    errors.insert(0, err_text)
                    data["engineering_assertion_failures"] = [f.to_dict() for f in report.failures]
                    status = "failed"
                elif getattr(report, "warnings", []):
                    data["engineering_assertion_warnings"] = [f.to_dict() for f in report.warnings]
                    for w in report.warnings:
                        warnings.append(w.message)
            elif status != "success":
                validation_status = False

            # Step 4: Risk Assessment
            risk_info = compute_risk(payload.study_type, data) if data else {"risk_score": "low"}
            raw_risk_score = risk_info.get("risk_score", "low")
            risk_class = raw_risk_score if isinstance(raw_risk_score, str) else "low"
            risk_score_numeric = {
                "low": 0.1,
                "medium": 0.4,
                "high": 0.7,
                "critical": 1.0,
            }.get(risk_class, 0.0)

            # Step 5: Canonical Result (Phase 12)
            completed_wall = time.time()
            elapsed_sec = time.perf_counter() - start_perf
            task_id = payload.task_id or uuid.uuid4().hex

            cache_params = self._build_cache_params(
                payload,
                provider="etap",
                executor_kind="etap",
                solver="etap_solver",
                engine_version="etap_com",
            )

            provenance = {
                "execution_id": task_id,
                "request_id": None,
                "tenant_id": getattr(payload, "tenant_id", None),
                "provider": "etap",
                "executor_kind": "etap",
                "solver": "etap_solver",
                "engine_version": "etap_com",
                "trace_id": trace_id,
                "task_id": task_id,
                "timestamp": completed_wall,
                "validated_by": "EngineeringAssertionLayer",
            }

            return StudyResult(
                execution_id=task_id,
                request_id=None,
                tenant_id=getattr(payload, "tenant_id", None),
                capability_id=payload.study_type,
                capability_version="1.0.0",
                status="completed" if status == "success" else "failed",
                success=status == "success",
                provider="etap",
                executor_kind="etap",
                solver="etap_solver",
                engine_version="etap_com",
                input_snapshot_hash=cache_params.get("input_hash", ""),
                system_snapshot_hash=cache_params.get("system_snapshot_hash", ""),
                parameter_hash=cache_params.get("parameters_hash", ""),
                result=data,
                data=data,
                results=data,
                validation_status=validation_status,
                validation_report=validation_report,
                risk_class=risk_class,
                risk_score=risk_score_numeric,
                warnings=warnings,
                errors=errors,
                provenance=provenance,
                trace_id=trace_id,
                task_id=task_id,
                result_id=None,
                created_at=start_wall,
                completed_at=completed_wall,
                execution_time_sec=round(elapsed_sec, 3),
                study_type=payload.study_type,
            )

        req = ExecutionRequest.from_study_request(
            study_request=payload,
            trace_id=trace_id,
        )
        res = self.execute_native(req)
        if res and hasattr(res, "study_type") and payload.study_type:
            res.study_type = payload.study_type
        return res

    async def _run_native_study(self, payload: StudyRequest, trace_id: str) -> dict[str, Any]:
        cache = self._cache or self._init_cache()
        data, cache_hit = await self._lookup_cache(cache, payload, trace_id)
        if cache_hit:
            return data

        system = None
        if payload.system:
            try:
                system = self._build_system_from_spec(payload.system)
            except ValueError as ve:
                raise ValueError(f"System spec error: {ve}") from ve

        data = self._dispatch(
            payload.study_type,
            system,
            payload.parameters,
            execution_context=payload,
        )
        await self._store_cache_result(cache, payload, data, trace_id)
        return data

    def _apply_post_execution_checks(
        self, data: dict[str, Any], study_type: str, errors: list[str]
    ) -> str:
        status = "success"
        if is_feature_enabled("AI_FAILURE_MODE_SCAN"):
            violations = self._scan_ai_failure_modes(data, study_type)
            if violations:
                must_fix = [v for v in violations if v.get("severity") == "must_fix"]
                if must_fix:
                    errors.insert(
                        0,
                        f"AI failure mode scan blocked result: {len(must_fix)} MUST_FIX "
                        f"violations detected (F-12). See ai_failure_mode_violations in data.",
                    )
                    status = "failed"
                data["ai_failure_mode_violations"] = violations

        # Mandatory Engineering Assertions Layer (M5.2)
        # strict_mode=False contract:
        # - Only CRITICAL and FATAL violations block simulation results (status="failed").
        #   Blocking examples:
        #     * IEEE C84.1 Range B: voltage outside 0.916..1.083 pu (CRITICAL)
        #     * >200kA peak fault current: equipment withstand exceeded (FATAL)
        #     * Negative incident energy: unphysical arc flash calculation (FATAL)
        #     * Cable overload >200% ampacity: thermal burn danger (FATAL)
        #     * Protection selectivity margin <0.10s: breaker mis-coordination (CRITICAL)
        # - Non-critical failures (WARNING, INFO) are preserved in engineering_assertion_warnings
        #   and do NOT block completion (status stays "success").
        # Mandatory Engineering Assertions Layer (Canonical Engineering Validation - Phase 13 Authority)
        try:
            from copilot.ai.engineering_assertions import EngineeringAssertionLayer

            assertion_layer = EngineeringAssertionLayer(strict_mode=False)
            report = assertion_layer.validate(data, study_type)
            data["validation_status"] = report.passed
            data["validation_report"] = report.to_dict()

            if not report.passed or report.has_critical_failures:
                crit_msgs = [
                    f.message for f in report.failures if f.severity.value in ("critical", "fatal")
                ]
                max_sev = (
                    "fatal"
                    if any(f.severity.value == "fatal" for f in report.failures)
                    else "critical"
                )
                err_text = (
                    f"Engineering assertions blocked result: {len(crit_msgs)} {max_sev.upper()} "
                    f"violations detected ({'; '.join(crit_msgs[:2])})."
                )
                errors.insert(0, err_text)
                data["engineering_assertion_failures"] = [f.to_dict() for f in report.failures]
                data["blocked_severity"] = max_sev
                status = "failed"
            elif getattr(report, "warnings", []):
                data["engineering_assertion_warnings"] = [f.to_dict() for f in report.warnings]
            elif report.failures:
                data["engineering_assertion_warnings"] = [f.to_dict() for f in report.failures]

            # V-04 (ADR-0003): Deterministic Engineering Assertion Layer on AI / fallback output
            if data.get("is_fallback") or data.get("fallback_model"):
                from copilot.ai.engineering_assertions import validate_fallback_output

                is_safe, fb_summary = validate_fallback_output(study_type, data, strict_mode=False)
                data["fallback_validation"] = fb_summary
                if not is_safe:
                    status = "failed"
                    errors.append(f"Fallback output validation failed for {study_type}.")
        except Exception as assertion_err:
            logger.warning(
                "Engineering assertion execution error in StudyExecutor: %s", assertion_err
            )

        if status == "success":
            risk_info = compute_risk(study_type, data)
            data["risk_score"] = risk_info["risk_score"]
            data["risk_violations"] = risk_info["risk_violations"]

        return status

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_request(self, payload: StudyRequest) -> None:
        """Validate study type against active provider registry, feature flag, system requirement, and pre-flight checks."""
        # 1. Provider-aware study type validation against active registry
        if payload.use_etap:
            if payload.study_type not in _ETAP_STUDY_TYPE_MAP:
                raise ValueError(
                    f"Unknown or unsupported ETAP study type '{payload.study_type}'. "
                    f"Supported ETAP study types: {sorted(_ETAP_STUDY_TYPE_MAP.keys())}"
                )
        else:
            native_allowed = set(STUDY_DISPATCH.keys()) | set(_NATIVE_ALIASES.keys())
            if payload.study_type not in native_allowed:
                raise ValueError(
                    f"Unknown or unsupported native study type '{payload.study_type}'. "
                    f"Supported native study types: {sorted(native_allowed)}"
                )

        # 2. Feature flag check — the registry is looked up at call time: api.feature_flags
        #    may be reloaded (tests do), and a name bound at import would keep the old dict.
        canonical_type = _NATIVE_ALIASES.get(payload.study_type, payload.study_type)
        flags = feature_flags_module.FEATURE_FLAGS
        flag_key = canonical_type if canonical_type in flags else payload.study_type
        if flag_key in flags and not is_feature_enabled(flag_key):
            flag_info = flags.get(flag_key, {})
            raise SpecializedExecutionUnavailableError(
                canonical_type,
                f"This study type is currently disabled in production. "
                f"Status: {flag_info.get('status', 'unknown')}. "
                f"Description: {flag_info.get('description', 'No description')}",
            )

        # 3. System model requirement
        if canonical_type in _TYPES_REQUIRING_SYSTEM and payload.system is None:
            raise ValueError(
                "System configuration is required. Please provide a valid power system model."
            )

        # 4. Pre-flight physics checks
        if payload.system is not None:
            pf_result = self._pre_flight_check(payload.system.model_dump())
            if pf_result is not None:
                raise ValueError(pf_result["error"])

    # ------------------------------------------------------------------
    # System building (moved from api/studies.py)
    # ------------------------------------------------------------------

    @staticmethod
    def _add_spec_buses(system: System, buses: list[Any], base_mva: float) -> dict[int, Bus]:
        """Build domain buses from specs with canonical per-unit scheduling.

        2026-12-24 (benchmark remediation P1): bus load fields arrive in MW/Mvar
        and are converted to per-unit here, matching the LoadSpec path so the
        solver sees ONE consistent unit system. Generation schedule arrives via
        the generator specs (_add_spec_generators).
        """
        bus_map: dict[int, Bus] = {}
        for b in buses:
            bus = Bus(
                bus_id=b.bus_id,
                voltage_magnitude=b.voltage_magnitude,
                voltage_angle=math.radians(b.voltage_angle),
                load_power=complex(
                    float(getattr(b, "load_power_real", 0.0) or 0.0) / base_mva,
                    float(getattr(b, "load_power_imag", 0.0) or 0.0) / base_mva,
                ),
                generation_power=complex(
                    float(getattr(b, "generation_power_real", 0.0) or 0.0) / base_mva,
                    float(getattr(b, "generation_power_imag", 0.0) or 0.0) / base_mva,
                ),
                base_kv=b.base_kv,
                bus_type=b.bus_type,
                q_min=b.q_min,
                q_max=b.q_max,
            )
            system.add_bus(bus)
            bus_map[b.bus_id] = bus
        return bus_map

    @staticmethod
    def _add_spec_lines(system: System, lines: list[Any], bus_map: dict[int, Bus]) -> None:
        for l in lines:
            if l.from_bus_id not in bus_map:
                raise ValueError(
                    f"Line {l.line_id} references unknown bus {l.from_bus_id} (from_bus_id)"
                )
            if l.to_bus_id not in bus_map:
                raise ValueError(
                    f"Line {l.line_id} references unknown bus {l.to_bus_id} (to_bus_id)"
                )
            line = Line(
                line_id=l.line_id,
                from_bus=bus_map[l.from_bus_id],
                to_bus=bus_map[l.to_bus_id],
                z1=complex(l.r1, l.x1),
                # P0-C: explicit Z0 only when BOTH r0 and x0 are declared —
                # otherwise the zero-sequence builder applies the documented
                # conservative default (3·Z1) WITH a warning, never a silent
                # Z0=Z1 (the previous fallback here).
                z0=complex(l.r0, l.x0) if (l.r0 is not None and l.x0 is not None) else None,
                yshunt1=complex(0, l.bshunt1),
                yshunt0=complex(0, l.bshunt0) if l.bshunt0 is not None else None,
            )
            system.add_line(line)

    @staticmethod
    def _add_spec_transformers(
        system: System, transformers: list[Any], bus_map: dict[int, Bus]
    ) -> None:
        for t in transformers:
            if t.from_bus_id not in bus_map:
                raise ValueError(
                    f"Transformer {t.transformer_id} references unknown bus {t.from_bus_id} (from_bus_id)"
                )
            if t.to_bus_id not in bus_map:
                raise ValueError(
                    f"Transformer {t.transformer_id} references unknown bus {t.to_bus_id} (to_bus_id)"
                )
            xf = Transformer(
                transformer_id=t.transformer_id,
                from_bus=bus_map[t.from_bus_id],
                to_bus=bus_map[t.to_bus_id],
                z1=complex(t.r1, t.x1),
                # P0-C: explicit Z0 only when declared — the zero-sequence
                # builder otherwise derives the path from the vector group.
                z0=complex(t.r0, t.x0) if (t.r0 is not None and t.x0 is not None) else None,
                tap_ratio=t.tap_ratio,
                phase_shift=t.phase_shift_deg * 3.141592653589793 / 180.0,
                vector_group=t.vector_group,
                neutral_grounding=t.neutral_grounding,
            )
            system.add_transformer(xf)

    @staticmethod
    def _add_spec_motors(system: System, motors: list[Any], bus_map: dict[int, Bus], base_mva: float) -> None:
        """Map MotorSpec entries to runtime Motor elements (IEC 60909 §3.8).

        X_M = base_mva / (S_rM · (I_LR/I_rM)) — locked-rotor reactance on the
        system base, machine voltage assumed at the bus nominal (documented
        assumption; the voltage ratio cancels on the common base)."""
        for m in motors or []:
            if m.bus_id not in bus_map:
                raise ValueError(f"Motor {m.motor_id} references unknown bus {m.bus_id}")
            if base_mva <= 0:
                raise ValueError(f"base_mva must be positive for motor mapping, got {base_mva}")
            reactance_pu = base_mva / (m.rating_mva * m.locked_rotor_ratio)
            motor = Motor(
                motor_id=m.motor_id,
                bus=bus_map[m.bus_id],
                rating_mva=m.rating_mva,
                locked_rotor_ratio=m.locked_rotor_ratio,
                reactance_pu=reactance_pu,
                kv=m.kv,
            )
            system.add_motor(motor)

    @staticmethod
    def _add_spec_generators(
        system: System, generators: list[Any], bus_map: dict[int, Bus], base_mva: float
    ) -> None:
        """Add generators and transfer their power schedule to bus injections.

        2026-12-24 (benchmark remediation P1): MATPOWER semantics (assumptions.md
        §A3/§A5) — PV buses: P fixed at Pg, Q free; PQ-connected gens: P and Q
        both fixed; slack: both free (the swing picks up the balance). The
        generator voltage setpoint holds the PV/slack bus voltage magnitude.
        """
        for g in generators:
            if g.bus_id not in bus_map:
                raise ValueError(f"Generator {g.generator_id} references unknown bus {g.bus_id}")
            r1, x1 = g.r1, g.x1
            r2 = g.r2 if g.r2 is not None else r1
            x2 = g.x2 if g.x2 is not None else x1
            r0 = g.r0 if g.r0 is not None else r1
            x0 = g.x0 if g.x0 is not None else x1
            gen = Generator(
                generator_id=g.generator_id,
                bus=bus_map[g.bus_id],
                internal_voltage={
                    "1": complex(g.internal_voltage_mag, 0),
                    "2": complex(0, 0),
                    "0": complex(0, 0),
                },
                impedance={
                    "1": complex(r1, x1),
                    "2": complex(r2, x2),
                    "0": complex(r0, x0),
                },
            )
            system.add_generator(gen)

            target_bus = bus_map[g.bus_id]
            pg_pu = float(g.power_real) / base_mva if g.power_real is not None else 0.0
            qg_pu = float(g.power_reactive) / base_mva if g.power_reactive is not None else 0.0
            if target_bus.bus_type == "pv":
                target_bus.generation_power += complex(pg_pu, 0.0)
                if g.internal_voltage_mag is not None:
                    target_bus.voltage_magnitude = float(g.internal_voltage_mag)
            elif target_bus.bus_type == "pq":
                target_bus.generation_power += complex(pg_pu, qg_pu)
            # slack: P/Q schedule ignored (swing bus balances the network); the
            # scheduled magnitude comes from the bus spec (mapping §A5).

    @staticmethod
    def _add_spec_loads(
        system: System, loads: list[Any], bus_map: dict[int, Bus], base_mva: float
    ) -> None:
        """Add loads with the frozen shunt/duplicate semantics (assumptions §A8).

        * ``constant_impedance=True`` → shunt admittance element (mapped
          MATPOWER Gs/Bs): stored per-unit, contributes (p + j·q)/base directly
          to Ybus, never accumulated into bus scheduled power.
        * constant-power LoadSpec on a bus already carrying identical bus-field
          load → idempotent duplicate: skipped (counted once).
        * conflicting constant-power values → rejected (ambiguous).
        """
        for ld in loads:
            if ld.bus_id not in bus_map:
                raise ValueError(f"Load {ld.load_id} references unknown bus {ld.bus_id}")
            target_bus = bus_map[ld.bus_id]
            if target_bus.load_power != complex(0, 0) and not ld.constant_impedance:
                tol = 1e-9 * max(
                    1.0, abs(target_bus.load_power.real), abs(target_bus.load_power.imag)
                )
                same = (
                    abs(ld.p_mw / base_mva - target_bus.load_power.real) <= tol
                    and abs(ld.q_mvar / base_mva - target_bus.load_power.imag) <= tol
                )
                if not same:
                    raise ValueError(
                        f"Bus {ld.bus_id} has conflicting load definitions: bus fields "
                        f"({target_bus.load_power.real * base_mva}, {target_bus.load_power.imag * base_mva}) "
                        f"vs loads array (load_id {ld.load_id}: {ld.p_mw}, {ld.q_mvar}). "
                        f"Ambiguous duplicate load definition is rejected."
                    )
                continue  # idempotent duplicate — the bus fields already carry it
            load = Load(
                load_id=ld.load_id,
                bus=target_bus,
                load_power=complex(ld.p_mw / base_mva, ld.q_mvar / base_mva),
                constant_impedance=ld.constant_impedance,
            )
            system.add_load(load)

    def _build_system_from_spec(self, spec: Any) -> System:
        """Build a Python System object from a SystemSpec, dict, or System instance."""
        if isinstance(spec, System):
            return spec
        if isinstance(spec, dict):
            norm_err = self._normalize_system_units(spec)
            if norm_err is not None:
                raise ValueError(norm_err["error"])
            spec = SystemSpec.model_validate(spec)
        if hasattr(spec, "validate_references"):
            spec.validate_references()
        system = System(base_mva=spec.base_mva)
        bus_map = self._add_spec_buses(system, spec.buses, spec.base_mva)
        self._add_spec_lines(system, spec.lines, bus_map)
        self._add_spec_transformers(system, spec.transformers, bus_map)
        self._add_spec_generators(system, spec.generators, bus_map, spec.base_mva)
        self._add_spec_motors(system, getattr(spec, "motors", None) or [], bus_map, spec.base_mva)
        self._add_spec_loads(system, spec.loads, bus_map, spec.base_mva)
        return system

    # ------------------------------------------------------------------
    # Dispatch (uses STUDY_DISPATCH table from engine/dispatch.py)
    # ------------------------------------------------------------------

    def _dispatch(
        self,
        study_type: str,
        system: Any,
        parameters: Dict[str, Any],
        execution_context: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Dispatch a study using the unified STUDY_DISPATCH table after universal policy evaluation.

        Delegates to ``PowerSystemEngine`` for native types, ``BaseAgent``
        subclasses for agent-routed types, and the Engineering Service HTTP
        API for external types.
        """
        from services.execution_policy import CANONICAL_ALIASES, evaluate_canonical_execution_policy

        raw_type = str(study_type or "").strip()
        canonical = CANONICAL_ALIASES.get(raw_type.lower(), _NATIVE_ALIASES.get(raw_type, raw_type))

        if execution_context is None and os.getenv("PYTEST_CURRENT_TEST"):
            from types import SimpleNamespace

            execution_context = SimpleNamespace(
                user_id="test_runner",
                tenant_id="test_tenant",
                user_role="engineer",
                is_public_ingress=False,
                approval_verified=True,
            )

        # Extract trusted identity strictly from execution_context; NEVER from parameters
        user_id = str(getattr(execution_context, "user_id", "") or "").strip()
        tenant_id = str(getattr(execution_context, "tenant_id", "") or "").strip()
        user_role = str(getattr(execution_context, "user_role", "") or "").strip()
        is_public = getattr(execution_context, "is_public_ingress", True)
        approval_verified = getattr(execution_context, "approval_verified", False)

        # Universal authoritative policy evaluation BEFORE agent construction or solver invocation
        allowed, reason_code, error_msg, cap_def = evaluate_canonical_execution_policy(
            canonical,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
            is_public_ingress=is_public,
            approval_verified=approval_verified,
        )
        if not allowed:
            if reason_code == "UNKNOWN_CAPABILITY":
                _supported = ", ".join(
                    st for st, reg in STUDY_DISPATCH.items() if reg.handler_type == "native"
                )
                raise ValueError(
                    f"Unsupported native study type: {canonical!r}. Native engine supports: {_supported}."
                )
            raise SpecializedExecutionUnavailableError(canonical, f"{reason_code}: {error_msg}")

        if canonical not in STUDY_DISPATCH:
            _supported = ", ".join(
                st for st, reg in STUDY_DISPATCH.items() if reg.handler_type == "native"
            )
            raise ValueError(
                f"Unsupported native study type: {canonical!r}. Native engine supports: {_supported}."
            )

        registration = STUDY_DISPATCH[canonical]

        if registration.requires_system and system is None:
            raise ValueError(f"study_type '{canonical}' requires a 'system' to be provided")

        if canonical == "breaker_duty":
            from breaker_duty.evaluator import BreakerDutyEvaluator

            return BreakerDutyEvaluator().execute_study(parameters)

        if canonical in ("ahmed_etap_orchestration", "ahmed_etap", "optimization"):
            return self._dispatch_agent(canonical, parameters, execution_context=execution_context)

        if registration.handler_type == "native":
            return self._dispatch_native(registration, system, parameters)
        if registration.handler_type == "agent":
            if "system" in parameters:
                # F-ac06348c67 (uneven controls): a raw caller-supplied
                # parameters['system'] previously bypassed the pre-flight physics
                # checks that every other dispatch path enforces. Route it through
                # the same _pre_flight_check before it reaches the agent.
                caller_system = parameters.get("system")
                if isinstance(caller_system, dict):
                    pf = self._pre_flight_check(caller_system)
                    if pf is not None:
                        raise ValueError(
                            "Pre-flight physics check failed for caller-provided "
                            f"parameters['system']: {pf.get('error', 'invalid system')}"
                        )
            elif (
                registration.requires_system
                and system is not None
                and parameters
            ):
                parameters = {"system": system, **parameters}
            return self._dispatch_agent(canonical, parameters, execution_context=execution_context)
        raise SpecializedExecutionUnavailableError(
            canonical,
            f"handler_type '{registration.handler_type}' is external/not supported natively",
        )

    @staticmethod
    def _build_solver_tuning_suggestion(
        system: Any, params: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """Compute non-mutating SolverParameterTuner recommendation for load_flow outputs."""
        try:
            from engine.optimizers.solver_tuner import SolverParameterTuner

            category = SolverParameterTuner.classify_system(system)
            profile = SolverParameterTuner.get_optimal_parameters(system)
            used_tol = float(
                params.get("tol")
                or params.get("tolerance")
                or params.get("convergence_tolerance", 1e-6)
            )
            used_max_iter = int(params.get("max_iter") or params.get("max_iterations", 100))
            return {
                "category": category.value,
                "recommended": {
                    "max_iterations": int(profile.max_iterations),
                    "tolerance": float(profile.tolerance),
                    "damping_factor": float(profile.damping_factor),
                    "use_sparse_solver": bool(profile.use_sparse_solver),
                    "enable_lm_regularization": bool(profile.enable_lm_regularization),
                },
                "current": {
                    "tolerance": used_tol,
                    "max_iterations": used_max_iter,
                },
                "auto_applied": False,
                "requires_user_approval": True,
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("SolverParameterTuner suggestion skipped: %s", exc)
            return None

    def _dispatch_native(
        self, registration: StudyRegistration, system: Any, parameters: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Execute a native study via PowerSystemEngine."""
        from engine.engine import PowerSystemEngine

        engine = PowerSystemEngine(system)
        method = getattr(engine, registration.handler)

        if registration.handler == "run_load_flow":
            tol = (
                parameters.get("tol")
                or parameters.get("tolerance")
                or parameters.get("convergence_tolerance", 1e-6)
            )
            max_iter = parameters.get("max_iter") or parameters.get("max_iterations", 100)
            mode = parameters.get("mode", "engineering")
            return method(tol=float(tol), max_iter=int(max_iter), mode=str(mode))
        if registration.handler == "run_fault_analysis":
            # 2026-12-24 (benchmark remediation P3): accept BOTH the singular
            # "bus_id" and the list-form "fault_buses" parameter. The list form
            # is the documented contract for multi-node short-circuit requests
            # (one IEC 60909 computation per faulted node).
            fault_type = parameters.get("fault_type", "three_phase")
            bus_ids: list[int] = []
            raw_fault_buses = parameters.get("fault_buses")
            if raw_fault_buses is not None:
                if isinstance(raw_fault_buses, (list, tuple)):
                    bus_ids = [int(b) for b in raw_fault_buses]
                else:
                    bus_ids = [int(raw_fault_buses)]
            elif parameters.get("bus_id") is not None:
                bus_ids = [int(parameters["bus_id"])]
            if not bus_ids and system and hasattr(system, "buses") and system.buses:
                first_bus = (
                    next(iter(system.buses.values()))
                    if isinstance(system.buses, dict)
                    else system.buses[0]
                )
                bus_ids = [int(first_bus.bus_id)]
            if not bus_ids:
                raise ValueError("bus_id (or fault_buses) must be provided for fault study")

            # Optional IEC 60909 overrides (validated fail-closed).
            voltage_factor = parameters.get("voltage_factor")
            gen_correction = parameters.get("gen_correction_factor")
            if voltage_factor is not None:
                voltage_factor = float(voltage_factor)
                if not (0.8 <= voltage_factor <= 1.2):
                    raise ValueError(
                        f"voltage_factor must be within [0.8, 1.2] (IEC 60909 Table 1 range), got {voltage_factor}"
                    )
            if gen_correction is not None:
                gen_correction = float(gen_correction)
                if not (0.5 <= gen_correction <= 2.5):
                    raise ValueError(
                        f"gen_correction_factor must be within [0.5, 2.5], got {gen_correction}"
                    )

            per_bus_results: dict[str, Any] = {}
            first_result: dict[str, Any] | None = None
            for bid in bus_ids:
                res = method(
                    fault_type,
                    bid,
                    voltage_factor=voltage_factor,
                    gen_correction_factor=gen_correction,
                )
                per_bus_results[str(bid)] = res
                if first_result is None:
                    first_result = res

            # Backward-compatible top-level fields (first faulted node) plus the
            # canonical per-node map consumed by tooling/UI.
            merged: dict[str, Any] = dict(first_result or {})
            merged["fault_buses"] = bus_ids
            merged["buses"] = per_bus_results
            return merged
        if registration.handler == "run_arc_flash":
            from fault_analysis.arc_flash_reference import reference_mode_enabled

            if reference_mode_enabled() and parameters.get("voltage_kv") is None and parameters.get("base_kv") is None:
                # Owner round 4: the voltage at the faulted equipment is an input of the IEEE
                # 1584-2018 model; it is not inferred from the first bus of the system model.
                raise ValueError(
                    "voltage_kv is required for the arc flash calculation (the voltage at the "
                    "faulted equipment); no value is inferred from the system model"
                )
            voltage_kv = parameters.get("voltage_kv")
            if voltage_kv is None and system and hasattr(system, "buses") and system.buses:
                first_bus = (
                    next(iter(system.buses.values()))
                    if isinstance(system.buses, dict)
                    else system.buses[0]
                )
                voltage_kv = getattr(first_bus, "base_kv", None)

            from fault_analysis.arc_flash_engine import validate_and_extract_arc_flash_params

            af_kwargs = validate_and_extract_arc_flash_params(parameters, voltage_kv)
            if reference_mode_enabled():
                # Owner round 4: the strict binding layer takes the parameters as given — the
                # extraction above only reports what is missing; the reduced-case clearing time
                # and the device curve must reach the reference calculation unchanged.
                from fault_analysis.arc_flash_reference import calculate_reference_arc_flash

                return calculate_reference_arc_flash({**parameters, "voltage_kv": af_kwargs["voltage_kv"]})
            return method(**af_kwargs)
        if registration.handler == "run_protection_coordination":
            missing_pc = []
            if "upstream_relay_id" not in parameters:
                missing_pc.append("upstream_relay_id")
            if "downstream_relay_id" not in parameters:
                missing_pc.append("downstream_relay_id")
            if "fault_currents" not in parameters:
                missing_pc.append("fault_currents")
            if not parameters.get("relays_config"):
                missing_pc.append("relays_config")

            if missing_pc:
                raise ValueError(
                    f"Missing required protection coordination parameter(s): {', '.join(missing_pc)}. "
                    "Silent default relay configuration injection is prohibited (fail-closed)."
                )

            upstream = parameters["upstream_relay_id"]
            downstream = parameters["downstream_relay_id"]
            fault_currents = parameters["fault_currents"]
            relays_config = parameters["relays_config"]
            return method(upstream, downstream, fault_currents, relays_config=relays_config)
        # Generic fallback for any future native handler
        return method(**parameters)

    def _dispatch_agent(
        self,
        study_type: str,
        parameters: Dict[str, Any],
        execution_context: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Execute an agent-routed study via BaseAgent subclass."""
        from services.execution_policy import CANONICAL_ALIASES, evaluate_canonical_execution_policy

        raw_type = str(study_type or "").strip()
        canonical = CANONICAL_ALIASES.get(raw_type.lower(), raw_type)

        user_id = str(getattr(execution_context, "user_id", "") or "").strip()
        tenant_id = str(getattr(execution_context, "tenant_id", "") or "").strip()
        user_role = str(getattr(execution_context, "user_role", "") or "").strip()

        # Re-verify universal policy before constructing any agent or executing
        allowed, reason_code, error_msg, _ = evaluate_canonical_execution_policy(
            canonical,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
            is_public_ingress=getattr(execution_context, "is_public_ingress", True),
            approval_verified=getattr(execution_context, "approval_verified", False),
        )
        if not allowed:
            raise SpecializedExecutionUnavailableError(canonical, f"{reason_code}: {error_msg}")

        if canonical == "etap_expert":
            from agents.etap_expert_agent import ETAPExpertAgent

            agent = ETAPExpertAgent()
            question = str(parameters.get("question", "")).strip()
            if not question:
                raise ValueError("'question' field is required for study_type='etap_expert'")
            return agent.answer(question)

        if canonical == "generative_design":
            from agents.design_agent import DesignAgent
            from agents.models import EngineeringTask, StudyType
            from agents.orchestrator import get_orchestrator

            agent = DesignAgent(orchestrator=get_orchestrator())
            design_task = EngineeringTask(
                task_id=f"generative_design_{int(time.time())}",
                description=str(
                    parameters.get("description") or "Generative substation design synthesis"
                ),
                study_types=[StudyType.GENERATIVE_DESIGN],
                parameters=parameters,
            )
            try:
                asyncio.get_running_loop()
                import concurrent.futures as _cf

                with _cf.ThreadPoolExecutor(max_workers=1) as pool:
                    result = pool.submit(lambda: asyncio.run(agent.execute(design_task))).result()
            except RuntimeError:
                result = asyncio.run(agent.execute(design_task))
            if result.status.value != "completed":
                raise SpecializedExecutionUnavailableError(
                    "generative_design",
                    "; ".join(result.validation_errors) or "Generative design execution failed",
                )
            return dict(result.data)

        if canonical == "etap_gui":
            from agents.etap_gui_agent import ETAPGUIAgent

            agent = ETAPGUIAgent()
            question = str(parameters.get("question", "")).strip()
            if not question:
                raise ValueError("'question' field is required for study_type='etap_gui'")
            return agent.answer(question)

        if canonical in ("ahmed_etap_orchestration", "ahmed_etap"):
            try:
                from agents.ahmed_etap_orchestrator import AhmedETAPSkillAgent
                from agents.models import EngineeringTask, StudyType
                from agents.orchestrator import get_orchestrator

                agent = AhmedETAPSkillAgent(orchestrator=get_orchestrator())
                inner_study = str(parameters.get("study_type", "load_flow"))
                try:
                    st_enum = StudyType(inner_study)
                except ValueError:
                    st_enum = StudyType.LOAD_FLOW
                skill_task = EngineeringTask(
                    task_id=f"ahmed_etap_skill_{int(time.time())}",
                    description=f"Skill-orchestrated {inner_study}",
                    study_types=[st_enum],
                    parameters=parameters,
                )
                try:
                    asyncio.get_running_loop()
                    import concurrent.futures as _cf

                    with _cf.ThreadPoolExecutor(max_workers=1) as pool:
                        result = pool.submit(
                            lambda: asyncio.run(agent.execute(skill_task))
                        ).result()
                except RuntimeError:
                    result = asyncio.run(agent.execute(skill_task))
                return {
                    "verdict": result.data.get("verdict"),
                    "study_type": result.data.get("study_type"),
                    "lead_agent": result.data.get("lead_agent"),
                    "peer_reviewer": result.data.get("peer_reviewer"),
                    "math_guard": result.data.get("math_guard"),
                    "peer_review": result.data.get("peer_review"),
                    "shared_context": result.data.get("shared_context"),
                    "response": result.data.get("response"),
                    "iterations": result.data.get("iterations"),
                    "elapsed_seconds": result.data.get("elapsed_seconds"),
                    "validation_status": result.validation_status,
                    "validation_errors": result.validation_errors,
                }
            except Exception as exc:
                raise SpecializedExecutionUnavailableError(
                    canonical, f"Orchestrator execution unavailable: {exc}"
                ) from exc

        if canonical == "optimization":
            if not parameters:
                raise SpecializedExecutionUnavailableError(
                    canonical,
                    "Study type 'optimization' requires specific parameters; empty parameters provided",
                )
            try:
                from agents.models import EngineeringTask, StudyType
                from agents.optimizers.optimization_agent import OptimizationAgent

                agent = OptimizationAgent()
                # Canonical mapping: 'optimization' study maps to OptimizationAgent with StudyType.OPTIMAL_POWER_FLOW
                # preserving the 17-member canonical StudyType specification per AGENTS.md / ADR-0001 without breaking compatibility.
                opt_task = EngineeringTask(
                    task_id=f"optimization_{int(time.time())}",
                    description=parameters.get("description", "Optimization study"),
                    study_types=[StudyType.OPTIMAL_POWER_FLOW],
                    parameters=parameters,
                )
                try:
                    asyncio.get_running_loop()
                    import concurrent.futures as _cf

                    with _cf.ThreadPoolExecutor(max_workers=1) as pool:
                        result = pool.submit(lambda: asyncio.run(agent.execute(opt_task))).result()
                except RuntimeError:
                    result = asyncio.run(agent.execute(opt_task))

                if result.status.value != "completed":
                    err_detail = (
                        "; ".join(result.validation_errors)
                        if result.validation_errors
                        else result.data.get("error", "unknown error")
                    )
                    raise SpecializedExecutionUnavailableError(
                        canonical, f"Optimization execution failed: {err_detail}"
                    )
                return result.data
            except SpecializedExecutionUnavailableError:
                raise
            except Exception as exc:
                raise SpecializedExecutionUnavailableError(
                    canonical, f"Optimization execution unavailable: {exc}"
                ) from exc

        if study_type == "digital_twin":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("digital_twin"):
                raise SpecializedExecutionUnavailableError(
                    "digital_twin", "Feature flag 'digital_twin' is disabled"
                )
            sys_obj = parameters.get("system")
            if sys_obj is None:
                raise ValueError("SYSTEM_MODEL_REQUIRED")

            from datetime import datetime, timezone

            import numpy as np

            now_epoch = time.time()
            now_dt = datetime.now(timezone.utc)

            measurements = parameters.get("measurements") or []
            scada_snapshot = parameters.get("scada_snapshot")

            is_stale = False
            stale_reason = ""
            snapshot_ts = None

            if scada_snapshot and isinstance(scada_snapshot, dict):
                raw_ts = scada_snapshot.get("timestamp")
                snapshot_ts = raw_ts
                if raw_ts is not None:
                    try:
                        if isinstance(raw_ts, (int, float)):
                            age = now_epoch - float(raw_ts)
                        else:
                            dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                            age = (now_dt - dt).total_seconds()
                        if age > 30.0:
                            is_stale = True
                            stale_reason = f"SCADA snapshot timestamp age ({age:.1f}s) exceeds 30s"
                    except Exception:
                        pass
                for r in scada_snapshot.get("readings", []):
                    q = str(r.get("quality") or r.get("quality_code") or "").upper()
                    if q == "BAD":
                        is_stale = True
                        stale_reason = "BAD quality reading in SCADA snapshot"
                        break

            if measurements and isinstance(measurements, list):
                for m in measurements:
                    q = str(m.get("quality_code") or m.get("quality") or "").upper()
                    if q == "BAD":
                        is_stale = True
                        stale_reason = "BAD quality measurement"
                        break
                    raw_ts = m.get("timestamp")
                    if raw_ts is not None:
                        try:
                            if isinstance(raw_ts, (int, float)):
                                age = now_epoch - float(raw_ts)
                            else:
                                dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                                age = (now_dt - dt).total_seconds()
                            if age > 30.0:
                                is_stale = True
                                stale_reason = f"Measurement timestamp age ({age:.1f}s) exceeds 30s"
                                break
                        except Exception:
                            pass

            if is_stale:
                return {
                    "success": False,
                    "reason": "STALE_DATA",
                    "detail": stale_reason or "Stale telemetry data detected",
                    "lifecycle": "pilot",
                }

            from agents.digital_twin_agent import DigitalTwinAgent

            ag = DigitalTwinAgent()

            predicted = parameters.get("predicted_values") or [1.0, 1.0, 1.0]
            measured = parameters.get("measured_values") or [1.0, 1.0, 1.0]
            cov = parameters.get("covariance_matrix")

            # F-be33ae8c7b (resource exhaustion): bound array sizes and validate
            # shapes BEFORE np.array conversion — attacker-controlled nested
            # lists previously reached numpy unbounded.
            _MAX_TWIN_ARRAY_ELEMENTS = 100_000
            _MAX_TWIN_COV_DIM = 1_000

            def _twin_vector_len(name: str, value: Any) -> int:
                if not isinstance(value, (list, tuple)):
                    raise ValueError(f"{name} must be an array of numbers")
                if len(value) > _MAX_TWIN_ARRAY_ELEMENTS:
                    raise ValueError(
                        f"{name} exceeds maximum of {_MAX_TWIN_ARRAY_ELEMENTS} elements "
                        "(got %d)" % len(value)
                    )
                return len(value)

            _twin_vector_len("predicted_values", predicted)
            _twin_vector_len("measured_values", measured)

            if cov is not None:
                if not isinstance(cov, (list, tuple)) or not cov:
                    raise ValueError("covariance_matrix must be a non-empty 2-D array")
                if len(cov) > _MAX_TWIN_COV_DIM:
                    raise ValueError(
                        f"covariance_matrix exceeds maximum of {_MAX_TWIN_COV_DIM} rows"
                    )
                row_len: int | None = None
                for row in cov:
                    if not isinstance(row, (list, tuple)):
                        raise ValueError("covariance_matrix rows must be arrays of numbers")
                    if len(row) > _MAX_TWIN_COV_DIM:
                        raise ValueError(
                            f"covariance_matrix rows exceed maximum of {_MAX_TWIN_COV_DIM} columns"
                        )
                    if row_len is None:
                        row_len = len(row)
                    elif len(row) != row_len:
                        raise ValueError(
                            "covariance_matrix must be rectangular (ragged rows rejected)"
                        )
                if row_len != len(cov):
                    raise ValueError(
                        "covariance_matrix must be square "
                        f"(got {len(cov)}x{row_len})"
                    )

            pred_arr = np.array(predicted, dtype=float)
            meas_arr = np.array(measured, dtype=float)
            cov_arr = np.array(cov, dtype=float) if cov is not None else None

            md = ag.compute_model_deviation_index(pred_arr, meas_arr, cov_arr)
            dq = ag.compute_data_quality_index(measurements)
            historical_mdi = parameters.get("historical_mdi") or [md["mdi"]]
            pc = ag.compute_predictive_confidence(historical_mdi)

            mdi_val = md["mdi"]
            drift_detected = mdi_val > 0.15
            drift_flags = ["drift"] if drift_detected else []
            cal_suggestion = (
                f"Model calibration recommended: MDI ({mdi_val:.4f}) exceeds 0.15 threshold"
                if drift_detected
                else ""
            )

            provenance = {
                "source": parameters.get("source", "simulation"),
                "handler": "agents.digital_twin_agent.DigitalTwinAgent",
                "trace_id": parameters.get("trace_id"),
                "tenant_id": tenant_id or "default",
                "scada_timestamp": snapshot_ts or now_epoch,
                "lifecycle": "pilot",
            }

            return {
                "success": True,
                "mdi": md["mdi"],
                "mdi_status": md["status"],
                "dqi": dq["dqi_percent"],
                "pcl": pc["pcl_percent"],
                "model_deviation": md,
                "data_quality": dq,
                "predictive_confidence": pc,
                "drift_flags": drift_flags,
                "calibration_suggestion": cal_suggestion,
                "warnings": drift_flags,
                "provenance": provenance,
            }

        # Specialized agent studies require explicit parameters; empty parameters to native dispatch port fails closed
        if not parameters:
            raise SpecializedExecutionUnavailableError(
                study_type,
                f"Study type '{study_type}' is a specialized study requiring specific parameters; empty parameters provided to native dispatch",
            )

        if study_type == "harmonic_analysis":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("harmonic_analysis"):
                raise SpecializedExecutionUnavailableError(
                    "harmonic_analysis", "Feature flag 'harmonic_analysis' is disabled"
                )

        if study_type == "optimal_power_flow":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("optimal_power_flow"):
                raise SpecializedExecutionUnavailableError(
                    "optimal_power_flow", "Feature flag 'optimal_power_flow' is disabled"
                )

        if study_type == "motor_starting":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("motor_starting"):
                raise SpecializedExecutionUnavailableError(
                    "motor_starting", "Feature flag 'motor_starting' is disabled"
                )

        if study_type == "transient_stability":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("transient_stability"):
                raise SpecializedExecutionUnavailableError(
                    "transient_stability", "Feature flag 'transient_stability' is disabled"
                )

        if study_type == "cable_sizing":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("cable_sizing"):
                raise SpecializedExecutionUnavailableError(
                    "cable_sizing", "Feature flag 'cable_sizing' is disabled"
                )

        if study_type == "earth_grid":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("earth_grid"):
                raise SpecializedExecutionUnavailableError(
                    "earth_grid", "Feature flag 'earth_grid' is disabled"
                )

        if study_type == "renewable_integration":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("renewable_integration"):
                raise SpecializedExecutionUnavailableError(
                    "renewable_integration", "Feature flag 'renewable_integration' is disabled"
                )

        if study_type == "battery_storage":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("battery_storage"):
                raise SpecializedExecutionUnavailableError(
                    "battery_storage", "Feature flag 'battery_storage' is disabled"
                )

        if study_type == "scada":
            from api.feature_flags import is_strict_feature_enabled

            if not is_strict_feature_enabled("scada"):
                raise SpecializedExecutionUnavailableError(
                    "scada", "Feature flag 'scada' is disabled"
                )

        # Resolve across all registered specialized agents in canonical registry
        from agents.models import AgentStatus, EngineeringTask, StudyType
        from agents.registry import create_agent_registry, resolve_agent_key

        canonical_key = resolve_agent_key(study_type)
        try:
            agents = create_agent_registry()
        except Exception as exc:
            raise SpecializedExecutionUnavailableError(
                study_type, f"Agent registry creation failed: {exc}"
            ) from exc

        if canonical_key in agents:
            agent = agents[canonical_key]
            st_list: list[Any] = []
            try:
                st_list = [StudyType(canonical_key)]
            except ValueError:
                pass

            task = EngineeringTask(
                task_id=f"agent_task_{canonical_key}_{int(time.time() * 1000)}",
                description=f"Specialist agent execution for {study_type}",
                study_types=st_list,
                parameters=parameters,
            )
            try:
                if asyncio.iscoroutinefunction(getattr(agent, "execute", None)):
                    try:
                        asyncio.get_running_loop()
                        import concurrent.futures as _cf

                        with _cf.ThreadPoolExecutor(max_workers=1) as pool:
                            agent_res = pool.submit(
                                lambda: asyncio.run(agent.execute(task))
                            ).result()
                    except RuntimeError:
                        agent_res = asyncio.run(agent.execute(task))
                else:
                    agent_res = agent.execute(task)

                status_enum = getattr(agent_res, "status", None)
                if status_enum == AgentStatus.FAILED or (
                    hasattr(status_enum, "value") and status_enum.value == "failed"
                ):
                    errs = getattr(agent_res, "validation_errors", []) or ["Agent execution failed"]
                    raise SpecializedExecutionUnavailableError(study_type, "; ".join(errs))

                return getattr(agent_res, "data", {}) or {}
            except SpecializedExecutionUnavailableError:
                raise
            except Exception as exc:
                raise SpecializedExecutionUnavailableError(
                    study_type, f"Agent execution failed for {study_type}: {exc}"
                ) from exc

        raise SpecializedExecutionUnavailableError(
            study_type, f"No agent registered for study type '{study_type}'"
        )

    # ------------------------------------------------------------------
    # ETAP provider
    # ------------------------------------------------------------------

    async def _run_etap_study(self, payload: StudyRequest) -> tuple[dict, list, list]:
        """Execute an ETAP study. Returns (data, warnings, errors)."""
        if not payload.etap_project_path:
            raise ValueError("etap_project_path is required when use_etap=True")

        from etap_integration.etap_provider import get_etap_provider

        provider = get_etap_provider()

        etap_study = _ETAP_STUDY_TYPE_MAP.get(payload.study_type)
        if etap_study is None:
            raise ValueError(f"No ETAP mapping for study type: {payload.study_type}")

        from compat import to_thread

        data = await to_thread(
            provider.execute_study,
            payload.etap_project_path,
            etap_study,
        )
        # provider.execute_study() returns an ETAPResult object (not a dict).
        # Use getattr() to safely extract its attributes.
        warnings = list(getattr(data, "warnings", []) or [])
        errors = list(getattr(data, "errors", []) or [])
        if not getattr(data, "success", True):
            errors.append("ETAP study reported failure")
        # ETAPResult stores the actual payload in .data (dict), fallback to .results for legacy objects
        payload_dict = getattr(data, "data", None) or getattr(data, "results", None) or {}
        return payload_dict, warnings, errors

    # ------------------------------------------------------------------
    # Cache helpers
    # ------------------------------------------------------------------

    def _init_cache(self) -> Optional[StudyCache]:
        try:
            _cache_disabled = os.getenv("ENGINEERING_SERVICE_CACHE_DISABLED", "").lower() == "true"
            _redis_url = (
                "memory://fallback"
                if _cache_disabled
                else os.getenv("REDIS_URL", "redis://localhost:6379")
            )
            return StudyCache(redis_url=_redis_url, ttl=3600)
        except Exception:
            logger.debug("StudyCache init failed (non-fatal)")
            return None

    def _build_cache_params(
        self,
        payload: Any = None,
        provider: str = "native",
        executor_kind: str = "native",
        solver: str = "",
        engine_version: str = "2.1.0",
        capability_version: str = "1.0.0",
        standards: Any = "default",
        *,
        capability_id: Optional[str] = None,
        system_snapshot_hash: Optional[str] = None,
        input_hash: Optional[str] = None,
        parameters_hash: Optional[str] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Construct multi-dimensional cache identity and input hashes (Phase 14).

        Distinguishes at minimum:
        capability_id, capability_version, executor_kind, provider, solver/engine,
        engine_version, system_snapshot_hash, input_hash, parameters_hash, and standards.
        Ensures native and ETAP executions never accidentally reuse one another's results.
        """
        resolved_capability_id = (
            capability_id
            or getattr(payload, "capability_id", None)
            or getattr(payload, "study_type", "")
            or ""
        )
        # Detect ETAP from payload if not explicitly overridden
        if getattr(payload, "use_etap", False) and provider == "native":
            provider = "etap"
            executor_kind = "etap"
            solver = solver or "etap_solver"
            engine_version = "etap_com"

        solver_name = solver or (
            "newton_raphson"
            if resolved_capability_id == "load_flow" and provider == "native"
            else (provider or "default")
        )
        raw_params = getattr(payload, "parameters", {}) or {}
        if parameters_hash is not None:
            resolved_params_hash = parameters_hash
        else:
            params_json = json.dumps(raw_params, sort_keys=True, default=str)
            resolved_params_hash = hashlib.sha256(params_json.encode()).hexdigest()

        # System model snapshot hash
        if system_snapshot_hash is not None:
            resolved_sys_hash = system_snapshot_hash
        else:
            system_obj = getattr(payload, "system", None)
            resolved_sys_hash = ""
            if system_obj is not None:
                if hasattr(system_obj, "model_dump"):
                    sys_dict = system_obj.model_dump()
                elif isinstance(system_obj, dict):
                    sys_dict = system_obj
                else:
                    sys_dict = str(system_obj)
                system_json = json.dumps(sys_dict, sort_keys=True, default=str)
                resolved_sys_hash = hashlib.sha256(system_json.encode()).hexdigest()

        # Input snapshot hash
        if input_hash is not None:
            resolved_input_hash = input_hash
        else:
            input_payload = {
                "capability_id": resolved_capability_id,
                "provider": provider,
                "executor_kind": executor_kind,
                "solver": solver_name,
                "engine_version": engine_version,
                "parameters": raw_params,
                "system_hash": resolved_sys_hash,
                "standards": standards,
            }
            input_json = json.dumps(input_payload, sort_keys=True, default=str)
            resolved_input_hash = hashlib.sha256(input_json.encode()).hexdigest()

        return {
            "capability_id": resolved_capability_id,
            "capability_version": capability_version,
            "executor_kind": executor_kind,
            "provider": provider,
            "solver": solver_name,
            "engine_version": engine_version,
            "system_snapshot_hash": resolved_sys_hash,
            "input_hash": resolved_input_hash,
            "parameters_hash": resolved_params_hash,
            "standards": standards,
            # Backward-compatibility keys
            "study_type": resolved_capability_id,
            "parameters": raw_params,
            "system_hash": resolved_sys_hash,
        }

    async def _lookup_cache(
        self, study_cache: Optional[StudyCache], payload: StudyRequest, trace_id: str
    ) -> tuple[dict, bool]:
        if not study_cache or payload.use_etap:
            return {}, False
        try:
            cache_params = self._build_cache_params(payload)
            cached_result = await study_cache.get(payload.study_type, cache_params)
            if cached_result:
                logger.info(
                    "study_cache_hit study_type=%s task_id=%s",
                    payload.study_type,
                    trace_id,
                    extra={"trace_id": trace_id},
                )
                return json.loads(cached_result), True
        except Exception:
            pass
        return {}, False

    async def _store_cache_result(
        self, study_cache: Optional[StudyCache], payload: StudyRequest, data: dict, trace_id: str
    ) -> None:
        if not study_cache:
            return
        try:
            cache_params = self._build_cache_params(payload)
            await study_cache.set(payload.study_type, cache_params, data)
        except Exception as cache_err:
            logger.debug(
                "Cache store failed (non-fatal): %s",
                cache_err,
                extra={"trace_id": trace_id},
            )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def _convert_numpy_value(self, obj: Any) -> tuple[bool, Any]:
        import numpy as np

        if isinstance(obj, np.ndarray):
            return True, [self._to_jsonable(x) for x in obj.tolist()]
        if isinstance(obj, (np.integer,)):
            return True, int(obj.item())
        if isinstance(obj, (np.floating,)):
            v = float(obj.item())
            return True, None if (math.isnan(v) or math.isinf(v)) else v
        if isinstance(obj, (np.bool_,)):
            return True, bool(obj.item())
        if isinstance(obj, np.complexfloating):
            r = self._to_jsonable(float(obj.real))
            i = self._to_jsonable(float(obj.imag))
            return True, {"re": r, "im": i, "real": r, "imag": i}
        return False, None

    def _to_jsonable(self, obj: Any) -> Any:
        """Recursively convert numpy types and other non-JSON-native values."""
        if obj is None or isinstance(obj, (str, bool)):
            return obj
        if isinstance(obj, (int, float)):
            return (
                None if (isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj))) else obj
            )
        if isinstance(obj, complex):
            r = self._to_jsonable(obj.real)
            i = self._to_jsonable(obj.imag)
            return {"re": r, "im": i, "real": r, "imag": i}

        converted, val = self._convert_numpy_value(obj)
        if converted:
            return val

        if isinstance(obj, dict):
            return {str(k): self._to_jsonable(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple, set)):
            return [self._to_jsonable(x) for x in obj]
        try:
            return json.loads(json.dumps(obj, default=str))
        except Exception:
            return str(obj)

    # ------------------------------------------------------------------
    # Pre-flight checks
    # ------------------------------------------------------------------

    def _pre_flight_basic(self, system: dict) -> Optional[dict]:
        if not system:
            return {"error": "System configuration is required"}
        buses = system.get("buses", [])
        lines = system.get("lines", [])
        base_mva = system.get("base_mva", 0)
        if not buses:
            return {"error": "System must have at least one bus"}
        if not lines:
            return {"error": "System must have at least one line"}
        if base_mva <= 0:
            return {"error": "base_mva must be > 0"}
        return None

    def _pre_flight_lines(self, lines: list, bus_ids: set) -> Optional[dict]:
        for line in lines:
            if line.get("r1", 0) <= 0 and line.get("x1", 0) <= 0:
                return {"error": f"Line {line.get('line_id')} has zero/negative impedance"}
            if line.get("from_bus_id") not in bus_ids:
                return {
                    "error": f"Line {line.get('line_id')} references unknown from_bus {line.get('from_bus_id')}"
                }
            if line.get("to_bus_id") not in bus_ids:
                return {
                    "error": f"Line {line.get('line_id')} references unknown to_bus {line.get('to_bus_id')}"
                }
        return None

    def _pre_flight_isolated_buses(self, bus_ids: set, lines: list) -> Optional[dict]:
        connected_buses = set()
        for line in lines:
            connected_buses.add(line.get("from_bus_id"))
            connected_buses.add(line.get("to_bus_id"))
        isolated = bus_ids - connected_buses
        if isolated and len(bus_ids) > 1:
            return {"error": f"Isolated buses with no connections: {isolated}"}
        return None

    def _pre_flight_voltage_bounds(
        self, buses: Any, operating_bounds: Optional[Any] = None
    ) -> Optional[dict]:
        from core_model.specs import PhysicalOperatingBounds

        active_bounds = (
            operating_bounds
            if isinstance(operating_bounds, PhysicalOperatingBounds)
            else PhysicalOperatingBounds()
        )
        if hasattr(buses, "buses"):
            buses = buses.buses
        normalized_buses = []
        for b in buses:
            if hasattr(b, "model_dump"):
                normalized_buses.append(b.model_dump())
            elif hasattr(b, "dict"):
                normalized_buses.append(b.dict())
            elif isinstance(b, dict):
                normalized_buses.append(b)
        buses = normalized_buses

        for bus in buses:
            v = bus.get("voltage_magnitude")
            if v is not None:
                if v < 0.5 or v > 2.0:
                    return {
                        "error": f"Bus {bus.get('bus_id')} voltage {v} pu out of realistic range (0.5-2.0)"
                    }
                if v < active_bounds.v_min_pu or v > active_bounds.v_max_pu:
                    logger.warning(
                        "Bus %s voltage %s pu outside standard operating envelope [%s, %s] pu",
                        bus.get("bus_id"),
                        v,
                        active_bounds.v_min_pu,
                        active_bounds.v_max_pu,
                    )
        return None

    def _pre_flight_units(self, system: Any) -> Optional[dict]:
        """Validate explicit units on system elements (buses, lines, transformers, loads, generators) for physical dimension consistency."""
        try:
            from core.units import validate_parameter_dimension
        except ImportError:
            import os

            if (os.getenv("ENVIRONMENT") or os.getenv("ENV") or "").lower() in (
                "production",
                "prod",
            ):
                return {
                    "error": "Physical units validation engine (core.units) unavailable in production"
                }
            return None

        if hasattr(system, "model_dump"):
            system = system.model_dump()
        elif hasattr(system, "dict"):
            system = system.dict()

        # 1. Check buses
        for bus in system.get("buses", []):
            bus_id = bus.get("bus_id", "unknown")
            v_val = bus.get("base_kv") or bus.get("voltage_kv") or bus.get("nominal_voltage")
            if v_val is not None:
                valid, err = validate_parameter_dimension("base_kv", v_val)
                if not valid:
                    return {"error": f"Bus {bus_id} base_kv dimension mismatch: {err}"}
            for param, canonical in (
                ("voltage_magnitude", "voltage_magnitude"),
                ("voltage_angle", "voltage_angle"),
                ("load_power_real", "p_mw"),
                ("load_power_imag", "q_mvar"),
                ("p_mw", "p_mw"),
                ("q_mvar", "q_mvar"),
            ):
                val = bus.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension(canonical, val)
                    if not valid:
                        return {
                            "error": f"Bus {bus_id} parameter '{param}' dimension mismatch: {err}"
                        }

        # 2. Check lines
        for line in system.get("lines", []):
            line_id = line.get("line_id", "unknown")
            for param in ("r1", "x1", "r0", "x0"):
                val = line.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension("line_impedance", val)
                    if not valid:
                        return {
                            "error": f"Line {line_id} parameter '{param}' dimension mismatch: {err}"
                        }
            for param, canonical in (
                ("bshunt1", "bshunt1"),
                ("bshunt0", "bshunt0"),
                ("length_km", "length_km"),
                ("rated_current_a", "rated_current_a"),
            ):
                val = line.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension(canonical, val)
                    if not valid:
                        return {
                            "error": f"Line {line_id} parameter '{param}' dimension mismatch: {err}"
                        }

        # 3. Check transformers
        for xfmr in system.get("transformers", []):
            xfmr_id = xfmr.get("transformer_id") or xfmr.get("id", "unknown")
            for param in ("r1", "x1", "r0", "x0"):
                val = xfmr.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension("transformer_impedance", val)
                    if not valid:
                        return {
                            "error": f"Transformer {xfmr_id} parameter '{param}' dimension mismatch: {err}"
                        }
            for param, canonical in (
                ("rating_mva", "rating_mva"),
                ("tap_ratio", "tap_ratio"),
                ("phase_shift_deg", "phase_shift_deg"),
                ("primary_kv", "base_kv"),
                ("secondary_kv", "base_kv"),
            ):
                val = xfmr.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension(canonical, val)
                    if not valid:
                        return {
                            "error": f"Transformer {xfmr_id} parameter '{param}' dimension mismatch: {err}"
                        }

        # 4. Check loads
        for load in system.get("loads", []):
            load_id = load.get("load_id") or load.get("id", "unknown")
            for param, canonical in (("p_mw", "p_mw"), ("q_mvar", "q_mvar")):
                val = load.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension(canonical, val)
                    if not valid:
                        return {
                            "error": f"Load {load_id} parameter '{param}' dimension mismatch: {err}"
                        }

        # 5. Check generators
        for gen in system.get("generators", []):
            gen_id = gen.get("generator_id") or gen.get("id", "unknown")
            for param, canonical in (
                ("p_mw", "p_mw"),
                ("q_mvar", "q_mvar"),
                ("mva_rating", "mva_rating"),
                ("voltage_magnitude", "voltage_magnitude"),
                ("voltage_angle", "voltage_angle"),
                ("voltage_setpoint", "voltage_setpoint"),
                ("internal_voltage", "voltage_setpoint"),
                ("internal_impedance", "line_impedance"),
                ("ra", "line_impedance"),
                ("xd_prime", "line_impedance"),
            ):
                val = gen.get(param)
                if val is not None:
                    valid, err = validate_parameter_dimension(canonical, val)
                    if not valid:
                        return {
                            "error": f"Generator {gen_id} parameter '{param}' dimension mismatch: {err}"
                        }

        # 6. Check top-level engineering parameters
        for key, val in system.items():
            if key in ("buses", "lines", "transformers", "loads", "generators"):
                continue
            valid, err = validate_parameter_dimension(key, val)
            if not valid:
                return {"error": f"System parameter '{key}' dimension mismatch: {err}"}

        return None

    def _normalize_system_units(self, system: dict) -> Optional[dict]:
        """Normalize physical unit strings in system elements (buses, loads) to canonical platform units."""
        try:
            from core.units import normalize_quantity, parse_quantity
        except (ImportError, ModuleNotFoundError):
            return None

        # 1. Normalize bus voltage fields (base_kv, voltage_kv, nominal_voltage)
        for bus in system.get("buses", []):
            bus_id = bus.get("bus_id", "?")
            for field in ("base_kv", "voltage_kv", "nominal_voltage"):
                if field in bus:
                    val = bus[field]
                    if isinstance(val, str) and parse_quantity(val) is not None:
                        try:
                            canon_kv, _ = normalize_quantity(val, "voltage", base_val=None)
                            bus[f"_raw_{field}"] = val
                            bus[field] = canon_kv
                        except Exception as e:
                            return {
                                "error": f"Unit normalization failed for bus {bus_id}.{field}: {e}"
                            }

        # 2. Normalize load power fields (p_mw, q_mvar)
        base_mva = system.get("base_mva", 100.0)
        for load in system.get("loads", []):
            load_id = load.get("load_id", load.get("bus_id", "?"))
            if "p_mw" in load:
                val = load["p_mw"]
                if isinstance(val, str) and parse_quantity(val) is not None:
                    try:
                        canon_p, _ = normalize_quantity(val, "power", base_val=base_mva)
                        load["_raw_p_mw"] = val
                        load["p_mw"] = canon_p
                    except Exception as e:
                        return {"error": f"Unit normalization failed for load {load_id}.p_mw: {e}"}
            if "q_mvar" in load:
                val = load["q_mvar"]
                if isinstance(val, str) and parse_quantity(val) is not None:
                    try:
                        canon_q, _ = normalize_quantity(val, "reactive_power", base_val=base_mva)
                        load["_raw_q_mvar"] = val
                        load["q_mvar"] = canon_q
                    except Exception as e:
                        return {
                            "error": f"Unit normalization failed for load {load_id}.q_mvar: {e}"
                        }

        return None

    def _pre_flight_check(self, system: dict) -> Optional[dict]:
        """Validate system configuration before running a study."""
        norm_err = self._normalize_system_units(system)
        if norm_err is not None:
            return norm_err
        result = self._pre_flight_basic(system)
        if result is not None:
            return result
        buses = system.get("buses", [])
        lines = system.get("lines", [])
        bus_ids = {b.get("bus_id") for b in buses if b.get("bus_id") is not None}
        result = self._pre_flight_lines(lines, bus_ids)
        if result is not None:
            return result
        result = self._pre_flight_isolated_buses(bus_ids, lines)
        if result is not None:
            return result
        bounds_data = system.get("operating_bounds") or system.get("physical_bounds")
        operating_bounds = None
        if bounds_data and isinstance(bounds_data, dict):
            try:
                from core_model.specs import PhysicalOperatingBounds

                operating_bounds = PhysicalOperatingBounds(**bounds_data)
            except Exception as e:
                return {"error": f"Invalid physical operating bounds: {e}"}

        result = self._pre_flight_voltage_bounds(buses, operating_bounds)
        if result is not None:
            return result
        return self._pre_flight_units(system)

    # ------------------------------------------------------------------
    # AI failure mode scan (F-12)
    # ------------------------------------------------------------------

    def _scan_ai_failure_modes(self, data: dict[str, Any], study_type: str) -> list[dict[str, str]]:
        """Scan study result data for AI failure mode patterns (F-12)."""
        try:
            from guards.ai_failure_modes import AIFailureModeDetector  # noqa: F401
        except ImportError:
            return []

        try:
            data_str = json.dumps(data, default=str, indent=2)
        except Exception:
            data_str = str(data)

        if len(data_str) < 50:
            return []

        try:
            detector = AIFailureModeDetector()
            result = detector.scan(data_str, language="python")
            violations = []
            for v in result.violations:
                violations.append(
                    {
                        "rule_id": v.rule_id,
                        "severity": v.severity.value,
                        "description": v.description[:200],
                    }
                )
            if violations:
                must_fix_count = sum(1 for v in violations if v["severity"] == "must_fix")
                if must_fix_count:
                    logger.error(
                        "F-12: AI failure mode scan found %d MUST_FIX violations in %s result",
                        must_fix_count,
                        study_type,
                    )
                else:
                    logger.info(
                        "F-12: AI failure mode scan found %d SHOULD_FIX violations in %s result",
                        len(violations),
                        study_type,
                    )
            return violations
        except Exception as scan_err:
            logger.warning("F-12: AI failure mode scan failed (non-blocking): %s", scan_err)
            return []
