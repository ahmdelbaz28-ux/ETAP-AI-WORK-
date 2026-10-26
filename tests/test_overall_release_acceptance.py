"""Unit tests for evaluate_overall_release_acceptance in scripts/test_all_engineering_capabilities.py.

Verifies that all 5 mandatory release gates are evaluated fail-closed:
1. Staging Infrastructure Readiness Gate
2. Required 18-Capability Engineering Gate
3. Authenticated Incremental SSE Streaming Gate (Direct Origin)
4. Authenticated Incremental SSE Streaming Gate (Worker Proxy)
5. GitHub CI Verification Gate (latest check run attempt per name, excluding CD staging jobs)
"""

import json
import pytest
from scripts.ci_check_evaluator import DEFAULT_REQUIRED_CI_CHECKS
from scripts.test_all_engineering_capabilities import evaluate_overall_release_acceptance


def make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True, direct_blocked=False, worker_blocked=False):
    e2e_json = tmp_path / "staging_e2e_results.json"
    e2e_data = {
        "e2e_acceptance_metadata": {
            "candidate_release_sha": sha,
            "overall_status": "PASS" if (direct_pass and worker_pass) else "BLOCKED",
            "overall_e2e_gate_passed": direct_pass and worker_pass,
        },
        "endpoints": {
            "direct_origin": {
                "sse_status": "PASS" if direct_pass else ("BLOCKED" if direct_blocked else "FAIL"),
                "sse_incremental": direct_pass,
                "terminal_event_verified": direct_pass,
                "blocker": "503 No LLM configured" if direct_blocked else None,
            },
            "worker_proxy": {
                "sse_status": "PASS" if worker_pass else ("BLOCKED" if worker_blocked else "FAIL"),
                "sse_incremental": worker_pass,
                "terminal_event_verified": worker_pass,
                "blocker": "503 No LLM configured" if worker_blocked else None,
            },
        },
    }
    e2e_json.write_text(json.dumps(e2e_data), encoding="utf-8")
    return str(e2e_json)


def make_valid_ci_checks():
    runs = []
    for idx, name in enumerate(DEFAULT_REQUIRED_CI_CHECKS, 1):
        runs.append({
            "id": idx * 100,
            "name": name,
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "runner_id": 12345,
            "steps": [{"name": "Step 1"}],
        })
    return runs


def test_all_five_gates_pass(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is True
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE ACCEPTED"
    assert res["infra_readiness_passed"] is True
    assert res["capability_matrix_gate_passed"] is True
    assert res["sse_streaming_gate_passed"] is True
    assert res["sse_direct_gate_passed"] is True
    assert res["sse_worker_gate_passed"] is True
    assert res["ci_checks_gate_passed"] is True
    assert len(res["blockers"]) == 0


def test_infra_readiness_failure_blocks_release(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=False,
        infra_readiness_verdict="BLOCKED_INFRASTRUCTURE",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=["BLOCKED_DB_NOT_POSTGRES: Database is SQLite"],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["infra_readiness_passed"] is False
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    assert any("BLOCKED_DB_NOT_POSTGRES" in b for b in res["blockers"])
    assert any("INFRASTRUCTURE_GATE_FAILED" in b for b in res["blockers"])


def test_capability_matrix_failure_blocks_release(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=False,
        required_18_verdict="18_CAPABILITIES_PARTIAL (17/18 verified)",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=["BLOCKED_CAPABILITY: short_circuit failed"],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["capability_matrix_gate_passed"] is False
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    assert any("CAPABILITY_MATRIX_GATE_FAILED" in b for b in res["blockers"])


def test_sse_streaming_failure_blocks_release(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=False, worker_pass=True, direct_blocked=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["sse_streaming_gate_passed"] is False
    assert res["sse_direct_gate_passed"] is False
    assert res["sse_worker_gate_passed"] is True
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    assert any("AUTHENTICATED_SSE_DIRECT_BLOCKED" in b for b in res["blockers"])


def test_ci_checks_failure_blocks_release(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    # Start with valid checks, but make Unit Tests fail with runner allocation failure
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["ci_checks_gate_passed"] is False
    assert res["ci_checks_verdict"] == "BLOCKED_EXTERNAL_CI_RUNNER"
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    assert any("BLOCKED_EXTERNAL_CI_RUNNER" in b for b in res["blockers"])


def test_missing_e2e_file_fails_closed():
    sha = "a" * 40
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path="non_existent_e2e_report.json",
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["sse_streaming_gate_passed"] is False
    assert any("BLOCKED_E2E_ARTIFACT_MISSING" in b for b in res["blockers"])


def test_sha_mismatch_in_e2e_fails_closed(tmp_path):
    sha = "a" * 40
    other_sha = "b" * 40
    e2e_path = make_valid_e2e_json(tmp_path, other_sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert any("BLOCKED_E2E_SHA_MISMATCH" in b for b in res["blockers"])
