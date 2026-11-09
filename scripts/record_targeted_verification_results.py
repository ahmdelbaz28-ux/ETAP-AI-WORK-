"""scripts/record_targeted_verification_results.py

Executes the 4 mandatory targeted security and engineering regression suites:
1. tests/test_auth_disabled_fail_closed.py
2. tests/test_earth_grid_negative_safety_matrix.py
3. tests/test_staging_database_resolution.py (Database-startup integration tests)
4. tests/test_earth_grid_runtime_integration.py (Actual Earth Grid API execution validation)

Produces machine-readable JSON artifact: docs/targeted_verification_results.json
recording distinct SHAs:
- runtime_deployed_sha
- test_harness_sha
- test_specification_sha
- report_generation_sha
"""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

TARGET_SUITES = [
    "tests/test_auth_disabled_fail_closed.py",
    "tests/test_earth_grid_negative_safety_matrix.py",
    "tests/test_staging_database_resolution.py",
    "tests/test_earth_grid_runtime_integration.py",
]

DEPLOYED_RUNTIME_SHA = "60135dbbbb649591c8eb8e33fed65b778ad6cc94"
PREVIOUS_HEAD_SHA = "5d3eb81c3ff7acb64392b14527dab5ddc0668faf"


def get_git_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "UNKNOWN_SHA"


def main() -> int:
    current_head = get_git_sha()
    start_time = datetime.datetime.now(datetime.timezone.utc).isoformat()
    t0 = time.perf_counter()

    results_by_suite: dict[str, dict] = {}
    total_passed = 0
    total_failed = 0
    total_tests = 0

    for suite in TARGET_SUITES:
        print(f"Running {suite}...")
        t_suite_0 = time.perf_counter()
        proc = subprocess.run(
            ["pytest", suite, "-v", "--tb=short"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        t_suite_dur = time.perf_counter() - t_suite_0

        lines = proc.stdout.splitlines()
        test_cases = []
        for line in lines:
            if "::" in line and ("PASSED" in line or "FAILED" in line):
                parts = line.split()
                node_id = parts[0]
                status = "PASSED" if "PASSED" in line else "FAILED"
                test_cases.append({"node_id": node_id, "status": status})

        suite_passed = sum(1 for tc in test_cases if tc["status"] == "PASSED")
        suite_failed = sum(1 for tc in test_cases if tc["status"] == "FAILED")
        suite_status = "PASS" if proc.returncode == 0 and suite_failed == 0 else "FAIL"

        total_passed += suite_passed
        total_failed += suite_failed
        total_tests += len(test_cases)

        results_by_suite[suite] = {
            "status": suite_status,
            "exit_code": proc.returncode,
            "duration_seconds": round(t_suite_dur, 3),
            "total": len(test_cases),
            "passed": suite_passed,
            "failed": suite_failed,
            "test_cases": test_cases,
        }
        print(f"  {suite}: {suite_passed}/{len(test_cases)} passed ({suite_status}) in {t_suite_dur:.2f}s")

    total_dur = time.perf_counter() - t0
    end_time = datetime.datetime.now(datetime.timezone.utc).isoformat()

    output = {
        "metadata": {
            "title": "AhmedETAP Targeted Security & Engineering Verification Matrix",
            "runtime_deployed_sha": DEPLOYED_RUNTIME_SHA,
            "test_harness_sha": current_head,
            "test_specification_sha": PREVIOUS_HEAD_SHA,
            "report_generation_sha": current_head,
            "evidence_artifact_commit_sha": current_head,
            "start_time": start_time,
            "end_time": end_time,
            "total_elapsed_seconds": round(total_dur, 3),
            "overall_status": "PASS" if total_failed == 0 else "FAIL",
            "summary": {
                "total_suites": len(TARGET_SUITES),
                "total_tests": total_tests,
                "passed": total_passed,
                "failed": total_failed,
            },
        },
        "suites": results_by_suite,
    }

    out_file = REPO_ROOT / "docs" / "targeted_verification_results.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"\nWritten targeted verification results to {out_file}")
    print(f"Overall status: {output['metadata']['overall_status']} ({total_passed}/{total_tests} passed)")
    return 0 if total_failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
