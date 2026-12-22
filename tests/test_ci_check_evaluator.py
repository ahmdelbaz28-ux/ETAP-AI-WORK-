"""tests/test_ci_check_evaluator.py — Unit tests for deterministic CI check evaluation.

Verifies:
1. All required CI checks completed with success -> PASS.
2. Prior failed attempt followed by successful retry -> PASS (does not permanently block).
3. Missing required check -> FAIL CLOSED.
4. Pending/in-progress required check -> FAIL CLOSED.
5. Failed latest attempt -> FAIL CLOSED.
6. Current deployment workflow's own in-progress checks (guard, etc.) are excluded and do not self-block.
7. Runner-allocation failure (failure conclusion) -> FAIL CLOSED.
8. Empty check runs -> FAIL CLOSED.
"""

from __future__ import annotations

import pytest

from scripts.ci_check_evaluator import (
    DEFAULT_REQUIRED_CI_CHECKS,
    evaluate_ci_checks,
    get_latest_check_runs_by_name,
)


def _make_check(
    name: str,
    id: int,
    status: str = "completed",
    conclusion: str = "success",
    workflow_name: str = "CI",
    started_at: str = "2026-10-26T09:00:00Z",
    completed_at: str = "2026-10-26T09:05:00Z",
) -> dict:
    return {
        "id": id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "workflow_name": workflow_name,
        "started_at": started_at,
        "completed_at": completed_at,
        "html_url": f"https://github.com/org/repo/runs/{id}",
    }


def test_all_required_checks_success():
    """All required CI gates completed with success result in PASS."""
    check_runs = [
        _make_check(name, idx + 100, status="completed", conclusion="success")
        for idx, name in enumerate(DEFAULT_REQUIRED_CI_CHECKS)
    ]
    passed, details = evaluate_ci_checks(check_runs)
    assert passed is True
    assert len(details["successful_checks"]) == len(DEFAULT_REQUIRED_CI_CHECKS)
    assert len(details["errors"]) == 0


def test_retry_after_failure_does_not_block():
    """An older failed attempt followed by a successful retry should PASS."""
    check_runs = [
        _make_check("Unit Tests", 101, status="completed", conclusion="failure", completed_at="2026-10-26T09:01:00Z"),
        _make_check("Unit Tests", 102, status="completed", conclusion="success", completed_at="2026-10-26T09:05:00Z"),
    ]
    # For a subset check
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Unit Tests"])
    assert passed is True
    assert "Unit Tests" in details["successful_checks"]
    assert details["latest_checks"]["Unit Tests"]["id"] == 102
    assert details["latest_checks"]["Unit Tests"]["conclusion"] == "success"


def test_missing_required_check_fails_closed():
    """Missing required check must fail closed."""
    check_runs = [
        _make_check("Lint", 100, status="completed", conclusion="success"),
        _make_check("Type Check", 101, status="completed", conclusion="success"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Lint", "Type Check", "Unit Tests"])
    assert passed is False
    assert "Unit Tests" in details["missing_checks"]
    assert any("MISSING" in e for e in details["errors"])


def test_pending_required_check_fails_closed():
    """In-progress or queued required check must fail closed."""
    check_runs = [
        _make_check("Lint", 100, status="completed", conclusion="success"),
        _make_check("Integration Tests", 101, status="in_progress", conclusion=None),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Lint", "Integration Tests"])
    assert passed is False
    assert any("Integration Tests" in p for p in details["pending_checks"])
    assert any("INCOMPLETE" in e for e in details["errors"])


def test_failing_latest_check_fails_closed():
    """Failing latest required check must fail closed."""
    check_runs = [
        _make_check("Lint", 100, status="completed", conclusion="success"),
        _make_check("Security Audit", 101, status="completed", conclusion="failure"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Lint", "Security Audit"])
    assert passed is False
    assert any("Security Audit" in f for f in details["failed_checks"])
    assert any("FAILED" in e for e in details["errors"])


def test_cd_workflow_guard_job_excluded():
    """The current CD Staging workflow's own in-progress checks must not self-block deployment."""
    check_runs = [
        # Required CI gate
        _make_check("CI Success", 200, status="completed", conclusion="success", workflow_name="CI"),
        # CD staging workflow's own in-progress guard job
        _make_check("guard", 201, status="in_progress", conclusion=None, workflow_name="CD — Deploy Staging (Isolated)"),
        _make_check("validate-staging-environment", 202, status="queued", conclusion=None, workflow_name="CD — Deploy Staging (Isolated)"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["CI Success"], exclude_cd_jobs=True)
    assert passed is True
    assert "guard" not in details["pending_checks"]
    assert "validate-staging-environment" not in details["pending_checks"]


def test_runner_allocation_failure_fails_closed():
    """A check that failed due to runner allocation failure has conclusion='failure' and fails closed."""
    check_runs = [
        _make_check("Lint", 300, status="completed", conclusion="failure", workflow_name="CI"),
    ]
    check_runs[0]["runner_id"] = 0
    check_runs[0]["steps"] = []
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Lint"])
    assert passed is False
    assert any("Lint" in f for f in details["failed_checks"])
    assert any("runner allocation failure" in e for e in details["errors"])


def test_skipped_required_check_fails_closed():
    """Skipped mandatory check must fail closed."""
    check_runs = [
        _make_check("Unit Tests", 400, status="completed", conclusion="skipped", workflow_name="CI"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Unit Tests"])
    assert passed is False
    assert any("Unit Tests" in f for f in details["failed_checks"])
    assert any("conclusion is 'skipped'" in e for e in details["errors"])


def test_neutral_required_check_fails_closed():
    """Neutral mandatory check must fail closed."""
    check_runs = [
        _make_check("Security Audit", 401, status="completed", conclusion="neutral", workflow_name="CI"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Security Audit"])
    assert passed is False
    assert any("Security Audit" in f for f in details["failed_checks"])
    assert any("conclusion is 'neutral'" in e for e in details["errors"])


def test_cancelled_or_timed_out_check_fails_closed():
    """Cancelled or timed-out checks must fail closed."""
    check_runs = [
        _make_check("Build", 402, status="completed", conclusion="cancelled", workflow_name="CI"),
        _make_check("Build UI", 403, status="completed", conclusion="timed_out", workflow_name="CI"),
    ]
    passed, details = evaluate_ci_checks(check_runs, required_checks=["Build", "Build UI"])
    assert passed is False
    assert any("Build" in f for f in details["failed_checks"])
    assert any("Build UI" in f for f in details["failed_checks"])


def test_empty_check_runs_fails_closed():
    """Empty check runs list fails closed."""
    passed, details = evaluate_ci_checks([], required_checks=["Lint"])
    assert passed is False
    assert any("zero registered CI check runs" in e for e in details["errors"])


def test_no_abolished_ci_waiver_token_in_active_docs():
    """FIX-A(c) Recurrence prevention gate:
    Ensure literal 'OWNER_AUTHORIZED_STAGING_CI_WAIVER' never appears in any active documentation
    under docs/, except in historical audit closure reports (docs/release/audit_closure_rev*.md).
    """
    from pathlib import Path
    repo_root = Path(__file__).resolve().parent.parent
    docs_dir = repo_root / "docs"
    assert docs_dir.is_dir(), "docs directory missing"

    abolished_token = "OWNER_AUTHORIZED_STAGING_CI_WAIVER"
    violations = []
    for p in docs_dir.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(repo_root).as_posix()
        # Allow historical audit closure reports
        if rel.startswith("docs/release/audit_closure_rev") and rel.endswith(".md"):
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="ignore")
            if abolished_token in content:
                violations.append(rel)
        except Exception:
            pass

    assert not violations, (
        f"Abolished token '{abolished_token}' found in active docs: {violations}. "
        f"Clean up legacy documentation residues or tombstone superseded files."
    )


def test_closure_report_sha_references_resolve():
    """FIX-I/1: Verify that all commit SHA references in docs/release/audit_closure_rev*.md
    resolve in the active git database (Rule G1 / Defect D-1 remediation).
    """
    import sys
    from pathlib import Path
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    from scripts.run_local_substitute_checks import verify_closure_report_sha_references

    # Must pass cleanly on current repository
    verify_closure_report_sha_references(repo_root)


def test_closure_report_sha_references_negative():
    """FIX-I/1: Negative test verifying that an unresolved hex token in an audit closure report
    raises RuntimeError (Rule G1 / Defect D-1 remediation).
    """
    import sys
    from pathlib import Path
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    from scripts.run_local_substitute_checks import verify_closure_report_sha_references

    docs_rel = repo_root / "docs" / "release"
    fake_report = docs_rel / "audit_closure_rev99_negative_test.md"
    try:
        fake_report.write_text(
            "# REV99 Report\nCandidate commit: `deadbeefcafebabe00112233445566778899aabb`\n",
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError) as exc_info:
            verify_closure_report_sha_references(repo_root)
        assert "Closure report SHA reference resolution failed" in str(exc_info.value)
        assert "deadbeefcafebabe00112233445566778899aabb" in str(exc_info.value)
    finally:
        if fake_report.exists():
            fake_report.unlink()


def test_capture_g1_outputs_tool():
    """FIX-I/2: Verify that scripts/capture_g1_outputs.py properly sanitizes secrets
    and verifies matrix exhaustiveness (Rule R-25).
    """
    import sys
    from pathlib import Path
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    from scripts.capture_g1_outputs import check_matrix_exhaustiveness, sanitize_text

    # 1. Sanitization tests
    raw_gh = "GitHub PAT: github_pat_DUMMYTOKENFORSANITIZATIONTEST0000000000000000000000000000000000000000000000000DUMY"
    sanitized_gh = sanitize_text(raw_gh)
    assert "github_pat_DUMM...DUMY" in sanitized_gh
    assert "DUMMYTOKENFORSANITIZATIONTEST" not in sanitized_gh

    # SECURITY: build the dummy HF token via concatenation so the literal in
    # this source file never matches a full secret pattern — a single string
    # literal here kept GitHub secret-scanning alert #2 permanently open even
    # though the value is a non-functional sanitization fixture.
    dummy_hf_token = "hf_" + "DUMMYTOKENFORSANITIZATIONTEST" + "12345"
    raw_hf = f"token: {dummy_hf_token}"
    sanitized_hf = sanitize_text(raw_hf)
    assert "hf_DUMM...12345" in sanitized_hf
    assert "FORSANITIZATION" not in sanitized_hf

    raw_bearer = "Authorization: Bearer secret_bearer_token_string_12345"
    sanitized_bearer = sanitize_text(raw_bearer)
    assert "[REDACTED_TOKEN]" in sanitized_bearer

    # 2. Matrix exhaustiveness check
    matrix_res = check_matrix_exhaustiveness()
    assert matrix_res.get("is_exhaustive") is True
    assert matrix_res.get("rows_count") == 28
    assert matrix_res.get("sum_counts") == 28


