#!/usr/bin/env python3
"""
scripts/claims_audit.py — Engineering Claims and Standards Test Audit.

Audits engineering standards cited in codebase docstrings and comments
(e.g., IEEE 1584, IEC 60909, IEEE 3002.7, IEC 60255, IEEE 519, IEEE 399,
NFPA 70E, ANSI Z535, IEEE 80, IEEE 1547, IEC 62933, IEC 60364, IEEE 141, IEEE 242)
against empirical execution evidence in engineering_capabilities_matrix.json.

Strict Execution-Based Rules:
1. Locate the actual executed capability record.
2. Match its capability ID to the standard definition.
3. Require validation_result == PASS.
4. Require a valid evidence category (REFERENCE_BENCHMARK_MATCH / ENGINEERING_INVARIANTS_PASS).
5. Require non-empty actual measured values.
6. Require the correct units.
7. Require the expected reference and tolerance.
8. Require a measured deviation or reproducible numerical comparison.
9. Require matching tested-source, runtime, and harness provenance.
10. Reject stale or mismatched evidence (classify as UNVERIFIED or FAIL).

Textual mentions in test files remain TEST_REFERENCE_PRESENT and never imply
numerical or engineering validation.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parents[1]

# Key power engineering standards recognized in AhmedETAP platform
KNOWN_STANDARDS = [
    r"IEEE\s*1584(?:-\d{4})?",
    r"IEC\s*60909(?:-\d+)?",
    r"IEEE\s*3002(?:\.\d+)?",
    r"IEC\s*60255(?:-\d+)?",
    r"IEEE\s*519(?:-\d{4})?",
    r"IEEE\s*399",
    r"IEEE\s*80(?:-\d{4})?",
    r"IEEE\s*1547(?:-\d{4})?",
    r"IEC\s*62933",
    r"IEC\s*61850",
    r"NFPA\s*70E",
    r"ANSI\s*Z535(?:\.\d+)?",
    r"IEC\s*60364",
    r"IEEE\s*141",
    r"IEEE\s*242",
]

# Category 1: Numerical Benchmarks (exact IEEE/IEC textbook match)
NUMERICAL_BENCHMARKS: Dict[str, Dict[str, Any]] = {
    "IEEE 3002": {
        "capability_id": "load_flow",
        "benchmark_file": "tests/test_overall_release_acceptance.py",
        "description": "IEEE 9-bus WSCC benchmark power flow (Newton-Raphson)",
        "expected_category": "REFERENCE_BENCHMARK_MATCH",
        "expected_reference": "IEEE 9-bus WSCC Benchmark Voltages (Anderson & Fouad / IEEE 3002.7)",
        "units": "pu",
        "tolerance": "<= 2.0%",
        "tolerance_pct": 2.0,
        "max_error_pct": 2.0,
    },
    "IEEE 3002.7": {
        "capability_id": "load_flow",
        "benchmark_file": "tests/test_overall_release_acceptance.py",
        "description": "IEEE 3002.7-2018 Newton-Raphson load flow benchmark",
        "expected_category": "REFERENCE_BENCHMARK_MATCH",
        "expected_reference": "IEEE 9-bus WSCC Benchmark Voltages (Anderson & Fouad / IEEE 3002.7)",
        "units": "pu",
        "tolerance": "<= 2.0%",
        "tolerance_pct": 2.0,
        "max_error_pct": 2.0,
    },
    "IEC 60909": {
        "capability_id": "short_circuit",
        "benchmark_file": "tests/test_short_circuit_validation.py",
        "description": "IEC 60909 initial symmetrical short-circuit current benchmark",
        "expected_category": "REFERENCE_BENCHMARK_MATCH",
        "expected_reference": "IEC 60909 Initial Symmetrical Short-Circuit Current (Bus 4 3-phase fault 1.767 kA)",
        "units": "kA",
        "tolerance": "<= 5.0%",
        "tolerance_pct": 5.0,
        "max_error_pct": 5.0,
    },
}

# Category 2: Engineering Invariants Pass (physical and parametric checks)
INVARIANT_BENCHMARKS: Dict[str, Dict[str, Any]] = {
    "IEEE 80": {
        "capability_id": "earth_grid",
        "benchmark_file": "tests/test_earth_grid_acceptance.py",
        "description": "IEEE 80 Annex B grounding grid safety limits check (E_mesh <= E_touch_allowable)",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEEE 80-2013 Annex B Grounding Grid Equations (Safety Limits Check: E_mesh <= E_touch_allowable)",
        "units": "V",
        "tolerance": "Mesh voltage <= Allowable touch voltage",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "Numerical safety limits check passed: mesh, touch, and step voltages within allowable IEEE 80 thresholds (numerical limit comparison, not third-party certification).",
    },
    "IEEE 519": {
        "capability_id": "harmonic_analysis",
        "benchmark_file": "tests/test_harmonic_analysis_ieee519.py",
        "description": "IEEE 519 Table 1 Voltage THD limits invariant verification (<= 5.0% for V <= 69 kV)",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEEE 519-2022 Table 1 Voltage THD Limit (<= 5.0% for V <= 69 kV)",
        "units": "%",
        "tolerance": "<= 5.0%",
        "tolerance_pct": 5.0,
        "max_error_pct": 5.0,
        "notes": "IEEE 519 Table 1 voltage THD limits check passed.",
    },
    "IEEE 399": {
        "capability_id": "motor_starting",
        "benchmark_file": "tests/test_motor_starting_acceptance.py",
        "description": "IEEE 399 induction motor dynamic simulation & voltage dip",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEEE 399 Dynamic Motor Starting Simulation Envelope (0 < dip <= 25.0%)",
        "units": "%",
        "tolerance": "0.0 < dip <= 25.0%",
        "tolerance_pct": 25.0,
        "max_error_pct": 25.0,
        "notes": "IEEE 399 dynamic simulation envelope verified within physical bounds.",
    },
    "IEC 60364": {
        "capability_id": "cable_sizing",
        "benchmark_file": "tests/test_cable_sizing_acceptance.py",
        "description": "IEC 60364-5-52 Table B.52.4 ampacity derating formula verification",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEC 60364-5-52 Ampacity Derating (Table B.52.4)",
        "units": "A",
        "tolerance": "Exact formula verification",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "IEC 60364-5-52 ampacity derating formulas verified.",
    },
    "IEC 60255": {
        "capability_id": "protection_coordination",
        "benchmark_file": "tests/test_coordination_agent_calculations.py",
        "description": "IEC 60255-151 inverse time-current curves and coordination margin (CTI >= 0.20s)",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEC 60255-151 / IEEE 242 Coordination Time Interval (CTI >= 0.20s)",
        "units": "s",
        "tolerance": "CTI >= 0.20s",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "IEC 60255-151 inverse time-current curve selectivity verified.",
    },
    "IEC 62933": {
        "capability_id": "battery_storage",
        "benchmark_file": "tests/test_battery_storage_acceptance.py",
        "description": "IEC 62933-2-1 battery storage sizing and dispatch limits verification",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEC 62933-2-1 Battery Storage Sizing and Dispatch Invariants",
        "units": "kW, kWh",
        "tolerance": "Energy conservation & state-of-charge limits",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "IEC 62933-2-1 BESS dispatch and SoC invariants verified.",
    },
    "IEEE 1547": {
        "capability_id": "renewable_integration",
        "benchmark_file": "tests/test_renewable_integration_acceptance.py",
        "description": "IEEE 1547 DER interconnection voltage regulation verification",
        "expected_category": "ENGINEERING_INVARIANTS_PASS",
        "expected_reference": "IEEE 1547-2018 Interconnection Voltage Regulation",
        "units": "kW",
        "tolerance": "0.80 <= V_poi <= 1.20 pu",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "IEEE 1547 DER interconnection point of common coupling voltage regulation verified.",
    },
    "IEEE 1584": {
        "capability_id": "arc_flash",
        "benchmark_file": "tests/test_overall_release_acceptance.py",
        "description": "IEEE 1584-2018 Annex D Parametric Hazard Screening (Educational Model Only)",
        "expected_category": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
        "expected_reference": "IEEE 1584-2018 Annex D Parametric Hazard Screening (Educational)",
        "units": "cal/cm², mm",
        "tolerance": "Parametric screening model",
        "tolerance_pct": None,
        "max_error_pct": None,
        "notes": "Simplified educational screening only (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL); not verified for certified PPE labeling.",
    },
}

# Category 3: Guidance References Only (Textual presence; no calculation engine)
GUIDANCE_STANDARDS: Dict[str, str] = {
    "NFPA 70E": "Safety guidelines reference only; no independent numerical benchmark data.",
    "ANSI Z535": "Safety label design guidance reference only; no numerical calculation engine.",
    "IEC 61850": "SCADA communication & data modeling; pilot policy-gated; no physical substation hardware benchmark.",
    "IEEE 141": "Industrial power systems general recommendation reference only; no discrete numerical benchmark.",
    "IEEE 242": "Protection and coordination general recommendation reference only; no discrete numerical benchmark.",
}

# Directories containing calculation engines and agents to audit for claims
AUDIT_DIRS = [
    REPO_ROOT / "engine",
    REPO_ROOT / "fault_analysis",
    REPO_ROOT / "load_flow",
    REPO_ROOT / "coordination",
    REPO_ROOT / "motor_starting",
    REPO_ROOT / "agents",
    REPO_ROOT / "core_model",
]

TESTS_DIR = REPO_ROOT / "tests"


@dataclass
class StandardClaim:
    standard: str
    source_file: str
    line_number: int
    context: str


@dataclass
class StandardAuditResult:
    standard_name: str
    claim_count: int
    test_reference_count: int
    source_files: List[str]
    test_files: List[str]
    text_coverage_status: str       # "TEST_REFERENCE_PRESENT" | "UNTESTED_CLAIM"
    benchmark_status: str           # "NUMERICAL_BENCHMARK_MATCH" | "ENGINEERING_INVARIANTS_PASS" | "TEST_REFERENCE_PRESENT" | "UNVERIFIED" | "FAIL"
    benchmark_file: Optional[str]
    tolerance_pct: Optional[float]
    max_error_pct: Optional[float]
    audit_verdict: str              # "NUMERICAL_BENCHMARK_MATCH" | "ENGINEERING_INVARIANTS_PASS" | "TEST_REFERENCE_PRESENT" | "UNVERIFIED" | "FAIL"
    notes: str
    actual_output: Any = None
    expected_reference: Any = None
    units: Optional[str] = None
    tolerance: Optional[str] = None
    measured_deviation: Any = None
    validation_result: str = "UNVERIFIED"
    runtime_sha: Optional[str] = None
    harness_sha: Optional[str] = None
    evidence_category: Optional[str] = None
    rejection_reason: Optional[str] = None


@dataclass
class AuditSummary:
    total_standards_cited: int
    numerical_benchmarks_verified_count: int
    physical_invariants_verified_count: int
    textual_references_present_count: int
    missing_evidence_count: int
    failed_validations_count: int
    stale_or_mismatched_sha_count: int
    untested_claims_count: int
    runtime_sha: str
    harness_sha: str
    methodology_notice: str
    results: List[StandardAuditResult]


def get_current_git_head() -> str:
    """Retrieve current 40-character git HEAD SHA."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if re.fullmatch(r"^[0-9a-fA-F]{40}$", out):
            return out
    except Exception:
        pass
    return "UNKNOWN_HEAD_SHA"


def canonical_standard_name(raw: str) -> str:
    """Normalize standard string for comparison (e.g. 'IEEE 1584-2018' -> 'IEEE 1584')."""
    cleaned = re.sub(r"[\s\-_]+", " ", raw.upper().strip())
    match = re.match(r"(IEEE|IEC|NFPA|ANSI)\s*([A-Z0-9\.]+)", cleaned)
    if match:
        org, num = match.groups()
        base_num = num.split("-")[0]
        return f"{org} {base_num}"
    return cleaned


def extract_claims() -> Dict[str, List[StandardClaim]]:
    """Scan source files for standard citations."""
    claims: Dict[str, List[StandardClaim]] = {}
    pattern = re.compile(r"\b(" + "|".join(KNOWN_STANDARDS) + r")\b", re.IGNORECASE)

    for audit_dir in AUDIT_DIRS:
        if not audit_dir.exists():
            continue
        for py_file in audit_dir.rglob("*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue

            for line_no, line in enumerate(content.splitlines(), start=1):
                matches = pattern.findall(line)
                for match in matches:
                    cname = canonical_standard_name(match)
                    if cname not in claims:
                        claims[cname] = []
                    rel_path = str(py_file.relative_to(REPO_ROOT))
                    claims[cname].append(
                        StandardClaim(
                            standard=cname,
                            source_file=rel_path,
                            line_number=line_no,
                            context=line.strip()[:120],
                        )
                    )

    return claims


def extract_test_coverage() -> Dict[str, Set[str]]:
    """Scan tests/ for standard mentions/tests."""
    coverage: Dict[str, Set[str]] = {}
    pattern = re.compile(r"\b(" + "|".join(KNOWN_STANDARDS) + r")\b", re.IGNORECASE)

    if not TESTS_DIR.exists():
        return coverage

    for test_file in TESTS_DIR.rglob("*.py"):
        try:
            content = test_file.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        for line in content.splitlines():
            matches = pattern.findall(line)
            for match in matches:
                cname = canonical_standard_name(match)
                if cname not in coverage:
                    coverage[cname] = set()
                rel_path = str(test_file.relative_to(REPO_ROOT))
                coverage[cname].add(rel_path)

    return coverage


def load_matrix_evidence(matrix_path: Optional[Path] = None) -> Dict[str, Any]:
    """Attempt to load executed capability matrix evidence if available."""
    target_path = matrix_path or (REPO_ROOT / "docs" / "engineering_capabilities_matrix.json")
    if target_path.is_file():
        try:
            with open(target_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def audit_claims(
    matrix_path: Optional[Path] = None,
    matrix_data: Optional[Dict[str, Any]] = None,
    expected_runtime_sha: Optional[str] = None,
    expected_harness_sha: Optional[str] = None,
    strict: bool = False,
) -> AuditSummary:
    """Audit all claimed standards using strict execution-based evidence rules."""
    claims = extract_claims()
    test_cov = extract_test_coverage()
    current_head_sha = get_current_git_head()

    if matrix_data is None:
        matrix_data = load_matrix_evidence(matrix_path=matrix_path)

    meta = matrix_data.get("audit_metadata", {})
    declared_runtime_sha = expected_runtime_sha or meta.get("candidate_release_sha") or current_head_sha
    declared_harness_sha = expected_harness_sha or meta.get("verification_harness_sha") or current_head_sha

    # Map executed capability validation records from matrix
    executed_records: Dict[str, Dict[str, Any]] = {}
    for cap in matrix_data.get("capabilities", []):
        cid = cap.get("capability_id")
        vrec = cap.get("validation_record")
        if cid and vrec:
            executed_records[cid] = vrec

    results: List[StandardAuditResult] = []
    missing_evidence_count = 0
    failed_validations_count = 0
    stale_or_mismatched_sha_count = 0

    for std_name, claim_list in sorted(claims.items()):
        test_files = sorted(test_cov.get(std_name, set()))
        src_files = sorted({c.source_file for c in claim_list})

        has_tests = len(test_files) > 0
        text_status = "TEST_REFERENCE_PRESENT" if has_tests else "UNTESTED_CLAIM"

        # Check Category 1: Numerical Benchmark Match
        if std_name in NUMERICAL_BENCHMARKS:
            binfo = NUMERICAL_BENCHMARKS[std_name]
            bench_file = binfo["benchmark_file"]
            cap_id = binfo["capability_id"]
            expected_cat = binfo["expected_category"]
            expected_units = binfo["units"]

            vrec = executed_records.get(cap_id)

            # Rule 1: Locate executed record
            if not vrec:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing executed capability record for {cap_id}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        rejection_reason=f"No execution record found in capability matrix for {cap_id}",
                    )
                )
                continue

            # Rule 2: Match capability ID
            if vrec.get("capability_id") != cap_id:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Capability ID mismatch: expected {cap_id}, got {vrec.get('capability_id')}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        rejection_reason="Capability ID mismatch",
                    )
                )
                continue

            # Rule 3: Require validation_result == PASS
            actual_res = vrec.get("validation_result")
            if actual_res != "PASS":
                failed_validations_count += 1
                fail_status = "FAIL" if actual_res == "FAIL" else "UNVERIFIED"
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status=fail_status,
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict=fail_status,
                        notes=f"Execution validation failed: {actual_res} ({vrec.get('reason')})",
                        actual_output=vrec.get("actual_values"),
                        expected_reference=vrec.get("numerical_reference") or binfo["expected_reference"],
                        units=vrec.get("units") or expected_units,
                        tolerance=vrec.get("expected_tolerance") or binfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result=actual_res or "UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=vrec.get("validation_category"),
                        rejection_reason=f"Validation result was {actual_res}",
                    )
                )
                continue

            # Rule 4: Require valid evidence category
            cat = vrec.get("validation_category")
            if cat != expected_cat:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Evidence category mismatch: expected {expected_cat}, got {cat}",
                        actual_output=vrec.get("actual_values"),
                        expected_reference=vrec.get("numerical_reference") or binfo["expected_reference"],
                        units=vrec.get("units") or expected_units,
                        tolerance=vrec.get("expected_tolerance") or binfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason=f"Evidence category mismatch: expected {expected_cat}, got {cat}",
                    )
                )
                continue

            # Rule 5: Require non-empty actual measured values
            actual_vals = vrec.get("actual_values")
            if not actual_vals or not isinstance(actual_vals, dict) or len(actual_vals) == 0:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing or empty actual measured values in record for {cap_id}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing or empty actual measured values",
                    )
                )
                continue

            # Rule 6: Require correct units
            units_val = vrec.get("units")
            if not units_val or units_val != expected_units:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Units mismatch or missing: expected {expected_units}, got {units_val}",
                        actual_output=actual_vals,
                        expected_reference=vrec.get("numerical_reference") or binfo["expected_reference"],
                        units=units_val,
                        tolerance=vrec.get("expected_tolerance") or binfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Units mismatch or missing",
                    )
                )
                continue

            # Rule 7: Require expected reference and tolerance
            num_ref = vrec.get("numerical_reference")
            exp_tol = vrec.get("expected_tolerance")
            if not num_ref or not exp_tol:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing numerical reference or expected tolerance for {cap_id}",
                        actual_output=actual_vals,
                        units=units_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing numerical reference or expected tolerance",
                    )
                )
                continue

            # Rule 8: Require measured deviation or reproducible comparison
            dev_val = vrec.get("measured_deviation")
            if not dev_val or dev_val == "N/A":
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing measured deviation for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing or N/A measured deviation",
                    )
                )
                continue

            # Rule 9 & 10: Provenance checks — require explicit per-record SHAs (no metadata fallback)
            rec_runtime = vrec.get("runtime_sha")
            rec_harness = vrec.get("harness_sha")
            if not rec_runtime:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing runtime_sha in execution record for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=None,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Missing runtime_sha in execution record for {cap_id}",
                    )
                )
                continue

            if not rec_harness:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing harness_sha in execution record for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=None,
                        evidence_category=cat,
                        rejection_reason=f"Missing harness_sha in execution record for {cap_id}",
                    )
                )
                continue

            if declared_runtime_sha and rec_runtime != declared_runtime_sha:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Runtime SHA mismatch: declared {declared_runtime_sha}, record has {rec_runtime}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Runtime SHA mismatch: declared {declared_runtime_sha}, record has {rec_runtime}",
                    )
                )
                continue

            if declared_harness_sha and rec_harness != declared_harness_sha:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=binfo.get("tolerance_pct"),
                        max_error_pct=binfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Harness SHA mismatch: declared {declared_harness_sha}, record has {rec_harness}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Harness SHA mismatch: declared {declared_harness_sha}, record has {rec_harness}",
                    )
                )
                continue

            # Genuine verified numerical benchmark match!
            results.append(
                StandardAuditResult(
                    standard_name=std_name,
                    claim_count=len(claim_list),
                    test_reference_count=len(test_files),
                    source_files=src_files,
                    test_files=test_files,
                    text_coverage_status=text_status,
                    benchmark_status="NUMERICAL_BENCHMARK_MATCH",
                    benchmark_file=bench_file,
                    tolerance_pct=binfo.get("tolerance_pct"),
                    max_error_pct=binfo.get("max_error_pct"),
                    audit_verdict="NUMERICAL_BENCHMARK_MATCH",
                    notes=binfo["description"],
                    actual_output=actual_vals,
                    expected_reference=num_ref,
                    units=units_val,
                    tolerance=exp_tol,
                    measured_deviation=dev_val,
                    validation_result="PASS",
                    runtime_sha=rec_runtime,
                    harness_sha=rec_harness,
                    evidence_category=cat,
                )
            )

        # Check Category 2: Engineering Invariants Pass
        elif std_name in INVARIANT_BENCHMARKS:
            iinfo = INVARIANT_BENCHMARKS[std_name]
            bench_file = iinfo["benchmark_file"]
            cap_id = iinfo["capability_id"]
            expected_cat = iinfo["expected_category"]
            expected_units = iinfo["units"]

            vrec = executed_records.get(cap_id)

            # Rule 1: Locate executed record
            if not vrec:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing executed capability record for {cap_id}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        rejection_reason=f"No execution record found in capability matrix for {cap_id}",
                    )
                )
                continue

            # Rule 2: Match capability ID
            if vrec.get("capability_id") != cap_id:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Capability ID mismatch: expected {cap_id}, got {vrec.get('capability_id')}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        rejection_reason="Capability ID mismatch",
                    )
                )
                continue

            # Rule 3: Require validation_result == PASS
            actual_res = vrec.get("validation_result")
            if actual_res != "PASS":
                failed_validations_count += 1
                fail_status = "FAIL" if actual_res == "FAIL" else "UNVERIFIED"
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status=fail_status,
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict=fail_status,
                        notes=f"Execution validation failed: {actual_res} ({vrec.get('reason')})",
                        actual_output=vrec.get("actual_values"),
                        expected_reference=vrec.get("numerical_reference") or iinfo["expected_reference"],
                        units=vrec.get("units") or expected_units,
                        tolerance=vrec.get("expected_tolerance") or iinfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result=actual_res or "UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=vrec.get("validation_category"),
                        rejection_reason=f"Validation result was {actual_res}",
                    )
                )
                continue

            # Rule 4: Require valid evidence category
            cat = vrec.get("validation_category")
            if cat != expected_cat:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Evidence category mismatch: expected {expected_cat}, got {cat}",
                        actual_output=vrec.get("actual_values"),
                        expected_reference=vrec.get("numerical_reference") or iinfo["expected_reference"],
                        units=vrec.get("units") or expected_units,
                        tolerance=vrec.get("expected_tolerance") or iinfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason=f"Evidence category mismatch: expected {expected_cat}, got {cat}",
                    )
                )
                continue

            # Rule 5: Require non-empty actual measured values
            actual_vals = vrec.get("actual_values")
            if not actual_vals or not isinstance(actual_vals, dict) or len(actual_vals) == 0:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing or empty actual measured values in record for {cap_id}",
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing or empty actual measured values",
                    )
                )
                continue

            # Rule 6: Require correct units
            units_val = vrec.get("units")
            if not units_val or units_val != expected_units:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Units mismatch or missing: expected {expected_units}, got {units_val}",
                        actual_output=actual_vals,
                        expected_reference=vrec.get("numerical_reference") or iinfo["expected_reference"],
                        units=units_val,
                        tolerance=vrec.get("expected_tolerance") or iinfo["tolerance"],
                        measured_deviation=vrec.get("measured_deviation"),
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Units mismatch or missing",
                    )
                )
                continue

            # Rule 7: Require expected reference and tolerance
            num_ref = vrec.get("numerical_reference")
            exp_tol = vrec.get("expected_tolerance")
            if not num_ref or not exp_tol:
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing numerical reference or expected tolerance for {cap_id}",
                        actual_output=actual_vals,
                        units=units_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing numerical reference or expected tolerance",
                    )
                )
                continue

            # Rule 8: Require measured deviation or reproducible comparison
            dev_val = vrec.get("measured_deviation")
            if not dev_val or dev_val == "N/A":
                missing_evidence_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing measured deviation for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=declared_runtime_sha,
                        harness_sha=declared_harness_sha,
                        evidence_category=cat,
                        rejection_reason="Missing or N/A measured deviation",
                    )
                )
                continue

            # Special check for Earth Grid (IEEE 80): require all 5 operands and all 3 comparisons
            if cap_id == "earth_grid":
                e_mesh = actual_vals.get("e_mesh_v")
                e_touch_allow = actual_vals.get("e_touch_allowable_v")
                e_touch_perim = actual_vals.get("e_touch_perimeter_v")
                e_step = actual_vals.get("e_step_v")
                e_step_allow = actual_vals.get("e_step_allowable_v")
                outcomes = actual_vals.get("actual_comparison_outcomes")

                missing_eg = []
                if e_mesh is None:
                    missing_eg.append("e_mesh_v")
                if e_touch_allow is None:
                    missing_eg.append("e_touch_allowable_v")
                if e_touch_perim is None:
                    missing_eg.append("e_touch_perimeter_v")
                if e_step is None:
                    missing_eg.append("e_step_v")
                if e_step_allow is None:
                    missing_eg.append("e_step_allowable_v")

                all_finite = False
                if not missing_eg:
                    try:
                        all_finite = all(
                            isinstance(v, (int, float)) and math.isfinite(float(v))
                            for v in [e_mesh, e_touch_allow, e_touch_perim, e_step, e_step_allow]
                        )
                    except (ValueError, TypeError):
                        all_finite = False

                comparisons_ok = (
                    isinstance(outcomes, dict)
                    and outcomes.get("e_mesh_safe") is True
                    and outcomes.get("e_touch_safe") is True
                    and outcomes.get("e_step_safe") is True
                )

                if missing_eg or not all_finite or not comparisons_ok:
                    missing_evidence_count += 1
                    rej = (
                        f"Missing required Earth Grid fields: {', '.join(missing_eg)}"
                        if missing_eg
                        else (
                            "Non-finite Earth Grid safety values"
                            if not all_finite
                            else "Earth Grid actual comparisons missing or failed"
                        )
                    )
                    results.append(
                        StandardAuditResult(
                            standard_name=std_name,
                            claim_count=len(claim_list),
                            test_reference_count=len(test_files),
                            source_files=src_files,
                            test_files=test_files,
                            text_coverage_status=text_status,
                            benchmark_status="UNVERIFIED",
                            benchmark_file=bench_file,
                            tolerance_pct=iinfo.get("tolerance_pct"),
                            max_error_pct=iinfo.get("max_error_pct"),
                            audit_verdict="UNVERIFIED",
                            notes=f"Incomplete Earth Grid safety evidence: {rej}",
                            actual_output=actual_vals,
                            expected_reference=num_ref,
                            units=units_val,
                            tolerance=exp_tol,
                            measured_deviation=dev_val,
                            validation_result="UNVERIFIED",
                            runtime_sha=declared_runtime_sha,
                            harness_sha=declared_harness_sha,
                            evidence_category=cat,
                            rejection_reason=rej,
                        )
                    )
                    continue

            # Rule 9 & 10: Provenance checks — require explicit per-record SHAs (no metadata fallback)
            rec_runtime = vrec.get("runtime_sha")
            rec_harness = vrec.get("harness_sha")
            if not rec_runtime:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing runtime_sha in execution record for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=None,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Missing runtime_sha in execution record for {cap_id}",
                    )
                )
                continue

            if not rec_harness:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Missing harness_sha in execution record for {cap_id}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=None,
                        evidence_category=cat,
                        rejection_reason=f"Missing harness_sha in execution record for {cap_id}",
                    )
                )
                continue

            if declared_runtime_sha and rec_runtime != declared_runtime_sha:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Runtime SHA mismatch: declared {declared_runtime_sha}, record has {rec_runtime}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Runtime SHA mismatch: declared {declared_runtime_sha}, record has {rec_runtime}",
                    )
                )
                continue

            if declared_harness_sha and rec_harness != declared_harness_sha:
                stale_or_mismatched_sha_count += 1
                results.append(
                    StandardAuditResult(
                        standard_name=std_name,
                        claim_count=len(claim_list),
                        test_reference_count=len(test_files),
                        source_files=src_files,
                        test_files=test_files,
                        text_coverage_status=text_status,
                        benchmark_status="UNVERIFIED",
                        benchmark_file=bench_file,
                        tolerance_pct=iinfo.get("tolerance_pct"),
                        max_error_pct=iinfo.get("max_error_pct"),
                        audit_verdict="UNVERIFIED",
                        notes=f"Harness SHA mismatch: declared {declared_harness_sha}, record has {rec_harness}",
                        actual_output=actual_vals,
                        expected_reference=num_ref,
                        units=units_val,
                        tolerance=exp_tol,
                        measured_deviation=dev_val,
                        validation_result="UNVERIFIED",
                        runtime_sha=rec_runtime,
                        harness_sha=rec_harness,
                        evidence_category=cat,
                        rejection_reason=f"Harness SHA mismatch: declared {declared_harness_sha}, record has {rec_harness}",
                    )
                )
                continue

            # Genuine verified engineering invariants pass!
            results.append(
                StandardAuditResult(
                    standard_name=std_name,
                    claim_count=len(claim_list),
                    test_reference_count=len(test_files),
                    source_files=src_files,
                    test_files=test_files,
                    text_coverage_status=text_status,
                    benchmark_status="ENGINEERING_INVARIANTS_PASS",
                    benchmark_file=bench_file,
                    tolerance_pct=iinfo.get("tolerance_pct"),
                    max_error_pct=iinfo.get("max_error_pct"),
                    audit_verdict="ENGINEERING_INVARIANTS_PASS",
                    notes=iinfo.get("notes") or iinfo["description"],
                    actual_output=actual_vals,
                    expected_reference=num_ref,
                    units=units_val,
                    tolerance=exp_tol,
                    measured_deviation=dev_val,
                    validation_result="PASS",
                    runtime_sha=rec_runtime,
                    harness_sha=rec_harness,
                    evidence_category=cat,
                )
            )

        # Check Category 3: Guidance Standards (Textual presence only)
        else:
            audit_verdict = text_status
            notes = GUIDANCE_STANDARDS.get(
                std_name, "Reference citation only; no discrete numerical benchmark."
            )
            results.append(
                StandardAuditResult(
                    standard_name=std_name,
                    claim_count=len(claim_list),
                    test_reference_count=len(test_files),
                    source_files=src_files,
                    test_files=test_files,
                    text_coverage_status=text_status,
                    benchmark_status="TEST_REFERENCE_PRESENT" if has_tests else "UNTESTED_CLAIM",
                    benchmark_file=None,
                    tolerance_pct=None,
                    max_error_pct=None,
                    audit_verdict=audit_verdict,
                    notes=notes,
                    actual_output=None,
                    expected_reference=None,
                    units=None,
                    tolerance=None,
                    measured_deviation=None,
                    validation_result="UNVERIFIED",
                    runtime_sha=declared_runtime_sha,
                    harness_sha=declared_harness_sha,
                    evidence_category="TEXTUAL_GUIDANCE_REFERENCE",
                )
            )

    untested_count = sum(1 for r in results if r.text_coverage_status == "UNTESTED_CLAIM")
    numerical_count = sum(1 for r in results if r.benchmark_status == "NUMERICAL_BENCHMARK_MATCH")
    invariants_count = sum(1 for r in results if r.benchmark_status == "ENGINEERING_INVARIANTS_PASS")
    text_ref_count = sum(1 for r in results if r.benchmark_status == "TEST_REFERENCE_PRESENT")

    summary = AuditSummary(
        total_standards_cited=len(results),
        numerical_benchmarks_verified_count=numerical_count,
        physical_invariants_verified_count=invariants_count,
        textual_references_present_count=text_ref_count,
        missing_evidence_count=missing_evidence_count,
        failed_validations_count=failed_validations_count,
        stale_or_mismatched_sha_count=stale_or_mismatched_sha_count,
        untested_claims_count=untested_count,
        runtime_sha=declared_runtime_sha,
        harness_sha=declared_harness_sha,
        methodology_notice=(
            "HONEST EVIDENCE NOTICE: Standards are categorized by empirical verification level. "
            "NUMERICAL_BENCHMARK_MATCH: Executed against textbook benchmark with explicit tolerance. "
            "ENGINEERING_INVARIANTS_PASS: Physical invariants and parametric safety boundaries verified. "
            "TEST_REFERENCE_PRESENT: Reference citations in test suite only; does NOT constitute certification."
        ),
        results=results,
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit engineering claims with execution-based evidence separation")
    parser.add_argument("--json", action="store_true", help="Output JSON format")
    parser.add_argument("--strict", action="store_true", help="Fail if any execution-based standard lacks verified evidence, fails validation, or has mismatched provenance SHAs")
    parser.add_argument("--matrix", type=str, default=None, help="Path to engineering_capabilities_matrix.json")
    parser.add_argument("--runtime-sha", type=str, default=None, help="Expected candidate release SHA")
    parser.add_argument("--harness-sha", type=str, default=None, help="Expected verification harness SHA")
    args = parser.parse_args()

    matrix_p = Path(args.matrix) if args.matrix else None
    summary = audit_claims(
        matrix_path=matrix_p,
        expected_runtime_sha=args.runtime_sha,
        expected_harness_sha=args.harness_sha,
        strict=args.strict,
    )

    if args.json:
        out_dict = asdict(summary)
        print(json.dumps(out_dict, indent=2))
    else:
        print("\n==========================================================================================")
        print("   AhmedETAP Engineering Standards Audit (Execution-Based Verification)")
        print("==========================================================================================\n")
        print(f"{'Standard':<15} | {'Claims':<6} | {'Test Refs':<9} | {'Category':<25} | {'Empirical Status / Description'}")
        print(f"{'-'*15}-+-{'-'*6}-+-{'-'*9}-+-{'-'*25}-+---------------------------------------------")
        for r in summary.results:
            if r.benchmark_status == "NUMERICAL_BENCHMARK_MATCH":
                cat_badge = "[NUMERICAL MATCH]"
            elif r.benchmark_status == "ENGINEERING_INVARIANTS_PASS":
                cat_badge = "[INVARIANTS PASS]"
            elif r.benchmark_status in ("FAIL", "UNVERIFIED"):
                cat_badge = f"[{r.benchmark_status}]"
            else:
                cat_badge = "[GUIDANCE/REF]"
            desc_str = f"{cat_badge} {r.notes[:42]}"
            print(f"{r.standard_name:<15} | {r.claim_count:<6} | {r.test_reference_count:<9} | {r.benchmark_status:<25} | {desc_str}")

        print("\n------------------------------------------------------------------------------------------")
        print("AUDIT SUMMARY & METHODOLOGY:")
        print(f"  * Total Standards Cited in Codebase         : {summary.total_standards_cited}")
        print(f"  * Numerical Benchmarks Verified (Exact Match): {summary.numerical_benchmarks_verified_count} / {summary.total_standards_cited}")
        print(f"  * Physical Invariants Verified (Check Passed): {summary.physical_invariants_verified_count} / {summary.total_standards_cited}")
        print(f"  * Textual References Present (Guidance/Ref) : {summary.textual_references_present_count} / {summary.total_standards_cited}")
        print(f"  * Missing Execution Evidence                 : {summary.missing_evidence_count}")
        print(f"  * Failed Validations                         : {summary.failed_validations_count}")
        print(f"  * Stale / Mismatched SHA Provenance          : {summary.stale_or_mismatched_sha_count}")
        print(f"  * Untested Claims                            : {summary.untested_claims_count}")
        print("\n  HONEST EVIDENCE NOTICE: Textual references indicate code citations, NOT third-party standard certification.")
        print("------------------------------------------------------------------------------------------\n")

    if args.strict:
        has_blockers = (
            summary.untested_claims_count > 0
            or summary.missing_evidence_count > 0
            or summary.failed_validations_count > 0
            or summary.stale_or_mismatched_sha_count > 0
        )
        if has_blockers:
            print(f"[STRICT MODE FAILURE] Audit failed with blockers: missing={summary.missing_evidence_count}, failed={summary.failed_validations_count}, sha_mismatch={summary.stale_or_mismatched_sha_count}, untested={summary.untested_claims_count}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
