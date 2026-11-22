"""Unit tests for engineering capabilities matrix acceptance gate logic."""

import pytest

from scripts.test_all_engineering_capabilities import (
    CANONICAL_POLICY_GATED_5_KEYS,
    CANONICAL_PROD_13_KEYS,
    CANONICAL_REQUIRED_18_KEYS,
    compute_cloud_coverage_summary,
)


def test_canonical_capability_key_counts():
    assert len(CANONICAL_PROD_13_KEYS) == 13
    assert len(CANONICAL_POLICY_GATED_5_KEYS) == 5
    assert len(CANONICAL_REQUIRED_18_KEYS) == 18
    assert set(CANONICAL_REQUIRED_18_KEYS) == set(
        CANONICAL_PROD_13_KEYS + CANONICAL_POLICY_GATED_5_KEYS
    )


def test_canonical_13_prod_keys_exact_set():
    expected = {
        "load_flow",
        "short_circuit",
        "arc_flash",
        "protection_coordination",
        "harmonic_analysis",
        "optimal_power_flow",
        "motor_starting",
        "transient_stability",
        "cable_sizing",
        "earth_grid",
        "renewable_integration",
        "battery_storage",
        "etap_expert",
    }
    assert set(CANONICAL_PROD_13_KEYS) == expected


def test_canonical_5_gated_keys_exact_set():
    expected = {
        "scada",
        "digital_twin",
        "etap_gui",
        "generative_design",
        "ahmed_etap_orchestration",
    }
    assert set(CANONICAL_POLICY_GATED_5_KEYS) == expected


def test_acceptance_outcome_evaluation_all_pass():
    results_by_id = {}
    for cid in CANONICAL_PROD_13_KEYS:
        results_by_id[cid] = {
            "local_status": "PASS",
            "direct_cloud_status": "PASS",
            "direct_http_status": 200,
            "worker_status": "PASS",
            "worker_http_status": 200,
        }
    for cid in CANONICAL_POLICY_GATED_5_KEYS:
        results_by_id[cid] = {
            "local_status": "EXPECTED_POLICY_BLOCK",
            "direct_cloud_status": "EXPECTED_POLICY_BLOCK",
            "direct_http_status": 403,
            "worker_status": "EXPECTED_POLICY_BLOCK",
            "worker_http_status": 403,
        }

    prod_13_passed = sum(
        1 for k in CANONICAL_PROD_13_KEYS
        if results_by_id.get(k, {}).get("local_status") == "PASS"
        and results_by_id.get(k, {}).get("direct_cloud_status") == "PASS"
        and results_by_id.get(k, {}).get("direct_http_status") == 200
        and results_by_id.get(k, {}).get("worker_status") == "PASS"
        and results_by_id.get(k, {}).get("worker_http_status") == 200
    )
    gated_5_passed = sum(
        1 for k in CANONICAL_POLICY_GATED_5_KEYS
        if results_by_id.get(k, {}).get("local_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("direct_cloud_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("direct_http_status") == 403
        and results_by_id.get(k, {}).get("worker_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("worker_http_status") == 403
    )

    assert prod_13_passed == 13
    assert gated_5_passed == 5
    assert (prod_13_passed + gated_5_passed) == 18


def test_acceptance_outcome_evaluation_fails_on_deviation():
    results_by_id = {}
    for cid in CANONICAL_PROD_13_KEYS:
        results_by_id[cid] = {
            "local_status": "PASS",
            "direct_cloud_status": "PASS",
            "direct_http_status": 200,
            "worker_status": "PASS",
            "worker_http_status": 200,
        }
    for cid in CANONICAL_POLICY_GATED_5_KEYS:
        results_by_id[cid] = {
            "local_status": "EXPECTED_POLICY_BLOCK",
            "direct_cloud_status": "EXPECTED_POLICY_BLOCK",
            "direct_http_status": 403,
            "worker_status": "EXPECTED_POLICY_BLOCK",
            "worker_http_status": 403,
        }

    # Simulate one production failure (e.g. worker proxy returns 500 on load_flow)
    results_by_id["load_flow"]["worker_http_status"] = 500
    results_by_id["load_flow"]["worker_status"] = "FAIL"

    prod_13_passed = sum(
        1 for k in CANONICAL_PROD_13_KEYS
        if results_by_id.get(k, {}).get("local_status") == "PASS"
        and results_by_id.get(k, {}).get("direct_cloud_status") == "PASS"
        and results_by_id.get(k, {}).get("direct_http_status") == 200
        and results_by_id.get(k, {}).get("worker_status") == "PASS"
        and results_by_id.get(k, {}).get("worker_http_status") == 200
    )
    assert prod_13_passed == 12  # Fails 13/13 requirement


def test_policy_gate_fails_if_status_not_403():
    results_by_id = {}
    for cid in CANONICAL_POLICY_GATED_5_KEYS:
        results_by_id[cid] = {
            "local_status": "EXPECTED_POLICY_BLOCK",
            "direct_cloud_status": "EXPECTED_POLICY_BLOCK",
            "direct_http_status": 403,
            "worker_status": "EXPECTED_POLICY_BLOCK",
            "worker_http_status": 200,  # Leaked or unauthenticated 200 is a policy violation!
        }

    gated_5_passed = sum(
        1 for k in CANONICAL_POLICY_GATED_5_KEYS
        if results_by_id.get(k, {}).get("local_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("direct_cloud_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("direct_http_status") == 403
        and results_by_id.get(k, {}).get("worker_status") == "EXPECTED_POLICY_BLOCK"
        and results_by_id.get(k, {}).get("worker_http_status") == 403
    )
    assert gated_5_passed == 0  # Gated checks strictly require 403 on cloud ingress


def test_matrix_summary_counts_are_exhaustive():
    """Verify that Outcome 3 capability summary is exhaustive and dynamic (Rule R-21 / FIX-E)."""
    import json
    from pathlib import Path

    # 1. Synthetic test rows including a novel/unknown category
    synthetic_rows = [
        {"capability_id": "c1", "direct_cloud_status": "PASS", "worker_status": "PASS"},
        {"capability_id": "c2", "direct_cloud_status": "EXPECTED_POLICY_BLOCK", "worker_status": "EXPECTED_POLICY_BLOCK"},
        {"capability_id": "c3", "direct_cloud_status": "NOT_EXPOSED_ON_THIS_ENDPOINT", "worker_status": "NOT_EXPOSED_ON_THIS_ENDPOINT"},
        {"capability_id": "c4", "direct_cloud_status": "BLOCKED_CONFIGURATION", "worker_status": "BLOCKED_CONFIGURATION"},
        {"capability_id": "c5", "direct_cloud_status": "SOME_FUTURE_STATUS", "worker_status": "SOME_FUTURE_STATUS"},
    ]

    summary = compute_cloud_coverage_summary(synthetic_rows, expected_total=len(synthetic_rows))
    counts = summary["cloud_status_counts"]

    # 2. Assert sum(counts) == len(rows) and all categories appear in verdict
    assert sum(counts.values()) == len(synthetic_rows)
    assert counts["SOME_FUTURE_STATUS"] == 1
    assert "1 SOME_FUTURE_STATUS" in summary["verdict"]
    assert "1 PASS" in summary["verdict"]
    assert "1 EXPECTED_POLICY_BLOCK" in summary["verdict"]
    assert "1 NOT_EXPOSED_ON_THIS_ENDPOINT" in summary["verdict"]
    assert "1 BLOCKED_CONFIGURATION" in summary["verdict"]

    # Named fields match category map
    assert summary["cloud_pass_count"] == counts.get("PASS", 0)
    assert summary["cloud_expected_policy_block_count"] == counts.get("EXPECTED_POLICY_BLOCK", 0)
    assert summary["cloud_not_exposed_count"] == counts.get("NOT_EXPOSED_ON_THIS_ENDPOINT", 0)
    assert summary["cloud_blocked_configuration_count"] == counts.get("BLOCKED_CONFIGURATION", 0)

    # 3. Assert on committed matrix JSON artifact if present
    repo_root = Path(__file__).resolve().parent.parent
    matrix_path = repo_root / "docs" / "engineering_capabilities_matrix.json"
    if matrix_path.exists():
        mat_data = json.loads(matrix_path.read_text(encoding="utf-8"))
        o3 = mat_data.get("acceptance_outcomes", {}).get("outcome_3_full_28_cloud_coverage", {})
        if "cloud_status_counts" in o3:
            arch_counts = o3["cloud_status_counts"]
            total_caps = o3.get("total_capabilities", len(mat_data.get("capabilities", [])))
            assert sum(arch_counts.values()) == total_caps == len(mat_data.get("capabilities", []))
            for cat, cnt in arch_counts.items():
                if cnt > 0:
                    assert cat in o3["verdict"]

