"""
tests/test_complete_user_experience.py — Regression tests for test_complete_user_experience.py.

Verifies:
1. Fail-closed authentication gating when credentials are absent.
2. Zero disclosure of passwords, JWTs, CSRF tokens, or raw credential-bearing response bodies.
3. Strict incremental SSE streaming validation (detecting buffered streams, missing done framing, early EOF).
4. Independent SHA provenance and deployment identity tracking.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

from scripts.test_complete_user_experience import (
    get_staging_test_credentials,
    main,
    run_user_experience_audit,
    validate_sse_stream_response,
)


class TestReleaseAcceptanceGating(unittest.TestCase):
    """Regression tests proving deployment identity enforcement and fail-closed release acceptance."""

    @patch("scripts.test_complete_user_experience.run_user_experience_audit")
    def test_successful_endpoints_cannot_override_deployment_identity_mismatch(self, mock_audit):
        """Even if all endpoint tests PASS, candidate/runtime SHA mismatch MUST return exit code 1 and NO-GO."""
        mock_audit.return_value = {
            "overall_status": "PASS",
            "stages": {
                "1_infrastructure": {
                    "status": "PASS",
                    "deployed_sha": "68bc5a50b221453d836ab0f4216146ab05503f29",
                },
                "2_authentication": {"status": "PASS"},
                "3_engineering_studies": {"status": "PASS"},
                "4_sse_streaming": {"status": "PASS"},
                "5_security_guards": {"status": "PASS"},
            },
            "defects_encountered": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "test_report_mismatch.json")
            exit_code = main([
                "--candidate-sha",
                "04c04f5b83ce890257af8a67e1b2674f3d19915d",
                "--output",
                output_path,
            ])

            self.assertEqual(exit_code, 1, "Exit code must be 1 on deployment identity mismatch")
            with open(output_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            self.assertEqual(data["candidate_release_sha"], "04c04f5b83ce890257af8a67e1b2674f3d19915d")
            self.assertEqual(data["tested_runtime_sha"], "68bc5a50b221453d836ab0f4216146ab05503f29")
            self.assertEqual(
                data["deployment_identity_verdict"],
                "ACTIVE_STAGING_DEPLOYMENT_DIFFERS_FROM_CANDIDATE",
            )
            self.assertFalse(data["deployment_identity_passed"])
            self.assertFalse(data["all_mandatory_gates_passed"])
            self.assertEqual(data["release_readiness"], "NO-GO")

    @patch("scripts.test_complete_user_experience.run_user_experience_audit")
    def test_unspecified_candidate_sha_blocks_release(self, mock_audit):
        """When candidate SHA is omitted, release gate must return BLOCKED and exit code 1."""
        mock_audit.return_value = {
            "overall_status": "PASS",
            "stages": {
                "1_infrastructure": {
                    "status": "PASS",
                    "deployed_sha": "68bc5a50b221453d836ab0f4216146ab05503f29",
                }
            },
            "defects_encountered": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict("os.environ", {}, clear=True):
                output_path = os.path.join(tmpdir, "test_report_unspecified.json")
                exit_code = main(["--output", output_path])

            self.assertEqual(exit_code, 1)
            with open(output_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            self.assertIsNone(data["candidate_release_sha"])
            self.assertEqual(data["deployment_identity_verdict"], "BLOCKED_CANDIDATE_SHA_UNSPECIFIED")
            self.assertFalse(data["deployment_identity_passed"])
            self.assertFalse(data["all_mandatory_gates_passed"])
            self.assertEqual(data["release_readiness"], "NO-GO")

    @patch("scripts.test_complete_user_experience.run_user_experience_audit")
    def test_matching_candidate_and_runtime_passes_release(self, mock_audit):
        """When candidate SHA matches runtime SHA and endpoints pass, release readiness is GO."""
        sha = "68bc5a50b221453d836ab0f4216146ab05503f29"
        mock_audit.return_value = {
            "overall_status": "PASS",
            "stages": {
                "1_infrastructure": {"status": "PASS", "deployed_sha": sha},
            },
            "defects_encountered": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "test_report_matching.json")
            exit_code = main(["--candidate-sha", sha, "--output", output_path])

            self.assertEqual(exit_code, 0)
            with open(output_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            self.assertEqual(data["candidate_release_sha"], sha)
            self.assertEqual(data["tested_runtime_sha"], sha)
            self.assertEqual(data["deployment_identity_verdict"], "VERIFIED_CANDIDATE_DEPLOYED")
            self.assertTrue(data["deployment_identity_passed"])
            self.assertTrue(data["all_mandatory_gates_passed"])
            self.assertEqual(data["release_readiness"], "GO")


class TestCredentialsAndSecurity(unittest.TestCase):
    """Test security constraints and fail-closed credential loading."""

    def test_credentials_fail_closed_when_env_missing(self):
        """When STAGING_TEST_PASSWORD and scratch files are absent, password must be empty."""
        with patch.dict("os.environ", {}, clear=True), patch("pathlib.Path.is_file", return_value=False):
            email, password = get_staging_test_credentials()
            self.assertEqual(password, "")
            self.assertTrue(email)

    def test_audit_fails_closed_without_calling_login_when_credentials_absent(self):
        """When password is not provided, audit must fail closed without attempting authentication."""
        with patch("httpx.Client.get") as mock_get, patch("httpx.Client.post") as mock_post:
            # Mock preflight /health, /readyz, /version
            def fake_get(url, *args, **kwargs):
                resp = MagicMock()
                resp.status_code = 200
                if "/health" in url:
                    resp.json.return_value = {"status": "healthy"}
                elif "/readyz" in url:
                    resp.json.return_value = {"ready": True, "checks": {"db": "healthy"}}
                elif "/version" in url:
                    resp.json.return_value = {"version": "2.1.0", "commit_sha": "68bc5a50b221453d836ab0f4216146ab05503f29"}
                elif "/info" in url:
                    resp.json.return_value = {"app": "AhmedETAP"}
                    resp.headers = {"content-type": "application/json"}
                return resp

            mock_get.side_effect = fake_get

            report = run_user_experience_audit(
                base_url="https://mock.staging.internal",
                email="tester@ahmedetap.internal",
                password="",  # Missing password
            )

            stage2 = report["stages"]["2_authentication"]
            self.assertEqual(stage2["status"], "BLOCKED_CREDENTIALS_NOT_CONFIGURED")
            self.assertEqual(stage2["error_classification"], "MISSING_PASSWORD_SECRET")
            # Post should NEVER be called on /api/v1/auth/login
            for call_item in mock_post.call_args_list:
                url_arg = call_item[0][0] if call_item[0] else call_item[1].get("url", "")
                self.assertNotIn("/api/v1/auth/login", url_arg)

    def test_zero_credential_disclosure_on_login_failure(self):
        """On 401 login failure, sanitize error; never record raw text or credential in report."""
        with patch("httpx.Client.get") as mock_get, patch("httpx.Client.post") as mock_post:
            # Mock preflight
            def fake_get(url, *args, **kwargs):
                resp = MagicMock()
                resp.status_code = 200
                if "/version" in url:
                    resp.json.return_value = {"commit_sha": "68bc5a50b221453d836ab0f4216146ab05503f29"}
                elif "/csrf/token" in url:
                    resp.json.return_value = {"token": "secret_csrf_12345"}
                else:
                    resp.json.return_value = {"status": "healthy", "ready": True}
                resp.headers = {"content-type": "application/json"}
                return resp

            mock_get.side_effect = fake_get

            fake_login_resp = MagicMock()
            fake_login_resp.status_code = 401
            fake_login_resp.text = "Sensitive detail: user password mismatched for hash $2b$12$xyz"
            mock_post.return_value = fake_login_resp

            report = run_user_experience_audit(
                base_url="https://mock.staging.internal",
                email="tester@ahmedetap.internal",
                password="test_secret_password_value",  # pragma: allowlist secret
            )

            stage2 = report["stages"]["2_authentication"]
            self.assertEqual(stage2["status"], "FAIL")
            self.assertEqual(stage2["error_classification"], "INVALID_CREDENTIALS")
            self.assertEqual(stage2["http_status"], 401)

            # Ensure neither password, nor raw text, nor token is anywhere in report JSON
            report_str = json.dumps(report)
            self.assertNotIn("test_secret_password_value", report_str)
            self.assertNotIn("Sensitive detail", report_str)
            self.assertNotIn("secret_csrf_12345", report_str)

    def test_zero_token_persistence_in_report_on_success(self):
        """On successful login, JWT and CSRF tokens must never be written to JSON report."""
        with patch("httpx.Client.get") as mock_get, patch("httpx.Client.post") as mock_post, patch("httpx.Client.stream") as mock_stream:
            def fake_get(url, *args, **kwargs):
                resp = MagicMock()
                resp.status_code = 200
                resp.headers = {"content-type": "application/json"}
                if "/version" in url:
                    resp.json.return_value = {"commit_sha": "68bc5a50b221453d836ab0f4216146ab05503f29"}
                elif "/csrf/token" in url:
                    resp.json.return_value = {"token": "csrf_token_val_999"}
                elif "/auth/me" in url:
                    resp.json.return_value = {"email": "tester@ahmedetap.internal", "role": "engineer", "tenant_id": "test_tenant"}
                elif "/readyz" in url:
                    resp.json.return_value = {"ready": True, "checks": {"db": "healthy"}}
                else:
                    resp.json.return_value = {"status": "healthy"}
                return resp

            mock_get.side_effect = fake_get

            def fake_post(url, *args, **kwargs):
                resp = MagicMock()
                if "/auth/login" in url:
                    resp.status_code = 200
                    resp.json.return_value = {"access_token": "super_secret_jwt_access_token_123"}
                elif "/studies/run" in url:
                    resp.status_code = 200
                    resp.json.return_value = {"success": True, "result": {}}
                else:
                    resp.status_code = 401
                    resp.json.return_value = {"detail": "unauthorized"}
                return resp

            mock_post.side_effect = fake_post

            fake_stream = MagicMock()
            fake_stream.status_code = 401
            mock_stream.return_value.__enter__.return_value = fake_stream

            report = run_user_experience_audit(
                base_url="https://mock.staging.internal",
                email="tester@ahmedetap.internal",
                password="any_password",  # pragma: allowlist secret
            )

            report_str = json.dumps(report)
            self.assertNotIn("super_secret_jwt_access_token_123", report_str)
            self.assertNotIn("csrf_token_val_999", report_str)


class TestSSEValidation(unittest.TestCase):
    """Test strict SSE streaming validation rules."""

    def test_rejects_non_event_stream_content_type(self):
        resp = MagicMock()
        resp.headers = {"content-type": "application/json"}
        with self.assertRaises(ValueError) as ctx:
            validate_sse_stream_response(resp, t0=0.0)
        self.assertIn("invalid Content-Type", str(ctx.exception))

    def test_rejects_stream_with_zero_tokens(self):
        resp = MagicMock()
        resp.headers = {"content-type": "text/event-stream"}
        resp.iter_lines.return_value = ["event: done", "data: [DONE]", ""]
        with self.assertRaises(ValueError) as ctx:
            validate_sse_stream_response(resp, t0=0.0)
        self.assertIn("without delivering any token/delta", str(ctx.exception))

    def test_rejects_stream_missing_terminal_event(self):
        resp = MagicMock()
        resp.headers = {"content-type": "text/event-stream"}
        resp.iter_lines.return_value = ["event: token", 'data: {"delta": "hello"}', ""]
        with self.assertRaises(ValueError) as ctx:
            validate_sse_stream_response(resp, t0=0.0)
        self.assertIn("terminal 'done'", str(ctx.exception))

    def test_rejects_in_band_error(self):
        resp = MagicMock()
        resp.headers = {"content-type": "text/event-stream"}
        resp.iter_lines.return_value = [
            "event: error",
            'data: {"error": "QuotaExceeded"}',
            "",
            "event: done",
            "data: [DONE]",
            "",
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_sse_stream_response(resp, t0=0.0)
        self.assertIn("In-band SSE error received", str(ctx.exception))

    def test_rejects_buffered_stream(self):
        """When all chunks arrive at identical timestamp (span < min_span), transport is buffered."""
        resp = MagicMock()
        resp.headers = {"content-type": "text/event-stream"}
        resp.iter_lines.return_value = [
            "event: token",
            'data: {"delta": "hello"}',
            "",
            "event: token",
            'data: {"delta": " world"}',
            "",
            "event: done",
            "data: [DONE]",
            "",
        ]
        # monotonic clock with virtually 0 elapsed time
        t_state = [0.01]
        def fake_monotonic():
            t_state[0] += 0.0001
            return t_state[0]

        with patch("time.monotonic", side_effect=fake_monotonic):
            with self.assertRaises(AssertionError) as ctx:
                validate_sse_stream_response(resp, t0=0.0, min_span_seconds=0.1)
            self.assertIn("Transport was BUFFERED", str(ctx.exception))

    def test_accepts_genuine_incremental_stream(self):
        """When chunks arrive across span >= min_span followed by done event."""
        resp = MagicMock()
        resp.headers = {"content-type": "text/event-stream"}
        resp.iter_lines.return_value = [
            "event: token",
            'data: {"delta": "hello"}',
            "",
            "event: token",
            'data: {"delta": " world"}',
            "",
            "event: done",
            "data: [DONE]",
            "",
        ]
        # monotonic clock with > 0.08s elapsed time between chunks
        t_state = [0.01]
        def fake_monotonic():
            t_state[0] += 0.05
            return t_state[0]

        with patch("time.monotonic", side_effect=fake_monotonic):
            metrics = validate_sse_stream_response(resp, t0=0.0, min_span_seconds=0.08)
            self.assertEqual(metrics["delta_events"], 2)
            self.assertTrue(metrics["terminal_event_verified"])
            self.assertGreaterEqual(metrics["event_span_sec"], 0.08)


if __name__ == "__main__":
    unittest.main()
