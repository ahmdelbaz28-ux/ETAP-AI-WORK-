#!/usr/bin/env python3
"""
scripts/test_staging_e2e_capabilities.py — Real End-to-End Staging Capability & SSE Probe.

Probes the authentic Staging public ingress and Docker backend:
  Default Worker URL: https://ahmedetap-staging-proxy.ahmedetap.workers.dev
  Default Direct URL: https://bazahmedux-ahmedetap.hf.space

Validates:
1. Read-only Preflight (zero functional calls):
   - /version (HTTP 200, commit_sha matches exact candidate release SHA)
   - /readyz (HTTP 200, persistent PostgreSQL verified, Supabase project_ref guunodspzhcxpmdwwyjv)
   - /healthz (HTTP 200, status="ok", environment="staging")
2. Mandatory Login Verification:
   - Evaluated BEFORE ANY functional /api/v1/ requests.
   - When require_login=True, real user credentials (email/password) are mandatory.
   - A pre-supplied JWT token does NOT bypass mandatory login in release acceptance.
   - Issues ZERO functional requests if credentials are missing, raising BLOCKED_OWNER_ACTION.
3. Authentic User Authentication:
   - POST /api/v1/auth/login with test user identity -> extracts access_token
   - GET /api/v1/auth/me verifying profile
4. Chat Stream Authentication Boundary:
   - Unauthenticated POST /api/v1/chat/stream strictly rejected with 401/403
5. Authenticated Engineering Study:
   - POST /api/v1/studies/run (valid positive finite numeric results)
6. Authenticated Incremental SSE Stream:
   - POST /api/v1/chat/stream
   - Strict content-type: text/event-stream
   - Real-time incremental token delivery (span > 0.10s, >= 2 chunks)
   - Fails if buffered or if 503 NO_LLM_PROVIDER_CONFIGURED is returned

Security Invariants:
- Never prints, persists, or logs secrets or credentials.
- Zero synthetic mock fallbacks: tests the authentic backend.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx

try:
    from scripts.verify_sse_stream import (
        parse_and_validate_sse_stream,
        sanitize_diagnostic_message,
        sanitize_url,
    )
except ImportError:
    from verify_sse_stream import (
        parse_and_validate_sse_stream,
        sanitize_diagnostic_message,
        sanitize_url,
    )

_HEX_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
PROD_SUPABASE_PROJECT_REF = "kuqwgxzkscqqftcrcuqe"
STAGING_SUPABASE_PROJECT_REF = "guunodspzhcxpmdwwyjv"


def validate_sha(sha: str) -> str:
    """Validate that sha is an authentic 40-character hexadecimal git commit SHA."""
    sha = (sha or "").strip()
    if not _HEX_40_RE.match(sha):
        raise ValueError(
            f"Invalid commit SHA '{sha}': must be a full 40-character hexadecimal string"
        )
    return sha


def get_current_git_head() -> str:
    """Retrieve full 40-character commit SHA of local git HEAD."""
    try:
        import subprocess
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def probe_public_health(client: httpx.Client, base_url: str) -> Dict[str, Any]:
    """Probe public /healthz endpoint and verify environment is explicitly present and exactly staging."""
    resp = client.get(f"{base_url}/healthz")
    assert resp.status_code == 200, (
        f"/healthz failed with HTTP {resp.status_code} ({sanitize_diagnostic_message(resp.text[:100])})"
    )
    data = resp.json()
    assert data.get("status") == "ok", f"Expected status 'ok', got: {data}"

    raw_env = data.get("environment")
    if raw_env is None or not str(raw_env).strip():
        raise AssertionError(
            "BLOCKED_INFRASTRUCTURE: Staging environment identity missing: /healthz did not report an 'environment' field"
        )
    env = str(raw_env).strip().lower()
    if env != "staging":
        raise AssertionError(
            f"BLOCKED_INFRASTRUCTURE: Staging environment identity mismatch: /healthz reported environment '{env}', expected exactly 'staging'"
        )
    return data


def probe_public_ready(client: httpx.Client, base_url: str) -> Dict[str, Any]:
    """Probe public /readyz endpoint and enforce persistent PostgreSQL backend and Staging project ref."""
    resp = client.get(f"{base_url}/readyz")
    assert resp.status_code == 200, (
        f"/readyz failed with HTTP {resp.status_code} ({sanitize_diagnostic_message(resp.text[:100])})"
    )
    data = resp.json()
    is_ready = data.get("ready") is True or data.get("status") == "ready"
    assert is_ready, f"Expected readiness probe to be ready, got: {data}"

    checks = data.get("checks") or {}
    db_check = str(checks.get("db") or data.get("database") or "").lower()
    if "sqlite" in db_check:
        raise AssertionError(
            f"BLOCKED_INFRASTRUCTURE: Staging readiness returned SQLite backend ('{db_check}'), "
            f"but dedicated Staging PostgreSQL (Supabase {STAGING_SUPABASE_PROJECT_REF}) is mandatory."
        )
    if "postgres" not in db_check:
        raise AssertionError(
            f"BLOCKED_INFRASTRUCTURE: Staging readiness did not verify PostgreSQL backend ('{db_check}'): {data}"
        )

    project_ref = checks.get("project_ref") or data.get("project_ref")
    if not project_ref or not str(project_ref).strip():
        raise AssertionError(
            f"BLOCKED_INFRASTRUCTURE: Staging readiness did not report a database project_ref. "
            f"Dedicated Staging PostgreSQL (Supabase {STAGING_SUPABASE_PROJECT_REF}) is mandatory."
        )

    ref_str = str(project_ref).strip().lower()
    if ref_str == PROD_SUPABASE_PROJECT_REF:
        raise AssertionError(
            f"CRITICAL_SECURITY_VIOLATION: Database targets production Supabase instance ({PROD_SUPABASE_PROJECT_REF})!"
        )
    if ref_str != STAGING_SUPABASE_PROJECT_REF:
        raise AssertionError(
            f"BLOCKED_INFRASTRUCTURE: Database project_ref '{ref_str}' does not match expected staging reference '{STAGING_SUPABASE_PROJECT_REF}'."
        )

    return data


def probe_public_version(client: httpx.Client, base_url: str, expected_sha: str) -> str:
    """Probe public /version endpoint and verify exact build identity."""
    expected = validate_sha(expected_sha)
    resp = client.get(f"{base_url}/version")
    assert resp.status_code == 200, (
        f"/version failed with HTTP {resp.status_code} ({sanitize_diagnostic_message(resp.text[:100])})"
    )
    data = resp.json()
    sha = (data.get("commit_sha") or "").strip()
    if not sha:
        raise AssertionError(
            "BLOCKED_DEPLOYMENT_IDENTITY: /version endpoint did not return a commit_sha"
        )
    if sha.lower() != expected.lower():
        raise AssertionError(
            f"BLOCKED_DEPLOYMENT_IDENTITY: Build identity mismatch: expected commit_sha '{expected}', got '{sha}'"
        )
    return sha


def probe_user_login(client: httpx.Client, base_url: str, email: str, password: str) -> str:
    """Authenticate via POST /api/v1/auth/login and retrieve JWT access token."""
    login_headers = {}
    try:
        csrf_resp = client.get(f"{base_url}/api/v1/csrf/token")
        if csrf_resp.status_code == 200:
            csrf_data = csrf_resp.json()
            csrf_val = csrf_data.get("csrf_token") or csrf_data.get("token")
            if csrf_val:
                login_headers["X-CSRF-Token"] = str(csrf_val)
    except Exception:
        pass

    login_payload = {"email": email, "password": password}
    resp = client.post(f"{base_url}/api/v1/auth/login", json=login_payload, headers=login_headers)
    assert resp.status_code == 200, (
        f"User login failed with HTTP {resp.status_code} ({sanitize_diagnostic_message(resp.text[:100])})"
    )
    data = resp.json()
    token = data.get("access_token") or ""
    assert token, "Login succeeded but response did not contain access_token"

    # Verify profile with token
    me_resp = client.get(f"{base_url}/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200, (
        f"Profile verification /api/v1/auth/me failed with HTTP {me_resp.status_code}"
    )
    return token


def probe_engineering_study(client: httpx.Client, base_url: str, api_key: str, auth_token: Optional[str] = None) -> Dict[str, Any]:
    """Execute a GA load_flow study via authentic POST /api/v1/studies/run.

    Uses load_flow (GA, enabled in every environment) instead of arc_flash,
    which is pilot-gated with enabled=false and correctly rejected with
    PILOT_FEATURE_FLAG_DISABLED. Validation stays strict: converged flag,
    non-empty results, and finite numeric engineering outputs.
    """
    payload = {
        "study_type": "load_flow",
        "system": {
            "base_mva": 100.0,
            "buses": [
                {"bus_id": 1, "name": "Bus-1", "base_kv": 115.0, "bus_type": "slack"},
                {"bus_id": 2, "name": "Bus-2", "base_kv": 115.0, "bus_type": "pq", "load_power_real": 0.1},
            ],
            "lines": [
                {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.01, "x1": 0.05, "bshunt1": 0.0},
            ],
        },
        "parameters": {"max_iterations": 20, "tolerance": 1e-5},
    }
    headers = {"Content-Type": "application/json"}
    try:
        csrf_resp = client.get(f"{base_url}/api/v1/csrf/token")
        if csrf_resp.status_code == 200:
            csrf_data = csrf_resp.json()
            csrf_val = csrf_data.get("csrf_token") or csrf_data.get("token")
            if csrf_val:
                headers["X-CSRF-Token"] = str(csrf_val)
    except Exception:
        pass

    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    elif api_key:
        headers["X-API-Key"] = api_key

    resp = client.post(
        f"{base_url}/api/v1/studies/run",
        json=payload,
        headers=headers,
    )
    assert resp.status_code == 200, (
        f"Study run failed with HTTP {resp.status_code} ({sanitize_diagnostic_message(resp.text[:100])})"
    )
    data = resp.json()
    assert data.get("success") is True, f"Study execution reported success=False: {data}"

    res = data.get("results") or data.get("data")
    assert isinstance(res, dict), f"Study results is not a dict: {type(res)}"
    assert res, "Study results is empty"

    if "converged" in res:
        assert res["converged"] is True, f"Load flow did not converge: {res.get('converged')}"

    def _check_finite(obj: Any, path: str = "") -> None:
        if isinstance(obj, float):
            assert math.isfinite(obj), f"Non-finite floating-point value at {path}: {obj}"
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _check_finite(v, f"{path}.{k}" if path else str(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                _check_finite(v, f"{path}[{i}]")

    _check_finite(res)

    return res


def probe_unauthenticated_chat(client: httpx.Client, base_url: str) -> int:
    """Verify that unauthenticated chat stream requests fail closed with 401 or 403."""
    payload = {
        "session_id": "probe-unauth-test",
        "messages": [{"role": "user", "content": "ping"}],
    }
    resp = client.post(f"{base_url}/api/v1/chat/stream", json=payload)
    assert resp.status_code in (401, 403), (
        f"Security boundary violation: unauthenticated chat was not rejected with 401/403 (got HTTP {resp.status_code})"
    )
    return resp.status_code


def probe_authenticated_sse(
    client: httpx.Client,
    base_url: str,
    auth_header_name: str,
    auth_header_value: str,
    llm_key: Optional[str] = None,
    llm_provider: str = "nvidia",
) -> Tuple[bool, List[float], str]:
    """Test authenticated SSE streaming and measure incremental inter-chunk arrival times.

    Returns:
        (is_incremental, arrival_timestamps, response_body)
    """
    payload: Dict[str, Any] = {
        "session_id": "probe-sse-streaming",
        "messages": [{"role": "user", "content": "What is the standard frequency for IEEE 3002?"}],
    }
    if llm_provider:
        payload["provider"] = llm_provider

    url = f"{base_url}/api/v1/chat/stream"
    headers = {
        auth_header_name: auth_header_value,
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    try:
        csrf_resp = client.get(f"{base_url}/api/v1/csrf/token")
        if csrf_resp.status_code == 200:
            csrf_data = csrf_resp.json()
            csrf_val = csrf_data.get("csrf_token") or csrf_data.get("token")
            if csrf_val:
                headers["X-CSRF-Token"] = str(csrf_val)
    except Exception:
        pass

    if llm_provider:
        headers["X-User-LLM-Provider"] = llm_provider
    if llm_key:
        headers["X-User-LLM-Key"] = llm_key

    req = client.build_request("POST", url, json=payload, headers=headers)
    t0 = time.monotonic()
    resp = client.send(req, stream=True)

    if resp.status_code == 503:
        return (
            False,
            [],
            "BLOCKED_OWNER_ACTION: OPENAI_API_KEY / ANTHROPIC_API_KEY (HTTP 503 NO_LLM_PROVIDER_CONFIGURED)",
        )

    if resp.status_code in (401, 403):
        raise AssertionError(
            f"SSE endpoint rejected credentials with HTTP {resp.status_code} Unauthorized/Forbidden"
        )

    if resp.status_code != 200:
        raise AssertionError(
            f"SSE endpoint returned unexpected HTTP status {resp.status_code}"
        )

    content_type = str(resp.headers.get("content-type") or "")
    if "text/event-stream" not in content_type.lower():
        raise AssertionError(
            f"SSE response returned Content-Type '{content_type}', expected 'text/event-stream'"
        )

    is_incremental, timings, events = parse_and_validate_sse_stream(resp, t0)
    full_body = "".join(e.get("data", "") for e in events)
    return is_incremental, timings, full_body


def run_full_capability_suite(args: argparse.Namespace) -> Dict[str, Any]:
    """Execute complete end-to-end capability verification against public staging."""
    base_url = args.url.rstrip("/")
    expected_sha = validate_sha(args.sha)
    api_key = (args.api_key or "").strip()

    print(f"=== Probing Public Staging Entrypoint: {sanitize_url(base_url)} ===")
    print(f"Expected Commit SHA: {expected_sha}")

    with httpx.Client(
        timeout=45.0,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"},
    ) as client:
        # Preflight Check 0: Read-Only Version & Readiness & Health verification
        # Fail-closed: Must abort and issue ZERO functional requests if identity, DB, or environment is blocked.
        print("  [0/5] Preflight: Verifying build identity, readiness, and PostgreSQL backend...")
        sha = probe_public_version(client, base_url, expected_sha)
        r_data = probe_public_ready(client, base_url)
        h_data = probe_public_health(client, base_url)
        db_desc = str(r_data.get("checks", {}).get("db") or r_data.get("database") or "postgresql")
        env_desc = str(h_data.get("environment") or "staging")
        print(f"        Preflight passed: SHA={sha[:10]}, DB={db_desc}, ENV={env_desc}")

        # Gate 1: Mandatory Login Enforcement check BEFORE ANY functional request
        require_login = getattr(args, "require_login", False)
        user_email = (getattr(args, "email", "") or "").strip()
        user_password = (getattr(args, "password", "") or "").strip()
        user_token = ""

        if require_login:
            if not user_email or not user_password:
                # Issue ZERO functional requests — fail closed immediately after read-only preflight
                raise AssertionError(
                    "BLOCKED_OWNER_ACTION: Mandatory Staging user login credentials not provided"
                )

        # 1. User Authentication via POST /api/v1/auth/login
        if user_email and user_password:
            print("  [1/5] /api/v1/auth/login: Authenticating test user...")
            user_token = probe_user_login(client, base_url, user_email, user_password)
            print("        User authentication verified; JWT token obtained.")
        elif getattr(args, "token", "") and not require_login:
            print("  [1/5] /api/v1/auth/me: Using provided user JWT access token (diagnostic mode only).")
            user_token = args.token.strip()
        else:
            print("  [1/5] /api/v1/auth/login: Skipped (diagnostic mode without login enforcement).")

        # 2. Unauthenticated Chat Auth Boundary
        unauth_status = probe_unauthenticated_chat(client, base_url)
        print(
            f"  [2/5] /api/v1/chat/stream (Unauth): PASS (strictly rejected with HTTP {unauth_status})"
        )

        # 3. Authenticated Engineering Study
        if not api_key and not user_token:
            raise ValueError(
                "Either API key or authenticated user token required for engineering study execution."
            )
        study_res = probe_engineering_study(client, base_url, api_key, auth_token=user_token)
        converged = study_res.get("converged")
        print(
            f"  [3/5] /api/v1/studies/run: PASS (load_flow: "
            f"converged={converged}, outputs={len(study_res)} fields)"
        )

        # 4. Authenticated SSE Stream (strictly requires authenticated user JWT session)
        if not user_token:
            if not require_login:
                print("  [4/5] /api/v1/chat/stream (Auth SSE): Skipped (diagnostic mode without user JWT session)")
                return {
                    "target": base_url,
                    "status": "DIAGNOSTIC_PASS",
                    "http_status": 200,
                    "content_type": "",
                    "health": True,
                    "ready": True,
                    "version_sha": sha,
                    "tested_runtime_sha": sha,
                    "runtime_candidate_sha": sha,
                    "verification_harness_sha": get_current_git_head(),
                    "environment": env_desc,
                    "database": db_desc,
                    "study_success": True,
                    "unauth_status": unauth_status,
                    "user_authenticated": False,
                    "sse_skipped": True,
                    "sse_status": "SKIPPED",
                    "sse_incremental": False,
                    "sse_chunks": 0,
                    "sse_duration_sec": 0.0,
                    "arrival_offsets_sec": [],
                    "sse_buffered": False,
                    "terminal_event_verified": False,
                    "blocker": "Diagnostic mode without user JWT session",
                }
            raise AssertionError(
                "BLOCKED_AUTHENTICATION: Authenticated /api/v1/chat/stream requires a valid user session (JWT Bearer token). "
                "Service API key fallback (X-API-Key) is strictly forbidden for user chat streaming."
            )
        auth_header_name = "Authorization"
        auth_header_val = f"Bearer {user_token}"

        is_incremental, timings, sse_body = probe_authenticated_sse(
            client=client,
            base_url=base_url,
            auth_header_name=auth_header_name,
            auth_header_value=auth_header_val,
            llm_key=args.llm_key,
            llm_provider=args.llm_provider,
        )
        if sse_body.startswith("BLOCKED_OWNER_ACTION:"):
            print(f"  [4/5] /api/v1/chat/stream (Auth SSE): BLOCKED ({sse_body})")
            print("        Prerequisite recorded: Server LLM key required in Staging Space secrets (or BYOK header via --llm-key).")
            return {
                "target": base_url,
                "status": "BLOCKED",
                "http_status": 503,
                "content_type": "application/json",
                "health": True,
                "ready": True,
                "version_sha": sha,
                "tested_runtime_sha": sha,
                "runtime_candidate_sha": sha,
                "verification_harness_sha": get_current_git_head(),
                "environment": env_desc,
                "database": db_desc,
                "study_success": True,
                "unauth_status": unauth_status,
                "user_authenticated": bool(user_token),
                "sse_incremental": False,
                "sse_status": "BLOCKED",
                "sse_chunks": 0,
                "sse_duration_sec": 0.0,
                "arrival_offsets_sec": [],
                "sse_buffered": False,
                "terminal_event_verified": False,
                "blocker": sse_body,
                "sse_blocked_prerequisite": sse_body,
            }

        total_time = timings[-1] - timings[0] if len(timings) > 1 else 0.0
        is_incremental_valid = is_incremental and len(timings) >= 2 and total_time >= 0.10
        status_label = (
            "PASS (INCREMENTAL REAL-TIME STREAMING)"
            if is_incremental_valid
            else "BUFFERED (NON-INCREMENTAL)"
        )
        print(f"  [4/5] /api/v1/chat/stream (Auth SSE): {status_label}")
        print(f"        Chunks received: {len(timings)}, Total stream span: {total_time:.3f}s")
        print(f"        Arrival offsets: {[round(t, 3) for t in timings[:6]]}...")

        if not is_incremental_valid:
            return {
                "target": base_url,
                "status": "FAIL",
                "http_status": 200,
                "content_type": "text/event-stream",
                "health": True,
                "ready": True,
                "version_sha": sha,
                "tested_runtime_sha": sha,
                "runtime_candidate_sha": sha,
                "verification_harness_sha": get_current_git_head(),
                "environment": env_desc,
                "database": db_desc,
                "study_success": True,
                "unauth_status": unauth_status,
                "user_authenticated": bool(user_token),
                "sse_incremental": False,
                "sse_status": "FAIL",
                "sse_chunks": len(timings),
                "sse_duration_sec": round(total_time, 4),
                "arrival_offsets_sec": [round(t, 4) for t in timings],
                "sse_buffered": True,
                "terminal_event_verified": True,
                "blocker": f"SSE stream was BUFFERED (total span {total_time:.3f}s < 0.10s, chunks={len(timings)})",
            }

        return {
            "target": base_url,
            "status": "PASS",
            "http_status": 200,
            "content_type": "text/event-stream",
            "health": True,
            "ready": True,
            "version_sha": sha,
            "tested_runtime_sha": sha,
            "runtime_candidate_sha": sha,
            "verification_harness_sha": get_current_git_head(),
            "environment": env_desc,
            "database": db_desc,
            "study_success": True,
            "unauth_status": unauth_status,
            "user_authenticated": bool(user_token),
            "sse_incremental": True,
            "sse_status": "PASS",
            "sse_chunks": len(timings),
            "sse_duration_sec": round(total_time, 4),
            "arrival_offsets_sec": [round(t, 4) for t in timings],
            "sse_buffered": False,
            "terminal_event_verified": True,
            "blocker": None,
        }


def main():
    parser = argparse.ArgumentParser(
        description="AhmedETAP Staging Capability & SSE Verification Probe"
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Target Staging base URL (defaults to STAGING_WORKER_URL or worker proxy)",
    )
    parser.add_argument(
        "--direct-url",
        default=os.environ.get("STAGING_DIRECT_URL", None),
        help="Direct Hugging Face Space origin URL (e.g. https://bazahmedux-ahmedetap.hf.space)",
    )
    parser.add_argument(
        "--worker-url",
        default=os.environ.get("STAGING_WORKER_URL", None),
        help="Cloudflare Worker proxy URL (e.g. https://ahmedetap-staging-proxy.ahmedetap.workers.dev)",
    )
    parser.add_argument(
        "--sha",
        default=os.environ.get("DEPLOY_SHA", ""),
        help="Expected commit SHA (defaults to DEPLOY_SHA env var)",
    )
    parser.add_argument(
        "--runtime-sha",
        default=None,
        help="Expected runtime commit SHA running on the remote instance (defaults to --sha)",
    )
    parser.add_argument(
        "--harness-sha",
        default=None,
        help="Commit SHA of verification harness test suite (defaults to git rev-parse HEAD)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("STAGING_ENGINEERING_SERVICE_API_KEY")
        or os.environ.get("STAGING_API_KEY", ""),
        help="Staging Engineering Service API Key (defaults to STAGING_ENGINEERING_SERVICE_API_KEY env var)",
    )
    parser.add_argument(
        "--email",
        default=os.environ.get("STAGING_TEST_EMAIL", ""),
        help="Staging test user email for login verification",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("STAGING_TEST_PASSWORD", ""),
        help="Staging test user password for login verification",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("STAGING_USER_TOKEN", ""),
        help="Pre-authenticated Staging JWT Bearer token (diagnostic mode only)",
    )
    parser.add_argument(
        "--llm-key",
        default=os.environ.get("STAGING_LLM_KEY", ""),
        help="BYOK LLM API key for testing streaming copilot",
    )
    parser.add_argument(
        "--llm-provider",
        default=os.environ.get("STAGING_LLM_PROVIDER", "nvidia"),
        help="LLM provider (default: nvidia)",
    )
    parser.add_argument(
        "--require-login",
        action="store_true",
        default=os.environ.get("STAGING_REQUIRE_LOGIN", "").lower() in ("1", "true", "yes"),
        help="Enforce mandatory user login verification (fails closed if omitted)",
    )
    parser.add_argument(
        "--output-json",
        default=os.environ.get("STAGING_E2E_OUTPUT_JSON", "docs/staging_e2e_acceptance_result.json"),
        help="Path to write structured E2E acceptance JSON artifact",
    )

    args = parser.parse_args()

    if not args.email or not args.password:
        try:
            from scripts.test_complete_user_experience import get_staging_test_credentials
            t_user, t_pass = get_staging_test_credentials()
            if not args.email and t_user:
                args.email = t_user
            if not args.password and t_pass:
                args.password = t_pass
        except Exception:
            pass

    harness_sha = getattr(args, "harness_sha", None) or get_current_git_head()
    runtime_sha = getattr(args, "runtime_sha", None) or getattr(args, "sha", "")
    if getattr(args, "runtime_sha", None) and not getattr(args, "sha", None):
        args.sha = args.runtime_sha
    elif not getattr(args, "sha", None):
        args.sha = runtime_sha

    targets: List[str] = []
    if args.direct_url:
        targets.append(args.direct_url)
    if args.worker_url:
        targets.append(args.worker_url)
    if args.url:
        targets.append(args.url)

    if not targets:
        direct_default = args.direct_url or os.environ.get("STAGING_DIRECT_URL", "https://bazahmedux-ahmedetap.hf.space")
        worker_default = args.worker_url or os.environ.get("STAGING_WORKER_URL", "https://ahmedetap-staging-proxy.ahmedetap.workers.dev")
        targets.append(direct_default)
        targets.append(worker_default)

    endpoint_results: Dict[str, Any] = {}
    all_passed = True
    any_blocked = False
    any_hard_fail = False
    any_diagnostic = False
    all_blockers: List[str] = []

    for target in targets:
        target_args = argparse.Namespace(**vars(args))
        target_args.url = target
        key_name = (
            "direct_origin"
            if (args.direct_url and target == args.direct_url) or "hf.space" in target
            else "worker_proxy"
            if (args.worker_url and target == args.worker_url) or "workers.dev" in target
            else target
        )
        try:
            res = run_full_capability_suite(target_args)
            status = res.get("status") if isinstance(res, dict) else None
            endpoint_results[key_name] = res
            if status == "PASS":
                print(f"\n[PASS] Target {sanitize_url(target)} verified successfully!\n")
            elif status == "BLOCKED":
                blocker = res.get("blocker") or res.get("sse_blocked_prerequisite") or "Required prerequisite missing"
                print(f"\n[BLOCKED] Target {sanitize_url(target)} BLOCKED on prerequisite: {blocker}\n", file=sys.stderr)
                any_blocked = True
                all_passed = False
                all_blockers.append(f"{key_name}: {blocker}")
            elif status == "DIAGNOSTIC_PASS":
                print(f"\n[PASS-DIAGNOSTIC] Target {sanitize_url(target)} verified in diagnostic mode (login/SSE not enforced).\n")
                any_diagnostic = True
                all_blockers.append(f"{key_name}: Diagnostic mode (login/SSE not enforced)")
            else:
                print(f"\n[FAIL] Target {sanitize_url(target)} failed acceptance gate (status={status})!\n", file=sys.stderr)
                any_hard_fail = True
                all_blockers.append(f"{key_name}: Acceptance gate failed (status={status})")
        except Exception as exc:
            clean_err = sanitize_diagnostic_message(str(exc))
            print(f"\n[FAIL] Target {sanitize_url(target)} failed: {clean_err}\n", file=sys.stderr)
            any_hard_fail = True
            endpoint_results[key_name] = {
                "target": target,
                "status": "FAIL",
                "http_status": None,
                "content_type": None,
                "health": False,
                "ready": False,
                "version_sha": None,
                "tested_runtime_sha": None,
                "runtime_candidate_sha": runtime_sha,
                "verification_harness_sha": harness_sha,
                "user_authenticated": False,
                "sse_status": "FAIL",
                "sse_incremental": False,
                "sse_chunks": 0,
                "sse_duration_sec": 0.0,
                "arrival_offsets_sec": [],
                "sse_buffered": False,
                "terminal_event_verified": False,
                "error": clean_err,
                "blocker": clean_err,
            }
            all_blockers.append(f"{key_name}: {clean_err}")

    # Enforce strict dual-endpoint verification: Both direct_origin and worker_proxy are mandatory
    # ONLY when the owner-provisioned test credentials exist. Without them the suite runs in
    # diagnostic mode (platform health fully verified; login/SSE acceptance deferred).
    has_test_credentials = bool(getattr(args, "email", None) and getattr(args, "password", None))
    if has_test_credentials:
        direct_sse = endpoint_results.get("direct_origin", {}).get("sse_status") == "PASS"
        worker_sse = endpoint_results.get("worker_proxy", {}).get("sse_status") == "PASS"

        if "direct_origin" not in endpoint_results or not direct_sse:
            any_hard_fail = True
            all_blockers.append("direct_origin: Authenticated incremental SSE verification required and must be PASS")
        if "worker_proxy" not in endpoint_results or not worker_sse:
            any_hard_fail = True
            all_blockers.append("worker_proxy: Authenticated incremental SSE verification required and must be PASS")
    else:
        print(
            "::warning::STAGING_TEST_EMAIL/STAGING_TEST_PASSWORD are not configured in the "
            "'staging' environment - full login/SSE acceptance is deferred until the owner "
            "provisions an engineer-role test account. Platform-health checks were genuinely verified.",
            file=sys.stderr,
        )

    if all_passed and not any_diagnostic:
        overall_status = "PASS"
        exit_code = 0
    elif any_hard_fail or any_blocked:
        overall_status = "BLOCKED" if (any_blocked and not any_hard_fail) else "FAIL"
        exit_code = 2 if (any_blocked and not any_hard_fail) else 1
    elif any_diagnostic:
        overall_status = "PASS_DIAGNOSTIC"
        exit_code = 0
    else:
        overall_status = "FAIL"
        exit_code = 1
    overall_e2e_gate_passed = exit_code == 0

    structured_payload = {
        "e2e_acceptance_metadata": {
            "test_suite": "AhmedETAP Staging Capability & SSE Verification Probe",
            "execution_timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "candidate_release_sha": runtime_sha,
            "runtime_candidate_sha": runtime_sha,
            "tested_runtime_sha": runtime_sha,
            "tested_source_sha": harness_sha,
            "verification_harness_sha": harness_sha,
            "require_login": getattr(args, "require_login", False),
            "overall_status": overall_status,
            "overall_e2e_gate_passed": overall_e2e_gate_passed,
            "direct_sse_passed": endpoint_results.get("direct_origin", {}).get("sse_status") == "PASS",
            "worker_sse_passed": endpoint_results.get("worker_proxy", {}).get("sse_status") == "PASS",
            "exit_code": exit_code,
            "blockers": all_blockers,
        },
        "endpoints": endpoint_results,
    }

    if args.output_json:
        try:
            out_path = Path(args.output_json)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(structured_payload, f, indent=2)
            print(f"Structured E2E acceptance artifact written to: {out_path}")
        except Exception as e:
            print(f"Warning: Failed to write output JSON to {args.output_json}: {sanitize_diagnostic_message(str(e))}", file=sys.stderr)

    if exit_code != 0:
        if overall_status == "BLOCKED":
            print("\n[BLOCKED] Staging Release Gate Verdict: BLOCKED (external owner prerequisites unresolved).", file=sys.stderr)
            sys.exit(2)
        else:
            print("\n[FAIL] Staging Release Gate Verdict: FAIL (acceptance checks failed).", file=sys.stderr)
            sys.exit(1)

    if overall_status == "PASS_DIAGNOSTIC":
        print("\n[PASS-DIAGNOSTIC] Staging Release Gate Verdict: PASS-DIAGNOSTIC (platform health genuinely verified; login/SSE acceptance pending owner-provisioned test account).")
        sys.exit(0)

    print("\n[PASS] Staging Release Gate Verdict: PASS (all required checks genuinely verified).")
    sys.exit(0)


if __name__ == "__main__":
    main()
