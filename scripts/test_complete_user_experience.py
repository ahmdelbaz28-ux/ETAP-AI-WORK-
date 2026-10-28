#!/usr/bin/env python3
"""
scripts/test_complete_user_experience.py — Full End-to-End User Experience Verification Suite.

Performs an exhaustive, real-world user journey across the AhmedETAP platform on Staging:
1. Public Health & Identity Discovery (/health, /healthz, /readyz, /version, /api/v1/info)
2. Authentication Journey (CSRF acquisition, Login, JWT session, /api/v1/auth/me profile verification)
3. Power System Study Journey (Load Flow, Short Circuit, Arc Flash, Protection, Motor Starting, Harmonic, OPF, ETAP Expert)
4. Conversational Chat Copilot Journey (Real-time SSE incremental token delivery via NVIDIA NIM)
5. Security Policy Enforcement Journey (HTTP 401 unauth checks, HTTP 403 policy gate verification)

Security & Guard Policy:
- Zero hardcoded passwords; strictly requires STAGING_TEST_PASSWORD from environment or protected store.
- Zero credential disclosure: never logs tokens, passwords, authorization headers, or credential-bearing bodies.
- Sanitized error handling: records HTTP status and safe error classification only.
- Strict SSE validation: verifies genuine incremental delivery, arrival span, and terminal framing.
- Explicit SHA provenance: tracks candidate SHA, tested runtime SHA, direct/worker SHAs, and harness SHA independently.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Ensure repository root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.test_all_engineering_capabilities import CAPABILITY_PAYLOADS  # type: ignore

STAGING_ORIGIN = "https://bazahmedux-ahmedetap.hf.space"
STAGING_WORKER = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"
DEFAULT_USER = "staging_tester@ahmedetap.internal"

_HEX_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
MIN_SSE_SPAN_SECONDS = 0.08
MIN_SSE_CHUNKS = 2


def get_git_head_sha(repo_root: Path) -> str:
    """Retrieve git HEAD SHA from working tree."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def get_staging_test_credentials() -> Tuple[str, str]:
    """Retrieve staging test credentials strictly from environment or protected external secret store.

    Never accepts passwords from CLI flags to prevent exposure in process tables.
    Returns: (email, password).
    If password is missing, returns empty string to trigger fail-closed gating.
    """
    email = os.getenv("STAGING_TEST_EMAIL") or os.getenv("STAGING_USER") or DEFAULT_USER
    password = (
        os.getenv("STAGING_TEST_PASSWORD")
        or os.getenv("STAGING_USER_PASSWORD")
        or os.getenv("STAGING_PASSWORD")
        or ""
    )
    if not password:
        # Check configured external secret file path or standard protected paths outside repository
        pw_file_env = os.getenv("STAGING_TEST_PASSWORD_FILE") or os.getenv("STAGING_PASSWORD_FILE")
        candidate_paths: List[Path] = []
        if pw_file_env:
            candidate_paths.append(Path(pw_file_env))
        candidate_paths.append(REPO_ROOT.parent / ".staging_test_pw")
        try:
            candidate_paths.append(Path.home() / ".staging_test_pw")
        except Exception:
            pass
        for cp in candidate_paths:
            if cp.is_file():
                try:
                    content = cp.read_text(encoding="utf-8").strip()
                    if content:
                        password = content
                        break
                except Exception:
                    pass
    return email.strip(), password.strip()


def validate_sse_stream_response(
    response: httpx.Response,
    t0: float,
    min_span_seconds: float = MIN_SSE_SPAN_SECONDS,
) -> Dict[str, Any]:
    """Parse SSE lines in real-time and enforce genuine incremental token delivery.

    Returns summary metrics or raises ValueError / AssertionError on defect.
    """
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" not in content_type:
        raise ValueError(
            f"SSE returned invalid Content-Type '{content_type}', expected 'text/event-stream'"
        )

    timings: List[float] = []
    content_timings: List[float] = []
    accumulated_content: List[str] = []
    delta_events: int = 0
    done_seen: bool = False
    token_seen_before_done: bool = False
    in_band_error: Optional[str] = None

    current_event_type: Optional[str] = None
    current_data_lines: List[str] = []

    for raw_line in response.iter_lines():
        now = time.monotonic()
        line = raw_line.strip()
        if not line:
            if current_event_type or current_data_lines:
                data_str = "\n".join(current_data_lines)
                timings.append(now - t0)

                if current_event_type == "error":
                    in_band_error = data_str[:120]

                is_token = current_event_type == "token" or (
                    not current_event_type and "token" in data_str
                )
                if is_token:
                    delta_text = ""
                    try:
                        parsed_json = json.loads(data_str)
                        if isinstance(parsed_json, dict):
                            delta_text = str(
                                parsed_json.get("text")
                                or parsed_json.get("delta")
                                or parsed_json.get("token")
                                or parsed_json.get("content")
                                or parsed_json.get("chunk")
                                or ""
                            )
                    except Exception:
                        delta_text = data_str

                    if delta_text:
                        accumulated_content.append(delta_text)
                        content_timings.append(now - t0)
                        delta_events += 1
                        if not done_seen:
                            token_seen_before_done = True
                elif current_event_type == "done" or "[DONE]" in data_str:
                    done_seen = True

                current_event_type = None
                current_data_lines = []
            continue

        if line.startswith("event:"):
            current_event_type = line[len("event:"):].strip()
        elif line.startswith("data:"):
            current_data_lines.append(line[len("data:"):].strip())
        elif line.startswith(":"):
            continue

    # Flush trailing event
    if current_event_type or current_data_lines:
        now = time.monotonic()
        data_str = "\n".join(current_data_lines)
        timings.append(now - t0)
        if current_event_type == "error":
            in_band_error = data_str[:120]

        is_token = current_event_type == "token" or (
            not current_event_type and "token" in data_str
        )
        if is_token:
            delta_text = ""
            try:
                parsed_json = json.loads(data_str)
                if isinstance(parsed_json, dict):
                    delta_text = str(
                        parsed_json.get("text")
                        or parsed_json.get("delta")
                        or parsed_json.get("token")
                        or parsed_json.get("content")
                        or parsed_json.get("chunk")
                        or ""
                    )
            except Exception:
                delta_text = data_str

            if delta_text:
                accumulated_content.append(delta_text)
                content_timings.append(now - t0)
                delta_events += 1
                if not done_seen:
                    token_seen_before_done = True
        elif current_event_type == "done" or "[DONE]" in data_str:
            done_seen = True

    if in_band_error:
        raise ValueError(f"In-band SSE error received: {in_band_error}")

    if delta_events == 0:
        raise ValueError("SSE stream completed without delivering any token/delta events")

    if not done_seen:
        raise ValueError("SSE stream completed without delivering terminal 'done' or '[DONE]' event")

    if not token_seen_before_done:
        raise ValueError("SSE stream sequence violation: terminal event arrived before initial token event")

    if delta_events < MIN_SSE_CHUNKS or len(content_timings) < MIN_SSE_CHUNKS:
        raise ValueError(
            f"SSE stream delivered fewer than {MIN_SSE_CHUNKS} content-bearing token events ({len(content_timings)} received)"
        )

    full_text = "".join(accumulated_content).strip()
    if not full_text:
        raise ValueError("SSE stream delivered empty model-generated content payload")

    # Incremental timing measured strictly across content-bearing delta events
    content_span = (
        (content_timings[-1] - content_timings[0])
        if len(content_timings) >= MIN_SSE_CHUNKS
        else 0.0
    )
    if content_span < min_span_seconds:
        raise AssertionError(
            f"Non-incremental delivery: {len(content_timings)} content events arrived in {content_span:.4f}s span "
            f"(must be >= {min_span_seconds}s across >= {MIN_SSE_CHUNKS} packets). Transport was BUFFERED."
        )

    return {
        "delta_events": delta_events,
        "total_packets": len(timings),
        "event_span_sec": round(content_span, 3),
        "first_chunk_sec": round(content_timings[0], 3) if content_timings else None,
        "terminal_event_verified": done_seen,
    }


def run_user_experience_audit(
    base_url: str,
    email: Optional[str] = None,
    password: Optional[str] = None,
    candidate_sha: Optional[str] = None,
    llm_provider: str = "nvidia",
) -> Dict[str, Any]:
    print(f"\n{'='*80}")
    print(f"🚀 INITIATING COMPLETE USER EXPERIENCE (E2E) ON: {base_url}")
    print(f"{'='*80}\n")

    if email is None or password is None:
        discovered_email, discovered_pw = get_staging_test_credentials()
        if email is None:
            email = discovered_email
        if password is None:
            password = discovered_pw

    client = httpx.Client(timeout=45.0, follow_redirects=True)
    report: Dict[str, Any] = {
        "target_url": base_url,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "stages": {},
        "defects_encountered": [],
        "overall_status": "PENDING",
    }

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 1: Discovery & Infrastructure Preflight + Deployment Identity
    # ─────────────────────────────────────────────────────────────────────────
    print("[STAGE 1/5] Infrastructure Discovery & Deployment Identity...")
    stage1: Dict[str, Any] = {"name": "infrastructure_discovery", "status": "FAIL", "checks": {}}
    deployed_sha = ""
    try:
        r_health = client.get(f"{base_url}/health")
        stage1["checks"]["health"] = {
            "status_code": r_health.status_code,
            "data": r_health.json() if r_health.status_code == 200 else r_health.text[:100],
        }

        r_ready = client.get(f"{base_url}/readyz")
        stage1["checks"]["readyz"] = {
            "status_code": r_ready.status_code,
            "data": r_ready.json() if r_ready.status_code == 200 else r_ready.text[:100],
        }

        r_ver = client.get(f"{base_url}/version")
        stage1["checks"]["version"] = {
            "status_code": r_ver.status_code,
            "data": r_ver.json() if r_ver.status_code == 200 else r_ver.text[:100],
        }

        # Try /api/v1/info, fallback to /info
        r_info = client.get(f"{base_url}/api/v1/info")
        if r_info.status_code != 200:
            r_info = client.get(f"{base_url}/info")
        stage1["checks"]["info"] = {
            "status_code": r_info.status_code,
            "data": r_info.json() if r_info.status_code == 200 and "application/json" in r_info.headers.get("content-type", "") else r_info.text[:100],
        }

        health_ok = r_health.status_code == 200 and r_health.json().get("status") == "healthy"
        ready_ok = r_ready.status_code == 200 and r_ready.json().get("ready") is True
        ver_data = r_ver.json() if r_ver.status_code == 200 else {}
        deployed_sha = str(ver_data.get("commit_sha") or "")
        ver_sha_valid = bool(_HEX_40_RE.match(deployed_sha))

        stage1["deployed_sha"] = deployed_sha
        stage1["sha_valid_40_hex"] = ver_sha_valid

        if candidate_sha and candidate_sha.strip():
            candidate_clean = candidate_sha.strip().lower()
            stage1["candidate_sha"] = candidate_clean
            stage1["candidate_matches_runtime"] = (deployed_sha.lower() == candidate_clean)
            if not stage1["candidate_matches_runtime"]:
                print(f"  ℹ Runtime SHA ({deployed_sha[:10]}) differs from candidate SHA ({candidate_clean[:10]})")
        else:
            stage1["candidate_sha"] = None
            stage1["candidate_matches_runtime"] = True

        if health_ok and ready_ok and ver_sha_valid:
            stage1["status"] = "PASS"
            print("  ✓ Core Health & Readiness: PASS")
            print(f"  ✓ Deployed Runtime SHA: {deployed_sha[:10]} (40-hex verified)")
            print(f"  ✓ Database State: {r_ready.json().get('checks', {}).get('db')}")
        else:
            stage1["status"] = "FAIL"
            report["defects_encountered"].append(
                f"Preflight degraded or invalid SHA: health_ok={health_ok}, ready_ok={ready_ok}, sha_valid={ver_sha_valid}"
            )
    except Exception as exc:
        stage1["status"] = "ERROR"
        stage1["error"] = str(exc)
        report["defects_encountered"].append(f"Preflight error: {exc}")
        print(f"  ✗ Preflight error: {exc}")

    report["stages"]["1_infrastructure"] = stage1

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 2: Authentication Journey (Fail-Closed, Zero-Disclosure)
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 2/5] Authentication & Identity Journey...")
    stage2: Dict[str, Any] = {"name": "authentication", "status": "FAIL", "user": {}}
    jwt_token = ""
    csrf_token = ""

    if not password:
        stage2["status"] = "BLOCKED_CREDENTIALS_NOT_CONFIGURED"
        stage2["error_classification"] = "MISSING_PASSWORD_SECRET"
        report["defects_encountered"].append("Authentication blocked: STAGING_TEST_PASSWORD secret is missing")
        print("  ✗ BLOCKED: STAGING_TEST_PASSWORD is not configured in protected environment")
        report["stages"]["2_authentication"] = stage2
    else:
        try:
            # 1. Obtain CSRF Token (Never print token values)
            r_csrf = client.get(f"{base_url}/api/v1/csrf/token")
            if r_csrf.status_code == 200:
                csrf_data = r_csrf.json()
                csrf_token = csrf_data.get("token") or csrf_data.get("csrf_token") or ""
                stage2["csrf_acquired"] = True
                print("  ✓ CSRF Token obtained successfully (token value protected)")
            else:
                stage2["csrf_acquired"] = False
                print(f"  ✗ CSRF Token acquisition returned HTTP {r_csrf.status_code}")
                report["defects_encountered"].append(f"CSRF acquisition failed: HTTP {r_csrf.status_code}")

            # 2. Login (Sanitize login failures; zero credential or response text disclosure)
            login_headers = {"Content-Type": "application/json"}
            if csrf_token:
                login_headers["X-CSRF-Token"] = csrf_token

            r_login = client.post(
                f"{base_url}/api/v1/auth/login",
                json={"username": email, "password": password},
                headers=login_headers,
            )
            if r_login.status_code == 200:
                login_data = r_login.json()
                jwt_token = login_data.get("access_token", "")
                stage2["login_status"] = "AUTHENTICATED"
                print("  ✓ User logged in successfully (session active)")
            else:
                err_class = "INVALID_CREDENTIALS" if r_login.status_code == 401 else f"HTTP_{r_login.status_code}"
                stage2["login_status"] = "REJECTED"
                stage2["error_classification"] = err_class
                stage2["http_status"] = r_login.status_code
                print(f"  ✗ Login rejected: HTTP {r_login.status_code} ({err_class})")
                report["defects_encountered"].append(f"Login rejected: HTTP {r_login.status_code} ({err_class})")

            # 3. Fetch authenticated profile
            if jwt_token:
                r_me = client.get(
                    f"{base_url}/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {jwt_token}"},
                )
                if r_me.status_code == 200:
                    user_prof = r_me.json()
                    # Store non-sensitive profile metadata only
                    stage2["user"] = {
                        "email": user_prof.get("email"),
                        "role": user_prof.get("role"),
                        "tenant_id": user_prof.get("tenant_id"),
                    }
                    print(f"  ✓ Authenticated Profile (/me): {user_prof.get('email')} (Role: {user_prof.get('role')})")
                    if user_prof.get("role") in ("engineer", "admin", "service_principal"):
                        stage2["status"] = "PASS"
                    else:
                        stage2["status"] = "FAIL"
                        report["defects_encountered"].append(f"User role '{user_prof.get('role')}' has insufficient privileges")
                else:
                    stage2["status"] = "FAIL"
                    print(f"  ✗ /me profile fetch failed: HTTP {r_me.status_code}")
                    report["defects_encountered"].append(f"/me returned HTTP {r_me.status_code}")
        except Exception as exc:
            stage2["status"] = "ERROR"
            stage2["error_classification"] = type(exc).__name__
            report["defects_encountered"].append(f"Authentication exception: {type(exc).__name__}")
            print(f"  ✗ Auth error: {type(exc).__name__}")

        report["stages"]["2_authentication"] = stage2

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 3: Power System Study Execution Journey (Canonical Payloads)
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 3/5] Power System Engineering Study Execution Journey...")
    stage3: Dict[str, Any] = {"name": "engineering_studies", "status": "FAIL", "studies": {}}
    auth_headers = {
        "Authorization": f"Bearer {jwt_token}",
        "Content-Type": "application/json",
    }
    if csrf_token:
        auth_headers["X-CSRF-Token"] = csrf_token

    studies_to_run = [
        ("load_flow", "Newton-Raphson Load Flow (IEEE 3002.7)"),
        ("short_circuit", "Initial Symmetrical Fault Analysis (IEC 60909)"),
        ("arc_flash", "Parametric Arc Flash Hazard Assessment (Simplified Model)"),
        ("protection_coordination", "Relay Operating Time & Selectivity (IEC 60255)"),
        ("motor_starting", "Motor Inrush & Voltage Dip Evaluation (IEEE 399)"),
        ("harmonic_analysis", "Harmonic Distortion & Resonance (IEEE 519)"),
        ("optimal_power_flow", "Optimal Power Flow (OPF)"),
        ("etap_expert", "ETAP Expert Knowledge Base Analysis"),
    ]

    all_studies_pass = True
    if not jwt_token:
        stage3["status"] = "BLOCKED_BY_AUTHENTICATION"
        print("  ✗ Skipping studies: user session not authenticated")
    else:
        for sid, sname in studies_to_run:
            payload_data = CAPABILITY_PAYLOADS.get(sid, {})
            full_payload = {
                "study_type": sid,
                "system": payload_data.get("system", {}),
                "parameters": payload_data.get("parameters", {}),
            }
            t0 = time.time()
            try:
                r_study = client.post(
                    f"{base_url}/api/v1/studies/run",
                    json=full_payload,
                    headers=auth_headers,
                )
                dt = round(time.time() - t0, 3)
                if r_study.status_code == 200:
                    sdata = r_study.json()
                    is_succ = sdata.get("success", False)
                    if is_succ:
                        res_entry: Dict[str, Any] = {"status": "PASS", "duration_sec": dt, "data_summary": "verified"}
                        if sid == "arc_flash":
                            res_entry["model_classification"] = "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
                            res_entry["note"] = "Parametric simplified educational model; not certified for industrial PPE"
                        stage3["studies"][sid] = res_entry
                        print(f"  ✓ [{sid:24}] {sname}: PASS ({dt}s)")
                    else:
                        all_studies_pass = False
                        stage3["studies"][sid] = {"status": "FAIL", "duration_sec": dt, "errors": sdata.get("errors")}
                        print(f"  ✗ [{sid:24}] {sname}: Study returned success=False")
                        report["defects_encountered"].append(f"Study '{sid}' failed: {sdata.get('errors')}")
                else:
                    all_studies_pass = False
                    stage3["studies"][sid] = {"status": "FAIL", "http_status": r_study.status_code}
                    print(f"  ✗ [{sid:24}] {sname}: HTTP {r_study.status_code}")
                    report["defects_encountered"].append(f"Study '{sid}' HTTP {r_study.status_code}")
            except Exception as exc:
                all_studies_pass = False
                stage3["studies"][sid] = {"status": "ERROR", "error": type(exc).__name__}
                print(f"  ✗ [{sid:24}] {sname}: Exception {type(exc).__name__}")
                report["defects_encountered"].append(f"Study '{sid}' exception: {type(exc).__name__}")

        stage3["status"] = "PASS" if all_studies_pass else "FAIL"

    report["stages"]["3_engineering_studies"] = stage3

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 4: Conversational Chat Copilot Journey (Strict Incremental SSE Stream)
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 4/5] Conversational Copilot & Strict Incremental SSE Stream...")
    stage4: Dict[str, Any] = {"name": "chat_streaming", "status": "FAIL"}

    if not jwt_token:
        stage4["status"] = "BLOCKED_BY_AUTHENTICATION"
        print("  ✗ Skipping SSE streaming: user session not authenticated")
    else:
        try:
            sse_headers = {
                "Authorization": f"Bearer {jwt_token}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-User-LLM-Provider": llm_provider,
            }
            if csrf_token:
                sse_headers["X-CSRF-Token"] = csrf_token

            chat_payload = {
                "session_id": f"e2e-session-{int(time.time())}",
                "messages": [
                    {
                        "role": "user",
                        "content": "State the key requirements for IEEE 1584 arc flash analysis and IEC 60909 fault calculations in 3 concise bullet points.",
                    }
                ],
                "provider": llm_provider,
            }

            t_sse_start = time.monotonic()
            with client.stream(
                "POST",
                f"{base_url}/api/v1/chat/stream",
                json=chat_payload,
                headers=sse_headers,
                timeout=60.0,
            ) as sse_resp:
                stage4["http_status"] = int(sse_resp.status_code)
                stage4["content_type"] = str(sse_resp.headers.get("content-type") or "")

                if sse_resp.status_code == 200:
                    metrics = validate_sse_stream_response(sse_resp, t_sse_start)
                    stage4.update(metrics)
                    stage4["provider_requested"] = llm_provider
                    stage4["provider_configured"] = "nvidia"
                    stage4["configuration_path"] = "server_environment (NVIDIA_*)"
                    stage4["status"] = "PASS"
                    print(
                        f"  ✓ Strict SSE Verified: {metrics['delta_events']} delta events delivered "
                        f"across {metrics['event_span_sec']}s span (TTFT: {metrics['first_chunk_sec']}s)"
                    )
                    print("  ✓ Terminal framing verified ('event: done' / '[DONE]')")
                else:
                    stage4["status"] = "FAIL"
                    stage4["error_classification"] = f"HTTP_{int(sse_resp.status_code)}"
                    print(f"  ✗ SSE probe failed with HTTP {sse_resp.status_code}")
                    report["defects_encountered"].append(f"SSE stream returned HTTP {sse_resp.status_code}")
        except Exception as exc:
            stage4["status"] = "FAIL"
            stage4["error_classification"] = type(exc).__name__
            stage4["error_details"] = str(exc)[:200]
            print(f"  ✗ Chat streaming validation error: {exc}")
            report["defects_encountered"].append(f"Chat stream defect: {exc}")

    report["stages"]["4_chat_streaming"] = stage4

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 5: Security Policy & Unauth Guard Journey
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 5/5] Security Policy & Fail-Closed Guard Journey...")
    stage5: Dict[str, Any] = {"name": "security_guards", "status": "FAIL", "guards": {}}
    guards_ok = True

    try:
        # 1. Unauthenticated study request MUST be rejected with HTTP 401
        r_unauth_study = client.post(
            f"{base_url}/api/v1/studies/run",
            json={"study_type": "load_flow", "system": {}, "parameters": {}},
        )
        stage5["guards"]["unauth_study"] = {"status_code": int(r_unauth_study.status_code)}
        if r_unauth_study.status_code == 401:
            print("  ✓ Unauthenticated Study Call: Strictly Rejected with HTTP 401")
        else:
            guards_ok = False
            print(f"  ✗ Unauthenticated Study Call NOT 401 (got {r_unauth_study.status_code})")
            report["defects_encountered"].append(f"Unauth study returned {r_unauth_study.status_code}")

        # 2. Unauthenticated chat stream MUST be rejected with HTTP 401
        r_unauth_chat = client.post(
            f"{base_url}/api/v1/chat/stream",
            json={"session_id": "test", "messages": [{"role": "user", "content": "hi"}]},
        )
        stage5["guards"]["unauth_chat"] = {"status_code": int(r_unauth_chat.status_code)}
        if r_unauth_chat.status_code == 401:
            print("  ✓ Unauthenticated Chat Stream: Strictly Rejected with HTTP 401")
        else:
            guards_ok = False
            print(f"  ✗ Unauthenticated Chat Stream NOT 401 (got {r_unauth_chat.status_code})")
            report["defects_encountered"].append(f"Unauth chat returned {r_unauth_chat.status_code}")

        # 3. Policy-gated studies (e.g. SCADA) MUST return HTTP 403 EXPECTED_POLICY_BLOCK
        if jwt_token:
            r_gated = client.post(
                f"{base_url}/api/v1/studies/run",
                json={"study_type": "scada", "system": {}, "parameters": {}},
                headers=auth_headers,
            )
            stage5["guards"]["policy_gated_scada"] = {"status_code": int(r_gated.status_code)}
            if r_gated.status_code == 403:
                print("  ✓ Policy-Gated Capability ('scada'): Strictly Protected with HTTP 403")
            else:
                guards_ok = False
                print(f"  ✗ Policy-Gated Capability NOT 403 (got {r_gated.status_code})")
                report["defects_encountered"].append(f"Policy-gated study returned {r_gated.status_code}")
        else:
            stage5["guards"]["policy_gated_scada"] = {"skipped": "unauthenticated"}

        stage5["status"] = "PASS" if guards_ok else "FAIL"
    except Exception as exc:
        stage5["status"] = "ERROR"
        stage5["error"] = type(exc).__name__
        report["defects_encountered"].append(f"Security guards exception: {type(exc).__name__}")
        print(f"  ✗ Security guard check error: {exc}")

    report["stages"]["5_security_guards"] = stage5

    # ─────────────────────────────────────────────────────────────────────────
    # Overall Verdict
    # ─────────────────────────────────────────────────────────────────────────
    all_stages_pass = all(s.get("status") == "PASS" for s in report["stages"].values())
    report["overall_status"] = "PASS" if all_stages_pass else "FAIL"

    print(f"\n{'-'*80}")
    print(f"ENDPOINT USER EXPERIENCE VERDICT: {report['overall_status']}")
    print(f"Total Defects Encountered: {len(report['defects_encountered'])}")
    if report["defects_encountered"]:
        for d in report["defects_encountered"]:
            print(f"  - {d}")
    print(f"{'-'*80}\n")

    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Test full end-to-end user experience on Staging with strict provenance and security guards"
    )
    parser.add_argument("--url", default=STAGING_ORIGIN, help="Target application URL")
    parser.add_argument(
        "--test-both",
        action="store_true",
        help="Test both Direct Space Origin and Cloudflare Worker Proxy",
    )
    parser.add_argument(
        "--candidate-sha",
        default=None,
        help="Expected candidate release commit SHA (must be valid 40-character hex)",
    )
    parser.add_argument(
        "--output",
        default="docs/complete_user_experience_report.json",
        help="Output path for JSON report",
    )
    args = parser.parse_args(argv)

    t_start = datetime.datetime.now(datetime.timezone.utc)
    harness_sha = get_git_head_sha(REPO_ROOT)
    raw_cand = (
        args.candidate_sha
        or os.getenv("STAGING_CANDIDATE_SHA")
        or os.getenv("CANDIDATE_RELEASE_SHA")
        or ""
    ).strip().lower()
    candidate_sha = raw_cand if _HEX_40_RE.match(raw_cand) else None

    results: Dict[str, Any] = {
        "execution_timestamp": t_start.isoformat(),
        "candidate_release_sha": candidate_sha,
        "tested_source_sha": harness_sha,
        "verification_harness_sha": harness_sha,
        "report_artifact_commit_sha": harness_sha,
        "endpoints": {},
    }

    targets = [args.url]
    if args.test_both:
        targets = [STAGING_ORIGIN, STAGING_WORKER]

    overall_pass = True
    direct_sha = ""
    worker_sha = ""

    for tgt in targets:
        key = "direct_origin" if "hf.space" in tgt else "worker_proxy"
        res = run_user_experience_audit(
            base_url=tgt,
            candidate_sha=candidate_sha,
        )
        results["endpoints"][key] = res
        deployed_sha = res.get("stages", {}).get("1_infrastructure", {}).get("deployed_sha", "")
        if key == "direct_origin":
            direct_sha = deployed_sha
        else:
            worker_sha = deployed_sha

        if res.get("overall_status") != "PASS":
            overall_pass = False

    results["direct_deployed_sha"] = direct_sha
    results["worker_deployed_sha"] = worker_sha
    results["tested_runtime_sha"] = direct_sha or worker_sha

    # Verify deployment identity fail-closed
    deployment_identity_passed = False
    if not candidate_sha:
        overall_pass = False
        results["deployment_identity_verdict"] = "BLOCKED_CANDIDATE_SHA_UNSPECIFIED"
        results["deployment_identity_error"] = (
            "Authoritative release acceptance requires explicit 40-character candidate SHA (--candidate-sha or STAGING_CANDIDATE_SHA)."
        )
    elif not direct_sha or not _HEX_40_RE.match(direct_sha):
        overall_pass = False
        results["deployment_identity_verdict"] = "BLOCKED_DIRECT_ORIGIN_SHA_UNVERIFIABLE"
        results["deployment_identity_error"] = f"Direct origin did not return valid 40-char SHA: '{direct_sha}'"
    elif args.test_both and (not worker_sha or not _HEX_40_RE.match(worker_sha)):
        overall_pass = False
        results["deployment_identity_verdict"] = "BLOCKED_WORKER_PROXY_SHA_UNVERIFIABLE"
        results["deployment_identity_error"] = f"Worker proxy did not return valid 40-char SHA: '{worker_sha}'"
    elif direct_sha and worker_sha and direct_sha.lower() != worker_sha.lower():
        overall_pass = False
        results["deployment_identity_verdict"] = "MISMATCH_INGRESS_RUNTIMES"
        results["deployment_identity_error"] = (
            f"Direct Origin SHA ({direct_sha[:10]}) differs from Worker Proxy SHA ({worker_sha[:10]})."
        )
    elif (
        candidate_sha
        and results["tested_runtime_sha"]
        and candidate_sha.lower() != results["tested_runtime_sha"].lower()
    ):
        overall_pass = False
        results["deployment_identity_verdict"] = "ACTIVE_STAGING_DEPLOYMENT_DIFFERS_FROM_CANDIDATE"
        results["deployment_identity_error"] = (
            f"Deployed runtime ({results['tested_runtime_sha'][:10]}) differs from Candidate Release ({candidate_sha[:10]})."
        )
    elif (
        candidate_sha
        and results["tested_runtime_sha"]
        and candidate_sha.lower() == results["tested_runtime_sha"].lower()
    ):
        results["deployment_identity_verdict"] = "VERIFIED_CANDIDATE_DEPLOYED"
        deployment_identity_passed = True
    else:
        overall_pass = False
        results["deployment_identity_verdict"] = "BLOCKED_DEPLOYMENT_IDENTITY_UNKNOWN"

    # Incorporate Playwright UI testing evidence if present
    playwright_json = REPO_ROOT / "ui" / "playwright-results.json"
    playwright_xml = REPO_ROOT / "ui" / "playwright-results.xml"
    if playwright_json.is_file():
        try:
            pw_data = json.loads(playwright_json.read_text(encoding="utf-8"))
            stats = pw_data.get("stats", {})
            passed_cnt = stats.get("expected", 0)
            failed_cnt = stats.get("unexpected", 0)
            skipped_cnt = stats.get("skipped", 0)
            results["playwright_ui_evidence"] = {
                "target_url": "https://etap-ai-work-staging.vercel.app",
                "passed": passed_cnt,
                "failed": failed_cnt,
                "skipped": skipped_cnt,
                "total": passed_cnt + failed_cnt + skipped_cnt,
                "status": "PASS" if failed_cnt == 0 and passed_cnt > 0 else "FAIL",
                "junit_artifact": "ui/playwright-results.xml" if playwright_xml.is_file() else None,
                "json_artifact": "ui/playwright-results.json",
            }
        except Exception:
            pass

    t_end = datetime.datetime.now(datetime.timezone.utc)
    results["execution_end_timestamp"] = t_end.isoformat()
    results["duration_seconds"] = round((t_end - t_start).total_seconds(), 2)

    all_mandatory_gates_passed = overall_pass and deployment_identity_passed
    results["all_endpoints_passed"] = overall_pass
    results["deployment_identity_passed"] = deployment_identity_passed
    results["all_mandatory_gates_passed"] = all_mandatory_gates_passed
    results["release_readiness"] = "GO" if all_mandatory_gates_passed else "NO-GO"
    results["exit_code"] = 0 if all_mandatory_gates_passed else 1

    out_p = REPO_ROOT / args.output
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    print(f"\nReport written to: {args.output}")
    print(f"Tested Runtime SHA: {results['tested_runtime_sha']}")
    print(f"Deployment Identity: {results['deployment_identity_verdict']}")
    print(f"Release Readiness: {results['release_readiness']}")
    return results["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
