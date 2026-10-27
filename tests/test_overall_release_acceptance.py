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
):
    e2e_json = tmp_path / "staging_e2e_results.json"
    meta = {
        "candidate_release_sha": sha,
        "runtime_candidate_sha": runtime_candidate_sha or sha,
        "tested_runtime_sha": runtime_candidate_sha or sha,
        "tested_source_sha": sha,
        "verification_harness_sha": verification_harness_sha or sha,
        "require_login": True,
        "overall_status": "PASS" if (direct_pass and worker_pass) else "BLOCKED",
        "overall_e2e_gate_passed": direct_pass and worker_pass,
    }
    if include_timestamp:
        meta["execution_timestamp"] = "2026-10-27T08:00:00+00:00"

    d_chunks = (3 if direct_pass else 0) if direct_chunks is None else direct_chunks
    w_chunks = (3 if worker_pass else 0) if worker_chunks is None else worker_chunks
    d_dur = (0.15 if direct_pass else 0.0) if direct_duration is None else direct_duration
    w_dur = (0.15 if worker_pass else 0.0) if worker_duration is None else worker_duration
    d_timings = ([0.0, 0.08, 0.15] if direct_pass else []) if direct_timings is None else direct_timings
    w_timings = ([0.0, 0.08, 0.15] if worker_pass else []) if worker_timings is None else worker_timings

    e2e_data = {
        "e2e_acceptance_metadata": meta,
        "endpoints": {
            "direct_origin": {
                "target": "https://bazahmedux-ahmedetap.hf.space",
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
    assert res["ci_gate_waived"] is False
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

    local_evidence = {
        "tested_source_sha": sha,
        "all_substitute_checks_passed": True,
        "total_passed": 109,
        "total_failed": 0,
    }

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

    assert res["overall_release_gate_passed"] is True
    assert res["overall_release_verdict"] == "STAGING CLOUD ACCEPTANCE — OWNER-AUTHORIZED CI WAIVER"
    assert res["ci_gate_waived"] is True
    assert res["ci_checks_gate_passed"] is True
    assert res["ci_checks_verdict"] == "OWNER_AUTHORIZED_STAGING_CI_WAIVER"
    assert res["ci_gate_waiver_scope"] == "STAGING_ONLY"
    assert res["github_ci_checks_passed"] is False  # Never faked as true!
    assert res["github_actions_status"] == "BLOCKED_HOSTED_RUNNER_QUOTA_OWNER_CONFIRMED"
    assert len(res["blockers"]) == 0


def test_ci_waiver_rejected_when_local_tests_fail(tmp_path):
    """Rule 3a: Waiver is rejected if local substitute checks failed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()
    ci_runs[0]["conclusion"] = "failure"
    ci_runs[0]["runner_id"] = 0
    ci_runs[0]["steps"] = []

    local_evidence = {
        "tested_source_sha": sha,
        "all_substitute_checks_passed": False,
        "total_passed": 108,
        "total_failed": 1,
    }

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
    assert res["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_CHECKS_FAILED" in b for b in res["blockers"])


def test_ci_waiver_rejected_when_sha_mismatch(tmp_path):
    """Rule 3b: Waiver is rejected if local evidence references another SHA."""
    sha = "a" * 40
    other_sha = "c" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    local_evidence = {
        "tested_source_sha": other_sha,
        "all_substitute_checks_passed": True,
    }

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
    assert res["ci_gate_waived"] is False
    assert any("BLOCKED_CI_WAIVER_SHA_MISMATCH" in b for b in res["blockers"])


def test_ci_waiver_rejected_for_invalid_scope_or_production(tmp_path):
    """Rule 4: Missing waiver, invalid waiver scope, or production target cannot use exception."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    ci_runs = make_valid_ci_checks()

    local_evidence = {
        "tested_source_sha": sha,
        "all_substitute_checks_passed": True,
    }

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
    assert res_prod["ci_gate_waived"] is False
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
    assert res_scope["ci_gate_waived"] is False
    assert any("BLOCKED_CI_WAIVER_SCOPE_VIOLATION" in b for b in res_scope["blockers"])


def test_ci_waiver_cannot_override_blocked_sse(tmp_path):
    """Rule 5: The CI waiver cannot override a failed or blocked SSE gate."""
    sha = "a" * 40
    # Direct SSE is blocked
    e2e_path = make_valid_e2e_json(
        tmp_path, sha, direct_pass=False, worker_pass=True, direct_blocked=True
    )
    ci_runs = make_valid_ci_checks()

    local_evidence = {
        "tested_source_sha": sha,
        "all_substitute_checks_passed": True,
    }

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
    assert res["ci_gate_waived"] is True  # CI waiver applied, but SSE blocks release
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
    local_evidence = {
        "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
        "ci_waiver_scope": "STAGING_ONLY",
        "tested_source_sha": sha,
        "all_substitute_checks_passed": True,
    }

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
        assert res["ci_gate_waived"] is False
        assert any("BLOCKED_CI_WAIVER_SCOPE_VIOLATION" in b for b in res["blockers"])


def test_ci_waiver_rejected_when_github_actions_failed(tmp_path):
    """Executed CI failure protection: CI waiver rejected if GitHub Actions checks failed."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)
    # Check runs with genuine failure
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
    local_evidence = {
        "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
        "ci_waiver_scope": "STAGING_ONLY",
        "tested_source_sha": sha,
        "all_substitute_checks_passed": True,
    }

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
    assert res["ci_gate_waived"] is False
    assert any("BLOCKED_CI_WAIVER_EXECUTED_FAILURE" in b for b in res["blockers"])


def test_ci_waiver_rejects_invalid_waiver_type_or_scope_in_evidence(tmp_path):
    """Deep structural validation: evidence waiver type and scope."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # Invalid waiver type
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
        local_substitute_evidence={
            "ci_waiver_type": "ARBITRARY_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "tested_source_sha": sha,
        },
    )
    assert res_bad_type["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_INVALID_TYPE" in b for b in res_bad_type["blockers"])

    # Invalid scope in evidence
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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "ALL",
            "tested_source_sha": sha,
        },
    )
    assert res_bad_scope["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_INVALID_SCOPE" in b for b in res_bad_scope["blockers"])


def test_ci_waiver_rejects_invalid_timestamp_in_evidence(tmp_path):
    """Deep structural validation: evidence timestamp format."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "execution_timestamp": "not-a-valid-timestamp",
            "tested_source_sha": sha,
        },
    )
    assert res["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_TIMESTAMP_INVALID" in b for b in res["blockers"])


def test_ci_waiver_rejects_zero_or_failed_test_counts_in_evidence(tmp_path):
    """Deep structural validation: test counts in evidence."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # 0 tests reported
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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "tested_source_sha": sha,
            "total_tests": 0,
            "passed_tests": 0,
            "failed_tests": 0,
            "skipped_tests": 0,
            "exit_code": 0,
        },
    )
    assert res_zero["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_NO_TESTS" in b for b in res_zero["blockers"])

    # Failed test in evidence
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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "tested_source_sha": sha,
            "total_tests": 100,
            "passed_tests": 99,
            "failed_tests": 1,
            "skipped_tests": 0,
            "exit_code": 1,
        },
    )
    assert res_failed["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_COUNTS_INVALID" in b for b in res_failed["blockers"])


def test_ci_waiver_rejects_suite_failure_or_sum_mismatch(tmp_path):
    """Deep structural validation: suite status and counts sum match."""
    sha = "a" * 40
    e2e_path = make_valid_e2e_json(tmp_path, sha, direct_pass=True, worker_pass=True)

    # Suite failed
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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "tested_source_sha": sha,
            "total_tests": 20,
            "passed_tests": 20,
            "failed_tests": 0,
            "skipped_tests": 0,
            "exit_code": 0,
            "suites": {
                "test_suite_1.py": {"count": 10, "status": "PASS"},
                "test_suite_2.py": {"count": 10, "status": "FAIL"},
            },
        },
    )
    assert res_suite_fail["ci_gate_waived"] is False
    assert any("BLOCKED_LOCAL_SUBSTITUTE_SUITE_FAILED" in b for b in res_suite_fail["blockers"])

    # Suite counts sum mismatch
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
        local_substitute_evidence={
            "ci_waiver_type": "OWNER_AUTHORIZED_STAGING_CI_WAIVER",
            "ci_waiver_scope": "STAGING_ONLY",
            "tested_source_sha": sha,
            "total_tests": 30,
            "passed_tests": 30,
            "failed_tests": 0,
            "skipped_tests": 0,
            "exit_code": 0,
            "suites": {
                "test_suite_1.py": {"count": 10, "status": "PASS"},
                "test_suite_2.py": {"count": 10, "status": "PASS"},
            },
        },
    )
    assert res_sum_mismatch["ci_gate_waived"] is False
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

