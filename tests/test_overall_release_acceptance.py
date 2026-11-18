"""Unit tests for evaluate_overall_release_acceptance in scripts/test_all_engineering_capabilities.py.

Verifies that all 5 mandatory release gates are evaluated fail-closed:
1. Staging Infrastructure Readiness Gate
2. Required 18-Capability Engineering Gate
3. Authenticated Incremental SSE Streaming Gate (Direct Origin)
4. Authenticated Incremental SSE Streaming Gate (Worker Proxy)
5. GitHub CI Verification Gate (latest check run attempt per name, excluding CD staging jobs)
"""

import json
from unittest.mock import patch

import pytest

from scripts.ci_check_evaluator import DEFAULT_REQUIRED_CI_CHECKS
from scripts.run_local_substitute_checks import SUITE_FILES, validate_test_results
from scripts.test_all_engineering_capabilities import (
    REQUIRED_SUBSTITUTE_SUITES,
    evaluate_overall_release_acceptance,
)


def make_valid_e2e_json(
    tmp_path,
    sha,
    direct_pass=True,
    worker_pass=True,
    direct_blocked=False,
    worker_blocked=False,
    include_timestamp=True,
    direct_user_auth=True,
    worker_user_auth=True,
    direct_buffered=False,
    worker_buffered=False,
    direct_content_type="text/event-stream",
    worker_content_type="text/event-stream",
    direct_chunks=None,
    worker_chunks=None,
    direct_duration=None,
    worker_duration=None,
    direct_timings=None,
    worker_timings=None,
    runtime_candidate_sha=None,
    verification_harness_sha=None,
    direct_http=200,
    worker_http=200,
    tested_source_sha=None,
    include_tested_source_sha=True,
    overall_status=None,
    overall_e2e_gate_passed=None,
    exit_code=None,
    direct_sse_passed=None,
    worker_sse_passed=None,
):
    e2e_json = tmp_path / "staging_e2e_results.json"
    is_pass = direct_pass and worker_pass

    d_chunks = (3 if direct_pass else 0) if direct_chunks is None else direct_chunks
    w_chunks = (3 if worker_pass else 0) if worker_chunks is None else worker_chunks
    d_dur = (0.15 if direct_pass else 0.0) if direct_duration is None else direct_duration
    w_dur = (0.15 if worker_pass else 0.0) if worker_duration is None else worker_duration

    if direct_timings is not None:
        d_timings = direct_timings
    else:
        d_timings = [i * (d_dur / max(1, d_chunks - 1)) for i in range(d_chunks)] if d_chunks > 0 else []

    if worker_timings is not None:
        w_timings = worker_timings
    else:
        w_timings = [i * (w_dur / max(1, w_chunks - 1)) for i in range(w_chunks)] if w_chunks > 0 else []

    if overall_status is not None:
        final_overall_status = overall_status
    elif is_pass:
        final_overall_status = "PASS"
    elif direct_blocked or worker_blocked:
        final_overall_status = "BLOCKED"
    else:
        final_overall_status = "FAIL"

    if overall_e2e_gate_passed is not None:
        final_overall_e2e_gate_passed = overall_e2e_gate_passed
    else:
        final_overall_e2e_gate_passed = is_pass

    if exit_code is not None:
        final_exit_code = exit_code
    elif is_pass:
        final_exit_code = 0
    elif direct_blocked or worker_blocked:
        final_exit_code = 2
    else:
        final_exit_code = 1

    final_direct_sse_passed = direct_sse_passed if direct_sse_passed is not None else direct_pass
    final_worker_sse_passed = worker_sse_passed if worker_sse_passed is not None else worker_pass

    meta = {
        "candidate_release_sha": sha,
        "runtime_candidate_sha": runtime_candidate_sha or sha,
        "tested_runtime_sha": runtime_candidate_sha or sha,
        "verification_harness_sha": verification_harness_sha or sha,
        "require_login": True,
        "overall_status": final_overall_status,
        "overall_e2e_gate_passed": final_overall_e2e_gate_passed,
        "exit_code": final_exit_code,
        "direct_sse_passed": final_direct_sse_passed,
        "worker_sse_passed": final_worker_sse_passed,
    }
    if include_tested_source_sha:
        meta["tested_source_sha"] = tested_source_sha or verification_harness_sha or sha
    if include_timestamp:
        meta["execution_timestamp"] = "2026-10-27T08:00:00+00:00"

    e2e_data = {
        "e2e_acceptance_metadata": meta,
        "endpoints": {
            "direct_origin": {
                "target": "https://bazahmedux-ahmedetap.hf.space",
                "http_status": direct_http if direct_pass else (503 if direct_blocked else 500),
                "sse_status": "PASS" if direct_pass else ("BLOCKED" if direct_blocked else "FAIL"),
                "sse_incremental": direct_pass,
                "terminal_event_verified": direct_pass,
                "sse_chunks": d_chunks,
                "sse_duration_sec": d_dur,
                "arrival_offsets_sec": d_timings,
                "sse_buffered": direct_buffered,
                "content_type": direct_content_type,
                "user_authenticated": direct_user_auth,
                "blocker": "503 No LLM configured" if direct_blocked else None,
            },
            "worker_proxy": {
                "target": "https://ahmedetap-staging-proxy.ahmedetap.workers.dev",
                "http_status": worker_http if worker_pass else (503 if worker_blocked else 500),
                "sse_status": "PASS" if worker_pass else ("BLOCKED" if worker_blocked else "FAIL"),
                "sse_incremental": worker_pass,
                "terminal_event_verified": worker_pass,
                "sse_chunks": w_chunks,
                "sse_duration_sec": w_dur,
                "arrival_offsets_sec": w_timings,
                "sse_buffered": worker_buffered,
                "content_type": worker_content_type,
                "user_authenticated": worker_user_auth,
                "blocker": "503 No LLM configured" if worker_blocked else None,
            },
        },
    }
    e2e_json.write_text(json.dumps(e2e_data), encoding="utf-8")
    return str(e2e_json)


def make_valid_local_substitute_evidence(
    sha,
    runtime_sha=None,
    harness_sha=None,
    tested_source_sha=None,
    total_tests=143,
    failed_tests=0,
    skipped_tests=0,
    exit_code=0,
    waiver_type="OWNER_AUTHORIZED_STAGING_CI_WAIVER",
    waiver_scope="STAGING_ONLY",
    authorization="OWNER_AUTHORIZED_STAGING_CI_WAIVER",
    w_scope="STAGING_ONLY",
    include_timestamp=True,
    timestamp_str=None,
    suites=None,
    commands_run=None,
    reason=None,
    all_passed=True,
):
    rt_sha = runtime_sha or sha
    h_sha = harness_sha or sha
    src_sha = tested_source_sha or h_sha
    now_iso = timestamp_str or "2026-10-27T08:00:00+00:00"

    if suites is None:
        suites = {}
        per_suite = total_tests // len(REQUIRED_SUBSTITUTE_SUITES)
        rem = total_tests % len(REQUIRED_SUBSTITUTE_SUITES)
        for i, s_file in enumerate(REQUIRED_SUBSTITUTE_SUITES):
            cnt = per_suite + (rem if i == 0 else 0)
            suites[s_file] = {
                "count": cnt,
                "passed": cnt if failed_tests == 0 and skipped_tests == 0 else max(0, cnt - failed_tests - skipped_tests),
                "failed": failed_tests if i == 0 else 0,
                "skipped": skipped_tests if i == 0 else 0,
                "status": "PASS" if failed_tests == 0 and skipped_tests == 0 else "FAIL",
            }

    passed_cnt = total_tests - failed_tests - skipped_tests
    evidence = {
        "ci_waiver_type": waiver_type,
        "ci_waiver_scope": waiver_scope,
        "authorization": authorization,
        "waiver_scope": w_scope,
        "runtime_candidate_sha": rt_sha,
        "candidate_sha": rt_sha,
        "tested_runtime_sha": rt_sha,
        "tested_sha": rt_sha,
        "tested_source_sha": src_sha,
        "verification_harness_sha": h_sha,
        "all_substitute_checks_passed": all_passed,
        "total_tests": total_tests,
        "passed_tests": passed_cnt,
        "failed_tests": failed_tests,
        "skipped_tests": skipped_tests,
        "exit_code": exit_code,
        "summary": {
            "total_tests": total_tests,
            "passed": passed_cnt,
            "failed": failed_tests,
            "skipped": skipped_tests,
            "exit_code": exit_code,
        },
        "suites": suites,
        "commands_run": commands_run or ["pytest tests/ -v"],
        "reason": reason or "GitHub Actions hosted-runner quota exhausted on account; owner authorized transparent local substitute verification for Staging gate.",
    }
    if include_timestamp:
        evidence["execution_timestamp"] = now_iso
        evidence["start_time"] = now_iso
        evidence["end_time"] = now_iso
    return evidence


def make_valid_ci_checks():
    runs = []
    for idx, name in enumerate(DEFAULT_REQUIRED_CI_CHECKS, 1):
        runs.append(
            {
                "id": idx * 100,
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "runner_id": 12345,
                "steps": [{"name": "Step 1"}],
            }
        )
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
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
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
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
    assert any("CAPABILITY_MATRIX_GATE_FAILED" in b for b in res["blockers"])


def test_sse_streaming_failure_blocks_release(tmp_path):
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=False, worker_pass=True, direct_blocked=True
    )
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
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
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
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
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


def test_unwaived_gate_remains_blocked_when_ci_fails(tmp_path):
    """Rule 1: Standard unwaived gate remains blocked if required GitHub checks failed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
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
        ci_waiver_authorized=False,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["github_ci_checks_passed"] is False
    assert res["github_actions_status"] == "BLOCKED_HOSTED_RUNNER_QUOTA_OWNER_CONFIRMED"
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
    assert any("BLOCKED_EXTERNAL_CI_RUNNER" in b for b in res["blockers"])


def test_owner_authorized_staging_ci_waiver_succeeds(tmp_path):
    """Rule 2: Explicitly authorized Staging path accepts CI waiver when local substitute checks genuinely pass."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    local_evidence = make_valid_local_substitute_evidence(sha)

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )

    assert res["github_ci_status"] == "BLOCKED_HOSTED_RUNNER_QUOTA"
    assert res["github_ci_checks_passed"] is False  # Never faked as true!
    assert res["local_substitute_checks_passed"] is True
    assert res["ci_gate_status"] == "PASS_LOCAL_SUBSTITUTE_ONLY_PENDING_HOSTED_CI"
    assert res["staging_technical_acceptance"] == "PASS_LOCAL_SUBSTITUTE_CONFIRMED"
    assert res["release_gate_status"] == "BLOCKED_ON_HOSTED_CI_QUOTA"
    assert res["overall_release_gate_passed"] is False  # Cannot pass hosted CI gate while quota exhausted
    assert res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (HOSTED RUNNER QUOTA EXHAUSTED)"
    assert any("BLOCKED_ON_HOSTED_CI_QUOTA" in b for b in res["blockers"])


def test_ci_waiver_rejected_when_local_tests_fail(tmp_path):
    """Rule 3a: Waiver is rejected if local substitute checks failed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    ci_runs[0]["conclusion"] = "failure"
    ci_runs[0]["runner_id"] = 0
    ci_runs[0]["steps"] = []

    local_evidence = make_valid_local_substitute_evidence(
        sha, all_passed=False, failed_tests=1, exit_code=1
    )

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=False,
        local_substitute_evidence=local_evidence,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_CHECKS_FAILED" in b for b in res["blockers"])


def test_ci_waiver_rejected_when_sha_mismatch(tmp_path):
    """Rule 3b: Waiver is rejected if local evidence references another SHA."""
    sha = "a" * 40
    other_sha = "c" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    local_evidence = make_valid_local_substitute_evidence(
        sha, runtime_sha=other_sha, harness_sha=other_sha, tested_source_sha=other_sha
    )

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )

    assert res["overall_release_gate_passed"] is False
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_SHA_MISMATCH" in b for b in res["blockers"])


def test_ci_waiver_rejected_for_invalid_scope_or_production(tmp_path):
    """Rule 4: Missing waiver, invalid waiver scope, or production target cannot use exception."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    local_evidence = make_valid_local_substitute_evidence(sha)

    # Case A: Target is production
    res_prod = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="production",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )
    assert res_prod["overall_release_gate_passed"] is False
    assert res_prod["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_SCOPE_VIOLATION" in b for b in res_prod["blockers"])

    # Case B: Scope is not STAGING_ONLY
    res_scope = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="GLOBAL",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )
    assert res_scope["overall_release_gate_passed"] is False
    assert res_scope["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_SCOPE_VIOLATION" in b for b in res_scope["blockers"])


def test_ci_waiver_cannot_override_blocked_sse(tmp_path):
    """Rule 5: The CI waiver cannot override a failed or blocked SSE gate."""
    sha = "a" * 40
    # Direct SSE is blocked
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=False, worker_pass=True, direct_blocked=True
    )
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    local_evidence = make_valid_local_substitute_evidence(sha)

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )

    # Release MUST remain BLOCKED!
    assert res["overall_release_gate_passed"] is False
    assert (
        res["overall_release_verdict"] == "STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)"
    )
    assert res["local_substitute_checks_passed"] is True
    assert res["ci_gate_status"] == "PASS_LOCAL_SUBSTITUTE_ONLY_PENDING_HOSTED_CI"
    assert res["sse_streaming_gate_passed"] is False
    assert any("AUTHENTICATED_SSE_DIRECT_BLOCKED" in b for b in res["blockers"])


def test_e2e_artifact_missing_timestamp_fails_closed(tmp_path):
    """E2E provenance: missing execution_timestamp fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=True, worker_pass=True, include_timestamp=False
    )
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
    assert any("BLOCKED_E2E_PROVENANCE_MISSING" in b for b in res["blockers"])


def test_e2e_artifact_missing_user_jwt_fails_closed(tmp_path):
    """Authentication evidence: missing user authentication evidence fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=True, worker_pass=True, direct_user_auth=False
    )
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
    assert any("BLOCKED_AUTH_EVIDENCE_MISSING" in b for b in res["blockers"])


def test_e2e_artifact_buffered_stream_fails_closed(tmp_path):
    """Streaming safety: buffered SSE stream fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=True, worker_pass=True, direct_buffered=True
    )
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


def test_candidate_sha_malformed_fails_closed(tmp_path):
    """Evidence integrity: non-40-hex SHA fails closed."""
    e2e_path = make_valid_e2e_json(tmp_path, "a" * 40, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha="invalid_short_sha",
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )

    assert res["overall_release_gate_passed"] is False
    assert any("BLOCKED_CANDIDATE_SHA_INVALID" in b for b in res["blockers"])


def test_ci_waiver_rejects_non_staging_target_env(tmp_path):
    """Target env restriction: CI waiver requires target env strictly 'staging'."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    local_evidence = make_valid_local_substitute_evidence(sha)

    for env in ["dev", "test", "development", ""]:
        res = evaluate_overall_release_acceptance(
            infra_readiness_passed=True,
            infra_readiness_verdict="VERIFIED_READY",
            capability_matrix_passed=True,
            required_18_verdict="18_CAPABILITIES_VERIFIED",
            e2e_json_path=e2e_path,
            candidate_release_sha=sha,
            existing_blockers=[],
            ci_waiver_authorized=True,
            ci_waiver_scope="STAGING_ONLY",
            ci_waiver_target_env=env,
            local_substitute_checks_passed=True,
            local_substitute_evidence=local_evidence,
        )
        assert res["local_substitute_checks_passed"] is False
        assert any("BLOCKED_CI_WAIVER_SCOPE_VIOLATION" in b for b in res["blockers"])


def test_ci_waiver_rejected_when_github_actions_failed(tmp_path):
    """Executed CI failure protection: CI waiver rejected if GitHub Actions checks failed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = [
        {
            "id": 100,
            "name": "Frontend Lint Gate",
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 1,
            "runner_id": 12345,
            "steps": [{"name": "Run linter", "conclusion": "failure"}],
        }
    ]
    local_evidence = make_valid_local_substitute_evidence(sha)

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=local_evidence,
    )
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_EXECUTED_FAILURE" in b for b in res["blockers"])


def test_ci_waiver_rejects_invalid_waiver_type_or_scope_in_evidence(tmp_path):
    """Deep structural validation: evidence waiver type and scope."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # Invalid waiver type
    ev_bad_type = make_valid_local_substitute_evidence(sha, waiver_type="ARBITRARY_WAIVER")
    res_bad_type = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_bad_type,
    )
    assert res_bad_type["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_INVALID_TYPE" in b for b in res_bad_type["blockers"])

    # Invalid scope in evidence
    ev_bad_scope = make_valid_local_substitute_evidence(sha, waiver_scope="ALL")
    res_bad_scope = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_bad_scope,
    )
    assert res_bad_scope["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_INVALID_SCOPE" in b for b in res_bad_scope["blockers"])


def test_ci_waiver_rejects_invalid_timestamp_in_evidence(tmp_path):
    """Deep structural validation: evidence timestamp format."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    ev = make_valid_local_substitute_evidence(sha, timestamp_str="not-a-valid-timestamp")
    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev,
    )
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_TIMESTAMP_INVALID" in b for b in res["blockers"])


def test_ci_waiver_rejects_zero_or_failed_test_counts_in_evidence(tmp_path):
    """Deep structural validation: test counts in evidence."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # 0 tests reported
    ev_zero = make_valid_local_substitute_evidence(sha, total_tests=0)
    res_zero = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_zero,
    )
    assert res_zero["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_NO_TESTS" in b for b in res_zero["blockers"])

    # Failed test in evidence
    ev_failed = make_valid_local_substitute_evidence(
        sha, total_tests=100, failed_tests=1, exit_code=1, all_passed=False
    )
    res_failed = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_failed,
    )
    assert res_failed["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_COUNTS_INVALID" in b for b in res_failed["blockers"])


def test_ci_waiver_rejects_suite_failure_or_sum_mismatch(tmp_path):
    """Deep structural validation: suite status and counts sum match."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # Suite failed
    ev_suite_fail = make_valid_local_substitute_evidence(sha)
    ev_suite_fail["suites"][REQUIRED_SUBSTITUTE_SUITES[0]]["status"] = "FAIL"
    ev_suite_fail["suites"][REQUIRED_SUBSTITUTE_SUITES[0]]["failed"] = 1
    res_suite_fail = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_suite_fail,
    )
    assert res_suite_fail["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_SUITE_FAILED" in b for b in res_suite_fail["blockers"])

    # Suite counts sum mismatch
    ev_sum_mismatch = make_valid_local_substitute_evidence(sha)
    ev_sum_mismatch["suites"][REQUIRED_SUBSTITUTE_SUITES[0]]["count"] += 5
    res_sum_mismatch = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev_sum_mismatch,
    )
    assert res_sum_mismatch["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_SUITE_SUM_MISMATCH" in b for b in res_sum_mismatch["blockers"])


def test_e2e_artifact_missing_or_invalid_content_type_fails_closed(tmp_path):
    """SSE contract: missing or non-text/event-stream content_type fails closed."""
    sha = "a" * 40
    ci_runs = make_valid_ci_checks()

    # Missing content type
    e2e_missing = make_valid_e2e_json(tmp_path, sha, direct_content_type=None)
    res_missing = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_missing,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )
    assert res_missing["sse_direct_gate_passed"] is False

    # Invalid content type
    e2e_invalid = make_valid_e2e_json(tmp_path, sha, direct_content_type="application/json")
    res_invalid = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_invalid,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )
    assert res_invalid["sse_direct_gate_passed"] is False


def test_e2e_artifact_chunks_under_two_fails_closed(tmp_path):
    """SSE contract: chunk count < 2 fails closed."""
    sha = "a" * 40
    ci_runs = make_valid_ci_checks()
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_chunks=1, direct_timings=[0.0])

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
    assert res["sse_direct_gate_passed"] is False


def test_e2e_artifact_duration_under_tenth_second_fails_closed(tmp_path):
    """SSE contract: duration < 0.10s fails closed."""
    sha = "a" * 40
    ci_runs = make_valid_ci_checks()
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_duration=0.04, direct_timings=[0.0, 0.04])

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
    assert res["sse_direct_gate_passed"] is False


def test_separate_runtime_vs_harness_sha_accepted(tmp_path):
    """Provenance: separate runtime candidate SHA vs test harness SHA accepted."""
    runtime_sha = "1" * 40
    harness_sha = "2" * 40
    ci_runs = make_valid_ci_checks()

    e2e_path = make_valid_e2e_json(
        tmp_path,
        sha=runtime_sha,
        runtime_candidate_sha=runtime_sha,
        verification_harness_sha=harness_sha,
    )

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=runtime_sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
    )
    assert res["overall_release_gate_passed"] is True
    assert res["sse_streaming_gate_passed"] is True


def test_runner_validation_missing_suite():
    """Runner validation: missing required suite is rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES[:-1]}
    summary = {"total_tests": 110, "passed": 110, "failed": 0, "skipped": 0, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("Missing required suite" in v for v in violations)


def test_runner_validation_empty_suite():
    """Runner validation: suite with 0 tests is rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    suites[SUITE_FILES[0]]["count"] = 0
    suites[SUITE_FILES[0]]["passed"] = 0
    summary = {"total_tests": 110, "passed": 110, "failed": 0, "skipped": 0, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("has no discovered tests" in v for v in violations)


def test_runner_validation_count_mismatch():
    """Runner validation: sum of suite counts != total_tests is rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    summary = {"total_tests": 150, "passed": 120, "failed": 0, "skipped": 0, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("does not match summary total" in v for v in violations)


def test_runner_validation_inconsistent_summary():
    """Runner validation: inconsistent summary counts are rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    summary = {"total_tests": 120, "passed": 115, "failed": 0, "skipped": 0, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("does not match summary passed" in v for v in violations)


def test_runner_validation_skipped_test():
    """Runner validation: skipped test is rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    suites[SUITE_FILES[0]]["skipped"] = 1
    suites[SUITE_FILES[0]]["status"] = "FAIL"
    summary = {"total_tests": 120, "passed": 119, "failed": 0, "skipped": 1, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("skipped tests" in v for v in violations)


def test_runner_validation_failed_test():
    """Runner validation: failed test is rejected."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    suites[SUITE_FILES[0]]["failed"] = 1
    suites[SUITE_FILES[0]]["status"] = "FAIL"
    summary = {"total_tests": 120, "passed": 119, "failed": 1, "skipped": 0, "exit_code": 1}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is False
    assert any("failed tests" in v for v in violations)


def test_runner_validation_all_passed():
    """Runner validation: clean complete 12 suites pass."""
    suites = {s: {"count": 10, "passed": 10, "failed": 0, "skipped": 0, "status": "PASS"} for s in SUITE_FILES}
    summary = {"total_tests": 120, "passed": 120, "failed": 0, "skipped": 0, "exit_code": 0}
    passed, violations = validate_test_results(suites, summary, SUITE_FILES)
    assert passed is True
    assert len(violations) == 0


def test_github_query_exception_reports_probe_error_not_quota_failure(tmp_path):
    """Classification: generic GitHub query exception reports probe error, not quota confirmation."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    with patch("subprocess.check_output", side_effect=Exception("network timeout on gh cli")):
        res = evaluate_overall_release_acceptance(
            infra_readiness_passed=True,
            infra_readiness_verdict="VERIFIED_READY",
            capability_matrix_passed=True,
            required_18_verdict="18_CAPABILITIES_VERIFIED",
            e2e_json_path=e2e_path,
            candidate_release_sha=sha,
            existing_blockers=[],
            ci_check_runs=None,
            ci_waiver_authorized=False,
        )
    assert res["github_actions_status"] == "BLOCKED_CI_PROBE_ERROR"
    assert res["github_actions_status"] != "BLOCKED_HOSTED_RUNNER_QUOTA_OWNER_CONFIRMED"
    assert any("BLOCKED_CI_PROBE_ERROR" in b for b in res["blockers"])


def test_e2e_artifact_missing_tested_source_sha_fails_closed(tmp_path):
    """E2E provenance: missing tested_source_sha in metadata fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, include_tested_source_sha=False)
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
    assert any("BLOCKED_E2E_TESTED_SOURCE_SHA_MISSING" in b for b in res["blockers"])


def test_e2e_artifact_nonzero_exit_code_fails_closed(tmp_path):
    """E2E metadata: nonzero exit code fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, exit_code=2)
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
    assert any("BLOCKED_E2E_EXIT_CODE_NONZERO" in b for b in res["blockers"])


def test_e2e_artifact_false_direct_or_worker_flags_fails_closed(tmp_path):
    """E2E metadata: false direct_sse_passed or worker_sse_passed fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_sse_passed=False)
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
    assert any("BLOCKED_E2E_DIRECT_SSE_FLAG_FALSE" in b for b in res["blockers"])


def test_e2e_artifact_timing_chunks_mismatch_fails_closed(tmp_path):
    """SSE timing integrity: arrival_offsets length mismatch with declared chunks fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_chunks=3, direct_timings=[0.0, 0.15])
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
    assert res["sse_direct_gate_passed"] is False


def test_e2e_artifact_non_200_http_status_fails_closed(tmp_path):
    """HTTP status: endpoint status not 200 fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_http=500)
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
    assert res["sse_direct_gate_passed"] is False


def test_ci_waiver_rejects_missing_mandatory_keys(tmp_path):
    """Deep structural validation: missing mandatory keys in local substitute evidence fails closed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # Missing execution_timestamp
    ev = make_valid_local_substitute_evidence(sha, include_timestamp=False)
    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev,
    )
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_TIMESTAMP_MISSING" in b for b in res["blockers"])

    # Missing required suite
    ev2 = make_valid_local_substitute_evidence(sha)
    del ev2["suites"][REQUIRED_SUBSTITUTE_SUITES[0]]
    res2 = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev2,
    )
    assert res2["local_substitute_checks_passed"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_SUITE_MISSING" in b for b in res2["blockers"])


def test_ci_waiver_rejects_missing_or_corrupt_each_sha_field_independently(tmp_path):
    """Provenance hardening: every required SHA field in local evidence fails closed when missing or malformed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    required_sha_fields = [
        "runtime_candidate_sha",
        "candidate_sha",
        "tested_runtime_sha",
        "tested_sha",
        "tested_source_sha",
        "verification_harness_sha",
    ]

    for field in required_sha_fields:
        # Case A: Field is deleted (missing)
        ev_missing = make_valid_local_substitute_evidence(sha)
        del ev_missing[field]
        res_missing = evaluate_overall_release_acceptance(
            infra_readiness_passed=True,
            infra_readiness_verdict="VERIFIED_READY",
            capability_matrix_passed=True,
            required_18_verdict="18_CAPABILITIES_VERIFIED",
            e2e_json_path=e2e_path,
            candidate_release_sha=sha,
            existing_blockers=[],
            ci_check_runs=ci_runs,
            ci_waiver_authorized=True,
            ci_waiver_scope="STAGING_ONLY",
            ci_waiver_target_env="staging",
            local_substitute_checks_passed=True,
            local_substitute_evidence=ev_missing,
        )
        assert res_missing["local_substitute_checks_passed"] is False
        assert any("BLOCKED_CI_WAIVER_SHA_INVALID" in b and field in b for b in res_missing["blockers"])

        # Case B: Field is corrupt (not 40-char hex)
        ev_corrupt = make_valid_local_substitute_evidence(sha)
        ev_corrupt[field] = "bad_sha_123"
        res_corrupt = evaluate_overall_release_acceptance(
            infra_readiness_passed=True,
            infra_readiness_verdict="VERIFIED_READY",
            capability_matrix_passed=True,
            required_18_verdict="18_CAPABILITIES_VERIFIED",
            e2e_json_path=e2e_path,
            candidate_release_sha=sha,
            existing_blockers=[],
            ci_check_runs=ci_runs,
            ci_waiver_authorized=True,
            ci_waiver_scope="STAGING_ONLY",
            ci_waiver_target_env="staging",
            local_substitute_checks_passed=True,
            local_substitute_evidence=ev_corrupt,
        )
        assert res_corrupt["local_substitute_checks_passed"] is False
        assert any("BLOCKED_CI_WAIVER_SHA_INVALID" in b and field in b for b in res_corrupt["blockers"])


def test_ci_waiver_rejects_inconsistent_runtime_shas(tmp_path):
    """Provenance hardening: inconsistent runtime candidate SHA fields fail closed."""
    sha = "a" * 40
    mismatch_sha = "b" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    runtime_fields = ["candidate_sha", "tested_runtime_sha", "tested_sha"]
    for rf in runtime_fields:
        ev = make_valid_local_substitute_evidence(sha)
        ev[rf] = mismatch_sha
        res = evaluate_overall_release_acceptance(
            infra_readiness_passed=True,
            infra_readiness_verdict="VERIFIED_READY",
            capability_matrix_passed=True,
            required_18_verdict="18_CAPABILITIES_VERIFIED",
            e2e_json_path=e2e_path,
            candidate_release_sha=sha,
            existing_blockers=[],
            ci_check_runs=ci_runs,
            ci_waiver_authorized=True,
            ci_waiver_scope="STAGING_ONLY",
            ci_waiver_target_env="staging",
            local_substitute_checks_passed=True,
            local_substitute_evidence=ev,
        )
        assert res["local_substitute_checks_passed"] is False
        assert any("BLOCKED_CI_WAIVER_RUNTIME_SHA_INCONSISTENT" in b for b in res["blockers"])


def test_ci_waiver_rejects_inconsistent_source_harness_shas(tmp_path):
    """Provenance hardening: tested_source_sha != verification_harness_sha fails closed."""
    sha = "a" * 40
    harness_sha = "b" * 40
    other_harness = "c" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    ev = make_valid_local_substitute_evidence(
        sha, runtime_sha=sha, harness_sha=harness_sha, tested_source_sha=other_harness
    )
    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev,
    )
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_HARNESS_SHA_INCONSISTENT" in b for b in res["blockers"])


def test_ci_waiver_rejects_candidate_sha_matching_harness_instead_of_runtime(tmp_path):
    """Provenance hardening: candidate_release_sha must match runtime candidate specifically, not harness/source."""
    runtime_sha = "1" * 40
    harness_sha = "2" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path,
        sha=runtime_sha,
        runtime_candidate_sha=runtime_sha,
        verification_harness_sha=harness_sha,
        direct_pass=True,
        worker_pass=True,
    )
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    ev = make_valid_local_substitute_evidence(
        sha=runtime_sha, runtime_sha=runtime_sha, harness_sha=harness_sha, tested_source_sha=harness_sha
    )

    # Calling with candidate_release_sha matching the harness instead of runtime
    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=harness_sha,  # <--- matches harness, NOT runtime!
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev,
    )
    assert res["local_substitute_checks_passed"] is False
    assert any("BLOCKED_CI_WAIVER_SHA_MISMATCH" in b for b in res["blockers"])


def test_ci_waiver_accepts_two_distinct_valid_identities(tmp_path):
    """Provenance: valid evidence with two distinct identities (runtime candidate != harness) passes waiver."""
    runtime_sha = "1" * 40
    harness_sha = "2" * 40
    e2e_path = make_valid_e2e_json(
        tmp_path,
        sha=runtime_sha,
        runtime_candidate_sha=runtime_sha,
        verification_harness_sha=harness_sha,
        direct_pass=True,
        worker_pass=True,
    )
    ci_runs = make_valid_ci_checks()
    for r in ci_runs:
        if r["name"] == "Unit Tests":
            r["conclusion"] = "failure"
            r["runner_id"] = 0
            r["steps"] = []

    ev = make_valid_local_substitute_evidence(
        sha=runtime_sha,
        runtime_sha=runtime_sha,
        harness_sha=harness_sha,
        tested_source_sha=harness_sha,
    )

    res = evaluate_overall_release_acceptance(
        infra_readiness_passed=True,
        infra_readiness_verdict="VERIFIED_READY",
        capability_matrix_passed=True,
        required_18_verdict="18_CAPABILITIES_VERIFIED",
        e2e_json_path=e2e_path,
        candidate_release_sha=runtime_sha,
        existing_blockers=[],
        ci_check_runs=ci_runs,
        ci_waiver_authorized=True,
        ci_waiver_scope="STAGING_ONLY",
        ci_waiver_target_env="staging",
        local_substitute_checks_passed=True,
        local_substitute_evidence=ev,
    )
    assert res["local_substitute_checks_passed"] is True
    assert res["ci_gate_status"] == "PASS_LOCAL_SUBSTITUTE_ONLY_PENDING_HOSTED_CI"
    assert res["staging_technical_acceptance"] == "PASS_LOCAL_SUBSTITUTE_CONFIRMED"
    assert res["release_gate_status"] == "BLOCKED_ON_HOSTED_CI_QUOTA"
    assert res["overall_release_gate_passed"] is False
    assert any("BLOCKED_ON_HOSTED_CI_QUOTA" in b for b in res["blockers"])



