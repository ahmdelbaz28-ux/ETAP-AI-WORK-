"""scripts/record_targeted_verification_results.py

Executes the 4 mandatory targeted security and engineering regression suites:
1. tests/test_auth_disabled_fail_closed.py
2. tests/test_earth_grid_negative_safety_matrix.py
3. tests/test_staging_database_resolution.py (Database-startup integration tests)
4. tests/test_earth_grid_runtime_integration.py (Actual Earth Grid API execution validation)

Produces machine-readable JSON artifact: docs/targeted_verification_results.json
and JUnit XML artifact: docs/targeted_verification_results.xml
recording distinct SHAs:
- runtime_deployed_sha
- source_commit_sha
- test_harness_sha
- test_specification_sha
- report_generation_sha
- evidence_artifact_commit_sha (null inside artifact; identified after commit)
"""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

TARGET_SUITES = [
    "tests/test_auth_disabled_fail_closed.py",
    "tests/test_earth_grid_negative_safety_matrix.py",
    "tests/test_staging_database_resolution.py",
    "tests/test_earth_grid_runtime_integration.py",
]

DEPLOYED_RUNTIME_SHA = "0532a83d5d63df99a96f9f8019ff10e6ba03eac9"
TEST_SPECIFICATION_FILE = "ui/tests/customer-journey.spec.ts"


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


def get_file_commit_sha(filepath: str) -> str:
    try:
        res = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--", filepath],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        sha = res.stdout.strip()
        return sha if sha else get_git_sha()
    except Exception:
        return get_git_sha()


def check_clean_worktree() -> tuple[bool, str]:
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        dirty_lines = [
            line for line in res.stdout.splitlines()
            if not line.endswith("targeted_verification_results.json")
            and not line.endswith("targeted_verification_results.xml")
        ]
        return len(dirty_lines) == 0, "\n".join(dirty_lines)
    except Exception as e:
        return False, str(e)


def main() -> int:
    is_clean, dirty_output = check_clean_worktree()
    if not is_clean and "--allow-dirty" not in sys.argv:
        print("ERROR: Working tree contains uncommitted changes. Aborting evidence generation.")
        print("Uncommitted changes:")
        print(dirty_output)
        print("\nPlease commit all source and test changes before running evidence generation.")
        return 1

    deployed_runtime_sha = DEPLOYED_RUNTIME_SHA
    for idx, arg in enumerate(sys.argv):
        if arg == "--runtime-sha" and idx + 1 < len(sys.argv):
            deployed_runtime_sha = sys.argv[idx + 1]
        elif arg.startswith("--runtime-sha="):
            deployed_runtime_sha = arg.split("=", 1)[1]

    source_head = get_git_sha()
    test_harness_sha = get_file_commit_sha("scripts/record_targeted_verification_results.py")
    test_spec_sha = get_file_commit_sha(TEST_SPECIFICATION_FILE)
    report_gen_sha = source_head

    start_time = datetime.datetime.now(datetime.timezone.utc).isoformat()
    t0 = time.perf_counter()

    import shutil

    xml_out_file = REPO_ROOT / "docs" / "targeted_verification_results.xml"
    pytest_bin = shutil.which("pytest") or "pytest"
    # Run pytest across the target suites with consolidated junit-xml output
    cmd = [
        pytest_bin,
        *TARGET_SUITES,
        "-v",
        "--tb=short",
        f"--junitxml={xml_out_file}",
    ]
    print(f"Executing targeted suites command: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, shell=sys.platform == "win32")

    total_dur = time.perf_counter() - t0
    end_time = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # Parse JUnit XML for individual test cases, execution times, skipped/error counts, exit codes
    results_by_suite: dict[str, dict] = {suite: {
        "status": "PASS",
        "exit_code": 0,
        "duration_seconds": 0.0,
        "total": 0,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "test_cases": [],
    } for suite in TARGET_SUITES}

    total_passed = 0
    total_failed = 0
    total_errors = 0
    total_skipped = 0
    total_tests = 0

    if xml_out_file.exists():
        tree = ET.parse(xml_out_file)
        root = tree.getroot()

        # Iterate over test cases
        for tc in root.iter("testcase"):
            classname = tc.get("classname", "")
            name = tc.get("name", "")
            tc_time = float(tc.get("time", "0.0"))

            # Determine suite file
            matching_suite = None
            for suite in TARGET_SUITES:
                suite_stem = Path(suite).stem
                if suite_stem in classname:
                    matching_suite = suite
                    break

            if not matching_suite:
                matching_suite = TARGET_SUITES[0]

            tc_status = "PASSED"
            if tc.find("failure") is not None:
                tc_status = "FAILED"
            elif tc.find("error") is not None:
                tc_status = "ERROR"
            elif tc.find("skipped") is not None:
                tc_status = "SKIPPED"

            tc_rec = {
                "node_id": f"{classname}::{name}",
                "name": name,
                "duration_seconds": tc_time,
                "status": tc_status,
            }

            s_data = results_by_suite[matching_suite]
            s_data["test_cases"].append(tc_rec)
            s_data["duration_seconds"] = round(s_data["duration_seconds"] + tc_time, 3)
            s_data["total"] += 1

            if tc_status == "PASSED":
                s_data["passed"] += 1
                total_passed += 1
            elif tc_status == "FAILED":
                s_data["failed"] += 1
                total_failed += 1
            elif tc_status == "ERROR":
                s_data["errors"] += 1
                total_errors += 1
            elif tc_status == "SKIPPED":
                s_data["skipped"] += 1
                total_skipped += 1
            total_tests += 1

    # Update suite-level verdicts and exit codes
    overall_exit_code = proc.returncode
    for suite, s_data in results_by_suite.items():
        if s_data["failed"] > 0 or s_data["errors"] > 0:
            s_data["status"] = "FAIL"
            s_data["exit_code"] = 1
        else:
            s_data["status"] = "PASS"
            s_data["exit_code"] = 0

    overall_passed = (total_failed == 0 and total_errors == 0 and overall_exit_code == 0)

    output = {
        "metadata": {
            "title": "AhmedETAP Targeted Security & Engineering Verification Matrix",
            "runtime_deployed_sha": deployed_runtime_sha,
            "source_commit_sha": source_head,
            "test_harness_sha": test_harness_sha,
            "test_specification_sha": test_spec_sha,
            "report_generation_sha": report_gen_sha,
            "evidence_artifact_commit_sha": None,  # Kept null inside artifact; identified after commit
            "start_time": start_time,
            "end_time": end_time,
            "total_elapsed_seconds": round(total_dur, 3),
            "exit_code": overall_exit_code,
            "overall_status": "PASS" if overall_passed else "FAIL",
            "summary": {
                "total_suites": len(TARGET_SUITES),
                "total_tests": total_tests,
                "passed": total_passed,
                "failed": total_failed,
                "errors": total_errors,
                "skipped": total_skipped,
            },
        },
        "suites": results_by_suite,
    }

    out_file = REPO_ROOT / "docs" / "targeted_verification_results.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"\nWritten targeted verification results to {out_file}")
    print(f"Written JUnit XML results to {xml_out_file}")
    print(f"Overall status: {output['metadata']['overall_status']} ({total_passed}/{total_tests} passed)")
    return 0 if overall_passed else 1


if __name__ == "__main__":
    sys.exit(main())
