"""scripts/ci_check_evaluator.py — Deterministic CI Check Selection & Evaluation.

Implements a deterministic check-selection strategy for CI prerequisites:
1. Evaluates an explicit list of required CI checks.
2. Selects the LATEST attempt per check name (older failures do not block newer successful retries).
3. Excludes the current CD / Staging deployment workflow's own in-progress or completed checks.
4. Fails closed if any required check is missing, pending/in-progress, or has a failing conclusion.
5. Never treats runner-allocation failures as successful CI runs.
6. Fails closed if check-runs list is empty or API fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

# Canonical 9 quality gates plus summary check defined in .github/workflows/ci.yml
DEFAULT_REQUIRED_CI_CHECKS: List[str] = [
    "Lint",
    "Type Check",
    "Unit Tests",
    "Build",
    "Build UI",
    "Integration Tests",
    "SCADA & Scenario Tests",
    "Security Audit",
    "Bundle Size",
    "CI Success",
]

# CD Staging workflow jobs that MUST NOT be counted as CI prerequisites
CD_STAGING_JOB_NAMES: Set[str] = {
    "guard",
    "validate-staging-environment",
    "build-and-push-staging-space",
    "deploy-staging-vercel",
    "verify-staging-endpoints",
    "verify-staging-sse",
    "post-deploy-acceptance-matrix",
    "rollback",
    "deploy-staging-backend",
    "smoke-and-health-staging",
    "deploy-vercel-staging",
    "verify-staging-backend",
    "build-ui",  # When run inside CD workflow context
}

CD_WORKFLOW_NAMES: Set[str] = {
    "cd-staging",
    "cd — deploy staging (isolated)",
    "cd - deploy staging (isolated)",
    "deploy staging",
}


def is_cd_job(check_run: Dict[str, Any]) -> bool:
    """Determine if a check run belongs to the CD staging deployment workflow."""
    name = (check_run.get("name") or "").strip().lower()
    app_slug = ((check_run.get("app") or {}).get("slug") or "").lower()
    workflow_name = (check_run.get("workflow_name") or "").strip().lower()

    if workflow_name in CD_WORKFLOW_NAMES:
        return True

    if name in CD_STAGING_JOB_NAMES:
        # Check if it has a workflow_name or html_url pointing to cd-staging
        html_url = (check_run.get("html_url") or "").lower()
        if "cd-staging" in html_url or not workflow_name:
            return True

    return False


def get_latest_check_runs_by_name(
    check_runs: List[Dict[str, Any]],
    exclude_cd_jobs: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Group check runs by name and select the latest attempt for each check.

    Latest attempt is determined by:
    1. completed_at / started_at timestamp
    2. id (monotonic GitHub ID)
    """
    latest_by_name: Dict[str, Dict[str, Any]] = {}

    for cr in check_runs:
        if exclude_cd_jobs and is_cd_job(cr):
            continue

        name = (cr.get("name") or "").strip()
        if not name:
            continue

        if name not in latest_by_name:
            latest_by_name[name] = cr
            continue

        existing = latest_by_name[name]
        # Prefer higher ID (newer attempt)
        existing_id = int(existing.get("id") or 0)
        current_id = int(cr.get("id") or 0)

        # Also compare timestamps if available
        existing_time = existing.get("completed_at") or existing.get("started_at") or ""
        current_time = cr.get("completed_at") or cr.get("started_at") or ""

        if current_time and existing_time:
            if current_time > existing_time:
                latest_by_name[name] = cr
            elif current_time == existing_time and current_id > existing_id:
                latest_by_name[name] = cr
        elif current_id > existing_id:
            latest_by_name[name] = cr

    return latest_by_name


def evaluate_ci_checks(
    check_runs: List[Dict[str, Any]],
    required_checks: Optional[List[str]] = None,
    exclude_cd_jobs: bool = True,
) -> Tuple[bool, Dict[str, Any]]:
    """Evaluate check runs deterministically against required CI checks.

    Returns:
        (passed: bool, details: Dict[str, Any])

    Fails closed:
    - If check_runs is empty -> False
    - If any required check is missing -> False
    - If any required check is pending/in_progress -> False
    - If any required check has failing conclusion -> False
    - If runner allocation failed (conclusion='failure' with 0 steps/runner_id=0) -> False
    """
    if required_checks is None:
        required_checks = list(DEFAULT_REQUIRED_CI_CHECKS)

    details: Dict[str, Any] = {
        "passed": False,
        "total_checks_received": len(check_runs),
        "required_checks": required_checks,
        "latest_checks": {},
        "missing_checks": [],
        "pending_checks": [],
        "failed_checks": [],
        "successful_checks": [],
        "errors": [],
    }

    if not check_runs:
        details["errors"].append("Commit has zero registered CI check runs. Refusing to deploy unvalidated commit.")
        return False, details

    latest_by_name = get_latest_check_runs_by_name(check_runs, exclude_cd_jobs=exclude_cd_jobs)

    for req in required_checks:
        cr = latest_by_name.get(req)
        if cr is None:
            details["missing_checks"].append(req)
            details["errors"].append(f"Required check '{req}' is MISSING (never executed on this commit).")
            continue

        status = cr.get("status")
        conclusion = cr.get("conclusion")
        cr_id = cr.get("id")

        details["latest_checks"][req] = {
            "id": cr_id,
            "status": status,
            "conclusion": conclusion,
        }

        if status != "completed":
            details["pending_checks"].append(f"{req} (status={status})")
            details["errors"].append(f"Required check '{req}' is INCOMPLETE (status={status}).")
        elif conclusion == "success":
            runner_id = cr.get("runner_id")
            steps = cr.get("steps")
            if runner_id == 0 and steps is not None and len(steps) == 0:
                details["failed_checks"].append(f"{req} (runner_allocation_failure)")
                details["errors"].append(f"Required check '{req}' failed due to runner allocation failure (runner_id=0 / steps: []).")
            else:
                details["successful_checks"].append(req)
        elif conclusion in ("skipped", "neutral"):
            details["failed_checks"].append(f"{req} (conclusion={conclusion})")
            details["errors"].append(
                f"Required check '{req}' did not pass: conclusion is '{conclusion}'. "
                f"Mandatory CI checks must complete with 'success'."
            )
        else:
            runner_id = cr.get("runner_id")
            steps = cr.get("steps")
            is_runner_fail = (runner_id == 0 and (steps is None or len(steps) == 0))
            if is_runner_fail:
                details["failed_checks"].append(f"{req} (runner_allocation_failure)")
                details["errors"].append(f"Required check '{req}' failed due to runner allocation failure (runner_id=0 / steps: []).")
            else:
                details["failed_checks"].append(f"{req} (conclusion={conclusion})")
                details["errors"].append(f"Required check '{req}' FAILED (conclusion={conclusion}).")

    if details["missing_checks"] or details["pending_checks"] or details["failed_checks"]:
        details["passed"] = False
        return False, details

    details["passed"] = True
    return True, details


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate GitHub check runs against required CI gates")
    parser.add_argument("--json-file", help="Path to JSON file containing check-runs or array")
    parser.add_argument("--required-check", action="append", help="Explicit required check name (can repeat)")
    parser.add_argument("--summary-only", action="store_true", help="Only require 'CI Success' gate")
    args = parser.parse_args()

    raw_data: str = ""
    if args.json_file:
        with open(args.json_file, "r", encoding="utf-8") as f:
            raw_data = f.read()
    else:
        raw_data = sys.stdin.read()

    if not raw_data.strip():
        print("::error::No check-runs JSON provided.", file=sys.stderr)
        return 1

    check_runs: List[Dict[str, Any]] = []
    decoder = json.JSONDecoder()
    pos = 0
    raw_len = len(raw_data)
    while pos < raw_len:
        raw_slice = raw_data[pos:].lstrip()
        if not raw_slice:
            break
        try:
            obj, idx = decoder.raw_decode(raw_slice)
            pos += (raw_len - len(raw_slice)) + idx
            if isinstance(obj, dict) and "check_runs" in obj:
                check_runs.extend(obj["check_runs"])
            elif isinstance(obj, list):
                check_runs.extend(obj)
        except Exception as exc:
            print(f"::error::Failed to decode JSON from check-runs input at pos {pos}: {exc}", file=sys.stderr)
            return 1

    if args.summary_only:
        required = ["CI Success"]
    elif args.required_check:
        required = args.required_check
    else:
        required = DEFAULT_REQUIRED_CI_CHECKS

    passed, details = evaluate_ci_checks(check_runs, required_checks=required)

    if not passed:
        print(f"::error::CI check evaluation failed closed ({len(details['errors'])} errors):", file=sys.stderr)
        for err in details["errors"]:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"CI check runs verified: {len(details['successful_checks'])} required checks completed with zero failures.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
