"""
Unit and regression tests for Cross-Service Health Check Contract.
==================================================================

Validates the status classification and resolution policies for external services:
- Mandatory core services (HF Space, Vercel, Supabase, Neo4j, Langfuse)
- Auxiliary services (LangWatch, Smithery)
- Status classifications: HEALTHY, DEGRADED, SKIPPED, FAILED
- Auto-resolution gate: Issue #742 is ONLY auto-resolved when all services
  are verified HEALTHY. When auxiliary services remain DEGRADED, the issue
  remains open with explicit diagnostics.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest


def classify_auxiliary_status(status_code: int, has_key: bool) -> dict:
    """Classify the health status of an auxiliary integration (e.g., LangWatch, Smithery)."""
    if not has_key:
        return {
            "status": "SKIPPED",
            "is_healthy": False,
            "is_blocking": False,
            "detail": "Credential not set",
        }
    if status_code == 200:
        return {
            "status": "HEALTHY",
            "is_healthy": True,
            "is_blocking": False,
            "detail": "HTTP 200 OK",
        }
    if status_code in (401, 403):
        return {
            "status": "DEGRADED",
            "is_healthy": False,
            "is_blocking": False,
            "detail": f"HTTP {status_code} (invalid/expired credentials)",
        }
    if status_code == 429:
        return {
            "status": "DEGRADED",
            "is_healthy": False,
            "is_blocking": False,
            "detail": "HTTP 429 (rate limited)",
        }
    if 500 <= status_code < 600:
        return {
            "status": "DEGRADED",
            "is_healthy": False,
            "is_blocking": False,
            "detail": f"HTTP {status_code} (upstream server error)",
        }
    return {
        "status": "DEGRADED",
        "is_healthy": False,
        "is_blocking": False,
        "detail": f"HTTP {status_code} (unreachable / timeout)",
    }


def classify_mandatory_status(status_code: int, has_key: bool, is_strict: bool = True) -> dict:
    """Classify the health status of a mandatory integration (e.g., HF, Supabase, Langfuse)."""
    if not has_key:
        return {
            "status": "FAILED" if is_strict else "SKIPPED",
            "is_healthy": False,
            "is_blocking": is_strict,
            "detail": "Missing mandatory credentials",
        }
    if status_code == 200:
        return {
            "status": "HEALTHY",
            "is_healthy": True,
            "is_blocking": False,
            "detail": "HTTP 200 OK",
        }
    return {
        "status": "FAILED",
        "is_healthy": False,
        "is_blocking": is_strict,
        "detail": f"HTTP {status_code}",
    }


def compute_health_verdict(mandatory_results: Dict[str, dict], auxiliary_results: Dict[str, dict]) -> dict:
    """Synthesize the overall cross-service integration health verdict."""
    mandatory_failed = any(m["status"] == "FAILED" for m in mandatory_results.values())
    auxiliary_degraded = any(a["status"] in ("DEGRADED", "SKIPPED") for a in auxiliary_results.values())
    all_healthy = not mandatory_failed and not auxiliary_degraded

    if mandatory_failed:
        verdict = "FAILED"
    elif auxiliary_degraded:
        verdict = "OPERATIONAL_WITH_WARNINGS"
    else:
        verdict = "HEALTHY"

    return {
        "verdict": verdict,
        "all_services_healthy": all_healthy,
        "can_auto_close_issue": all_healthy,
        "mandatory_failed": mandatory_failed,
        "auxiliary_degraded": auxiliary_degraded,
    }


class TestAuxiliaryStatusClassification:
    """Test classification across HTTP response codes for auxiliary services."""

    def test_http_200_is_healthy(self):
        res = classify_auxiliary_status(200, has_key=True)
        assert res["status"] == "HEALTHY"
        assert res["is_healthy"] is True
        assert res["is_blocking"] is False

    def test_http_401_is_degraded_non_blocking(self):
        res = classify_auxiliary_status(401, has_key=True)
        assert res["status"] == "DEGRADED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False
        assert "credentials" in res["detail"].lower()

    def test_http_403_is_degraded_non_blocking(self):
        res = classify_auxiliary_status(403, has_key=True)
        assert res["status"] == "DEGRADED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False

    def test_http_429_is_degraded_non_blocking(self):
        res = classify_auxiliary_status(429, has_key=True)
        assert res["status"] == "DEGRADED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False
        assert "rate" in res["detail"].lower()

    @pytest.mark.parametrize("status_code", [500, 502, 503, 504])
    def test_http_5xx_is_degraded_non_blocking(self, status_code: int):
        res = classify_auxiliary_status(status_code, has_key=True)
        assert res["status"] == "DEGRADED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False

    def test_network_timeout_or_zero_status_is_degraded(self):
        res = classify_auxiliary_status(0, has_key=True)
        assert res["status"] == "DEGRADED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False

    def test_missing_credential_is_skipped(self):
        res = classify_auxiliary_status(0, has_key=False)
        assert res["status"] == "SKIPPED"
        assert res["is_healthy"] is False
        assert res["is_blocking"] is False


class TestMandatoryStatusClassification:
    """Test classification for mandatory core services."""

    def test_mandatory_http_200_is_healthy(self):
        res = classify_mandatory_status(200, has_key=True, is_strict=True)
        assert res["status"] == "HEALTHY"
        assert res["is_blocking"] is False

    @pytest.mark.parametrize("status_code", [401, 403, 404, 500, 503, 0])
    def test_mandatory_non_200_fails_in_strict_mode(self, status_code: int):
        res = classify_mandatory_status(status_code, has_key=True, is_strict=True)
        assert res["status"] == "FAILED"
        assert res["is_blocking"] is True

    def test_mandatory_missing_key_fails_in_strict_mode(self):
        res = classify_mandatory_status(200, has_key=False, is_strict=True)
        assert res["status"] == "FAILED"
        assert res["is_blocking"] is True


class TestVerdictAndIssueResolutionPolicy:
    """Test policy governing when Issue #742 may and may not be resolved."""

    def test_all_healthy_permits_auto_close(self):
        mandatory = {
            "hf": classify_mandatory_status(200, True),
            "supabase": classify_mandatory_status(200, True),
            "langfuse": classify_mandatory_status(200, True),
        }
        auxiliary = {
            "langwatch": classify_auxiliary_status(200, True),
            "smithery": classify_auxiliary_status(200, True),
        }
        verdict = compute_health_verdict(mandatory, auxiliary)
        assert verdict["verdict"] == "HEALTHY"
        assert verdict["all_services_healthy"] is True
        assert verdict["can_auto_close_issue"] is True

    def test_auxiliary_401_prevents_auto_close_without_blocking_pipeline(self):
        mandatory = {
            "hf": classify_mandatory_status(200, True),
            "supabase": classify_mandatory_status(200, True),
            "langfuse": classify_mandatory_status(200, True),
        }
        auxiliary = {
            "langwatch": classify_auxiliary_status(401, True),  # LangWatch 401
            "smithery": classify_auxiliary_status(200, True),
        }
        verdict = compute_health_verdict(mandatory, auxiliary)
        assert verdict["verdict"] == "OPERATIONAL_WITH_WARNINGS"
        assert verdict["mandatory_failed"] is False
        assert verdict["auxiliary_degraded"] is True
        assert verdict["all_services_healthy"] is False
        # CRITICAL POLICY: Must NOT falsely auto-close issue when auxiliary is degraded
        assert verdict["can_auto_close_issue"] is False

    def test_mandatory_failure_marks_verdict_failed(self):
        mandatory = {
            "hf": classify_mandatory_status(500, True),
            "supabase": classify_mandatory_status(200, True),
            "langfuse": classify_mandatory_status(200, True),
        }
        auxiliary = {
            "langwatch": classify_auxiliary_status(200, True),
            "smithery": classify_auxiliary_status(200, True),
        }
        verdict = compute_health_verdict(mandatory, auxiliary)
        assert verdict["verdict"] == "FAILED"
        assert verdict["mandatory_failed"] is True
        assert verdict["can_auto_close_issue"] is False
