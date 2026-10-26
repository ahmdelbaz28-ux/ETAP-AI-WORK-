# -*- coding: utf-8 -*-
"""Unit tests for engineering capabilities matrix acceptance gate logic."""

import pytest
from scripts.test_all_engineering_capabilities import (
    CANONICAL_PROD_13_KEYS,
    CANONICAL_POLICY_GATED_5_KEYS,
    CANONICAL_REQUIRED_18_KEYS,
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
