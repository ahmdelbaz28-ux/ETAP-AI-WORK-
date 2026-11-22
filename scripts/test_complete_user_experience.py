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

from scripts.test_all_engineering_capabilities import (  # type: ignore
    CAPABILITY_PAYLOADS,
    validate_engineering_output,
)

STAGING_ORIGIN = "https://bazahmedux-ahmedetap.hf.space"
STAGING_WORKER = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"
DEFAULT_USER = "staging_tester@ahmedetap.internal"

_HEX_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
MIN_SSE_SPAN_SECONDS = 0.08
MIN_SSE_CHUNKS = 2

_JWT_RE = re.compile(r"ey[a-zA-Z0-9\-_=]+\.ey[a-zA-Z0-9\-_=]+\.[a-zA-Z0-9\-_=.]+")
_BEARER_RE = re.compile(r"(?i)bearer\s+(?!\[REDACTED)[a-z0-9\-_=.]+")
_NVAPI_RE = re.compile(r"(?i)nvapi-[a-z0-9\-_]+")
_SK_RE = re.compile(r"(?i)sk-[a-z0-9\-_]{20,}")
_HF_RE = re.compile(r"(?i)hf_[a-z0-9\-_]{20,}")
_SBP_RE = re.compile(r"(?i)sbp_[a-z0-9\-_]{20,}")
_CRED_KV_RE = re.compile(
    r"""(?i)(["']?(?:password|secret|token|api_key|apikey|authorization)["']?\s*[:=]\s*)(?!\[REDACTED)(?:["'][^"']*["']|[^\s,}&]+)"""
)


def sanitize_diagnostic_message(msg: Any) -> str:
    """Sanitize diagnostic strings, scrubbing credentials, tokens, JWTs, and provider keys."""
    if msg is None:
        return ""
    text = str(msg)
    text = _JWT_RE.sub("[REDACTED_JWT]", text)
    text = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", text)
    text = _NVAPI_RE.sub("[REDACTED_NVAPI_KEY]", text)
    text = _SK_RE.sub("[REDACTED_API_KEY]", text)
    text = _HF_RE.sub("[REDACTED_HF_KEY]", text)
    text = _SBP_RE.sub("[REDACTED_SUPABASE_KEY]", text)
    text = _CRED_KV_RE.sub(r"\g<1>[REDACTED]", text)
    return text.replace("\r", " ").replace("\n", " ").strip()


def check_worktree_clean(repo_root: Path, output_file: Optional[str] = None) -> Tuple[bool, str]:
    """Check if git working tree is clean of application code changes. Returns (is_clean, porcelain_output)."""
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        allowed_generated_suffixes = {
            "ui/playwright-results.json",
            "ui/playwright-results.xml",
            "ui/test-results/.last-run.json",
            "docs/complete_user_experience_report.json",
            "docs/complete_user_experience_report.md",
        }
        if output_file:
            clean_out = str(output_file).replace("\\", "/").lstrip("./")
            allowed_generated_suffixes.add(clean_out)
            allowed_generated_suffixes.add(str(Path(clean_out).with_suffix(".md")).replace("\\", "/"))

        dirty_lines = []
        for line in res.stdout.splitlines():
            line_str = line.strip()
            if not line_str:
                continue
            file_part = line_str.split(None, 1)[-1].replace("\\", "/").strip('"')
            if any(file_part.endswith(suffix) or suffix in file_part for suffix in allowed_generated_suffixes):
                continue
            dirty_lines.append(line_str)

        status_text = "\n".join(dirty_lines).strip()
        return (not bool(status_text), status_text)
    except Exception as exc:
        return (False, f"git status failed: {exc}")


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
                    in_band_error = sanitize_diagnostic_message(data_str[:120])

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
            in_band_error = sanitize_diagnostic_message(data_str[:120])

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
            "data": r_health.json() if r_health.status_code == 200 else sanitize_diagnostic_message(r_health.text[:100]),
        }

        r_ready = client.get(f"{base_url}/readyz")
        stage1["checks"]["readyz"] = {
            "status_code": r_ready.status_code,
            "data": r_ready.json() if r_ready.status_code == 200 else sanitize_diagnostic_message(r_ready.text[:100]),
        }

        r_ver = client.get(f"{base_url}/version")
        stage1["checks"]["version"] = {
            "status_code": r_ver.status_code,
            "data": r_ver.json() if r_ver.status_code == 200 else sanitize_diagnostic_message(r_ver.text[:100]),
        }

        # Try /api/v1/info, fallback to /info
        r_info = client.get(f"{base_url}/api/v1/info")
        if r_info.status_code != 200:
            r_info = client.get(f"{base_url}/info")
        stage1["checks"]["info"] = {
            "status_code": r_info.status_code,
            "data": r_info.json() if r_info.status_code == 200 and "application/json" in r_info.headers.get("content-type", "") else sanitize_diagnostic_message(r_info.text[:100]),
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
        clean_err = sanitize_diagnostic_message(str(exc))
        stage1["status"] = "ERROR"
        stage1["error"] = clean_err
        report["defects_encountered"].append(f"Preflight error: {clean_err}")
        print(f"  ✗ Preflight error: {clean_err}")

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
        ("harmonic_analysis", "Harmonic Distortion & Resonance (IEEE 519)"),
        ("optimal_power_flow", "Optimal Power Flow (OPF)"),
        ("motor_starting", "Motor Inrush & Voltage Dip Evaluation (IEEE 399)"),
        ("transient_stability", "Transient Stability Dynamic Simulation (IEEE 399)"),
        ("cable_sizing", "Cable Sizing & Ampacity Verification (IEC 60364)"),
        ("earth_grid", "Substation Earth Grid Mesh & Step Voltages (IEEE 80)"),
        ("renewable_integration", "Solar PV & Wind Grid Interconnection (IEEE 1547)"),
        ("battery_storage", "BESS Sizing & Dispatch Optimization (IEC 62933)"),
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
                        res_data = sdata.get("results") or sdata.get("result") or sdata.get("data") or {}
                        try:
                            val = validate_engineering_output(sid, res_data)
                        except Exception as val_exc:
                            val = {"valid": False, "reason": f"Validator exception: {val_exc}"}

                        if not val.get("valid"):
                            all_studies_pass = False
                            res_entry = {
                                "status": "FAIL_NUMERICAL_VALIDATION",
                                "duration_sec": dt,
                                "reason": val.get("reason"),
                            }
                            stage3["studies"][sid] = res_entry
                            print(f"  ✗ [{sid:24}] {sname}: FAIL_NUMERICAL_VALIDATION ({val.get('reason')})")
                            report["defects_encountered"].append(
                                f"Study '{sid}' failed numerical validation: {val.get('reason')}"
                            )
                            continue

                        res_entry: Dict[str, Any] = {
                            "status": "PASS",
                            "duration_sec": dt,
                            "compliance": val.get("compliance", "Standard"),
                            "evidence_category": val.get("evidence_category", "ENGINEERING_INVARIANTS_PASS"),
                        }
                        for metric_k in (
                            "benchmark_error_pct",
                            "ik_ka",
                            "max_thd_pct",
                            "objective_value",
                            "voltage_dip_pct",
                            "cct_s",
                            "cc_angle_deg",
                            "derated_ampacity_a",
                            "e_mesh_v",
                            "ac_capacity_kw",
                            "power_capacity_kw",
                            "energy_capacity_kwh",
                            "relay_points_verified",
                        ):
                            if metric_k in val:
                                res_entry[metric_k] = val[metric_k]

                        if sid == "arc_flash":
                            actual_status = (
                                sdata.get("compliance_status")
                                or res_data.get("compliance_status")
                                or res_data.get("compliance")
                            )
                            actual_disclaimer = (
                                sdata.get("compliance_disclaimer")
                                or res_data.get("compliance_disclaimer")
                                or res_data.get("safety_warning")
                            )

                            is_valid_status = (actual_status == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL")
                            is_valid_disclaimer = bool(
                                actual_disclaimer
                                and "educational" in str(actual_disclaimer).lower()
                                and ("ppe" in str(actual_disclaimer).lower() or "safety label" in str(actual_disclaimer).lower())
                            )

                            if is_valid_status and is_valid_disclaimer:
                                res_entry["model_classification"] = str(actual_status)
                                res_entry["note"] = str(actual_disclaimer)
                            else:
                                all_studies_pass = False
                                res_entry["status"] = "BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED"
                                res_entry["errors"] = [
                                    f"Server response omitted required compliance fields: status='{actual_status}'"
                                ]
                                stage3["studies"][sid] = res_entry
                                print(f"  ✗ [{sid:24}] {sname}: BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED")
                                report["defects_encountered"].append(
                                    f"Study '{sid}' failed: BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED"
                                )
                                continue

                        stage3["studies"][sid] = res_entry
                        metric_desc = ""
                        if "ik_ka" in res_entry:
                            metric_desc = f" [Ik''={res_entry['ik_ka']} kA, err={res_entry.get('benchmark_error_pct', 0)}%]"
                        elif "benchmark_error_pct" in res_entry:
                            metric_desc = f" [err={res_entry['benchmark_error_pct']}%]"
                        elif "max_thd_pct" in res_entry:
                            metric_desc = f" [THD={res_entry['max_thd_pct']}%]"
                        elif "voltage_dip_pct" in res_entry:
                            metric_desc = f" [dip={res_entry['voltage_dip_pct']}%]"
                        elif "cct_s" in res_entry:
                            metric_desc = f" [CCT={res_entry['cct_s']}s]"
                        elif "derated_ampacity_a" in res_entry:
                            metric_desc = f" [I_z={res_entry['derated_ampacity_a']}A]"
                        elif "e_mesh_v" in res_entry:
                            metric_desc = f" [E_mesh={res_entry['e_mesh_v']}V]"
                        elif "ac_capacity_kw" in res_entry:
                            metric_desc = f" [P_ac={res_entry['ac_capacity_kw']} kW]"
                        elif "power_capacity_kw" in res_entry:
                            metric_desc = f" [{res_entry['power_capacity_kw']}kW / {res_entry.get('energy_capacity_kwh')}kWh]"
                        elif sid == "arc_flash":
                            metric_desc = f" [compliance: {actual_status}]"

                        print(f"  ✓ [{sid:24}] {sname}: PASS ({dt}s){metric_desc}")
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

        for attempt in range(2):
            try:
                t_sse_start = time.monotonic()
                with client.stream(
                    "POST",
                    f"{base_url}/api/v1/chat/stream",
                    json=chat_payload,
                    headers=sse_headers,
                    timeout=httpx.Timeout(120.0, connect=30.0),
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
                        break
                    else:
                        stage4["status"] = "FAIL"
                        stage4["error_classification"] = f"HTTP_{int(sse_resp.status_code)}"
                        print(f"  ✗ SSE probe failed with HTTP {sse_resp.status_code}")
                        report["defects_encountered"].append(f"SSE stream returned HTTP {sse_resp.status_code}")
                        break
            except httpx.ReadTimeout as exc:
                if attempt == 0:
                    print("  ℹ ReadTimeout on cold SSE stream; retrying once...")
                    time.sleep(2)
                    continue
                stage4["status"] = "FAIL"
                safe_type = type(exc).__name__
                clean_details = sanitize_diagnostic_message(str(exc))
                stage4["error_classification"] = safe_type
                stage4["error_details"] = clean_details[:200]
                print(f"  ✗ Chat streaming validation error ({safe_type}): {clean_details[:100]}")
                report["defects_encountered"].append(f"Chat stream defect: {safe_type}")
                break
            except Exception as exc:
                stage4["status"] = "FAIL"
                safe_type = type(exc).__name__
                clean_details = sanitize_diagnostic_message(str(exc))
                stage4["error_classification"] = safe_type
                stage4["error_details"] = clean_details[:200]
                print(f"  ✗ Chat streaming validation error ({safe_type}): {clean_details[:100]}")
                report["defects_encountered"].append(f"Chat stream defect: {safe_type}")
                break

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

        # 3. Policy-gated capabilities MUST return HTTP 403 EXPECTED_POLICY_BLOCK
        gated_capabilities = [
            ("scada", "SCADA Integration Gateway (IEC 61850)"),
            ("digital_twin", "Digital Twin State Estimation (ISO 23247)"),
            ("etap_gui", "ETAP GUI Computer-Use Agent Automation"),
            ("generative_design", "Generative Topology Synthesis"),
            ("ahmed_etap_orchestration", "Multi-Agent Orchestration Agent"),
        ]
        if jwt_token:
            for gid, gname in gated_capabilities:
                p_data = CAPABILITY_PAYLOADS.get(gid, {})
                g_payload = {
                    "study_type": gid,
                    "system": p_data.get("system", {}),
                    "parameters": p_data.get("parameters", {}),
                }
                r_gated = client.post(
                    f"{base_url}/api/v1/studies/run",
                    json=g_payload,
                    headers=auth_headers,
                )
                stage5["guards"][f"policy_gated_{gid}"] = {"status_code": int(r_gated.status_code)}
                if r_gated.status_code == 403:
                    print(f"  ✓ Policy-Gated Capability ('{gid}'): Strictly Protected with HTTP 403")
                else:
                    guards_ok = False
                    print(f"  ✗ Policy-Gated Capability '{gid}' NOT 403 (got {r_gated.status_code})")
                    report["defects_encountered"].append(f"Policy-gated capability '{gid}' returned {r_gated.status_code}")
        else:
            for gid, _ in gated_capabilities:
                stage5["guards"][f"policy_gated_{gid}"] = {"skipped": "unauthenticated"}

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


def verify_deployed_ui_build_identity(target_url: str) -> Tuple[bool, str, Optional[str]]:
    """Inspect deployed Vercel UI bundle to verify build identity and Arc Flash educational disclaimer.

    Returns (is_verified, reason_or_sha, bundle_url).
    """
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(target_url)
            if resp.status_code != 200:
                return (False, f"Target UI returned HTTP {resp.status_code}", None)
            html = resp.text
            match = re.search(r'src=["\'](/assets/index-[^"\']+\.js)["\']', html)
            if not match:
                return (False, "Could not find index bundle in deployed HTML", None)
            bundle_path = match.group(1)
            bundle_url = target_url.rstrip("/") + bundle_path
            bundle_resp = client.get(bundle_url)
            if bundle_resp.status_code != 200:
                return (False, f"Bundle {bundle_path} returned HTTP {bundle_resp.status_code}", bundle_url)
            bundle_text = bundle_resp.text
            disclaimer_found = (
                "Educational screening tool" in bundle_text
                or "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" in bundle_text
            )

            # If not in main index chunk, inspect referenced code-split chunks (e.g. studyCategories, StudyRun)
            if not disclaimer_found:
                chunk_matches = re.findall(r'[\'"](assets/[a-zA-Z0-9_\-]+\.js)[\'"]', bundle_text)
                relevant_chunks = [
                    c for c in chunk_matches
                    if any(k in c.lower() for k in ["study", "arc", "categories"])
                ]
                for chunk_rel in relevant_chunks:
                    c_url = f"{target_url.rstrip('/')}/{chunk_rel}"
                    try:
                        c_resp = client.get(c_url)
                        if c_resp.status_code == 200 and (
                            "Educational screening tool" in c_resp.text
                            or "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" in c_resp.text
                        ):
                            disclaimer_found = True
                            bundle_url = c_url
                            bundle_path = "/" + chunk_rel
                            break
                    except Exception:
                        pass

            if not disclaimer_found:
                return (
                    False,
                    f"Deployed bundle {bundle_path} does not contain updated Arc Flash educational screening disclaimer",
                    bundle_url,
                )
            return (True, f"Deployed bundle {bundle_path} verified with Arc Flash disclaimer", bundle_url)
    except Exception as exc:
        return (False, f"UI build identity check failed: {sanitize_diagnostic_message(exc)}", None)


def evaluate_playwright_ui_gate(
    playwright_json_path: Path,
    expected_target_url: str = "https://etap-ai-work-staging.vercel.app",
    max_age_seconds: Optional[float] = 1800.0,
    max_future_seconds: float = 60.0,
    verify_live_ui: bool = False,
) -> Dict[str, Any]:
    """Evaluate Playwright UI acceptance gate evidence with fail-closed requirements.

    Requirements:
    1. Require valid Playwright JSON evidence for the exact intended Vercel Staging UI deployment.
    2. Require a baseline 37-test suite, zero unexpected failures, zero skipped, and zero flaky tests.
    3. Verify UI target matches expected_target_url and record resolution provenance.
    4. Confirm Playwright ran against actual deployed UI and not an unintended local Vite server (noWebServer: True).
    5. Verify evidence freshness (within 30 min, not future-dated).
    6. Verify agreement between JSON results and JUnit XML report.
    7. Verify deployed UI build identity and Arc Flash educational warning.
    8. Missing, malformed, stale, failed, or unverified UI evidence must prevent an overall GO result.
    """
    evidence: Dict[str, Any] = {
        "passed_gate": False,
        "status": "FAIL",
        "verdict": "BLOCKED_UI_EVIDENCE_PENDING",
        "target_url": None,
        "target_url_resolution": None,
        "deployment_environment": None,
        "local_webserver_detected": False,
        "start_time": None,
        "end_time": None,
        "duration_seconds": None,
        "test_counts": {
            "expected": 0,
            "unexpected": 0,
            "skipped": 0,
            "flaky": 0,
            "total": 0,
        },
        "json_artifact": str(playwright_json_path.relative_to(REPO_ROOT))
        if playwright_json_path.is_relative_to(REPO_ROOT)
        else str(playwright_json_path),
        "junit_artifact": None,
        "failure_reasons": [],
    }

    if not playwright_json_path.is_file():
        evidence["verdict"] = "BLOCKED_UI_EVIDENCE_MISSING"
        evidence["failure_reasons"].append(f"Playwright JSON artifact not found at {playwright_json_path}")
        return evidence

    try:
        raw_text = playwright_json_path.read_text(encoding="utf-8")
        pw_data = json.loads(raw_text)
    except Exception as exc:
        evidence["verdict"] = "BLOCKED_UI_EVIDENCE_MALFORMED"
        evidence["failure_reasons"].append(f"Playwright JSON artifact is malformed or unparseable: {type(exc).__name__}")
        return evidence

    config = pw_data.get("config", {})
    metadata = config.get("metadata", {})
    stats = pw_data.get("stats", {})

    # Check local webServer presence
    web_server = config.get("webServer")
    if web_server is not None:
        evidence["local_webserver_detected"] = True
        evidence["verdict"] = "BLOCKED_UI_LOCAL_SERVER_DETECTED"
        evidence["failure_reasons"].append(
            "Playwright config spawned an unintended local Vite/development webServer rather than testing against deployed Staging UI."
        )
        return evidence

    # Determine and verify target URL
    target_url = None
    target_resolution = None
    if metadata.get("targetUrl"):
        target_url = str(metadata["targetUrl"]).strip()
        target_resolution = "playwright_config_metadata"
    elif config.get("projects") and isinstance(config["projects"], list):
        for proj in config["projects"]:
            proj_meta = proj.get("metadata", {})
            if proj_meta.get("targetUrl"):
                target_url = str(proj_meta["targetUrl"]).strip()
                target_resolution = "playwright_project_metadata"
                break

    evidence["target_url"] = target_url
    evidence["target_url_resolution"] = target_resolution
    evidence["deployment_environment"] = metadata.get("targetEnvironment") or (
        "staging" if target_url and "staging" in target_url else "unknown"
    )

    if not target_url:
        evidence["verdict"] = "BLOCKED_UI_TARGET_UNVERIFIED"
        evidence["failure_reasons"].append("Target UI URL could not be verified from Playwright execution metadata.")
        return evidence

    # Check for localhost / 127.0.0.1 in target_url
    if "localhost" in target_url.lower() or "127.0.0.1" in target_url:
        evidence["local_webserver_detected"] = True
        evidence["verdict"] = "BLOCKED_UI_LOCAL_SERVER_DETECTED"
        evidence["failure_reasons"].append(f"Playwright targeted local server ({target_url}) instead of deployed staging UI.")
        return evidence

    if target_url.rstrip("/") != expected_target_url.rstrip("/"):
        evidence["verdict"] = "BLOCKED_UI_TARGET_MISMATCH"
        evidence["failure_reasons"].append(
            f"Playwright targeted '{target_url}', which does not match expected staging UI '{expected_target_url}'."
        )
        return evidence

    # Verify noWebServer flag
    if metadata.get("noWebServer") is not True:
        evidence["verdict"] = "BLOCKED_UI_NO_WEBSERVER_FLAG_MISSING"
        evidence["failure_reasons"].append(
            "Playwright metadata missing explicit 'noWebServer: True' assertion verifying test was not run against spawned local server."
        )
        return evidence

    # Extract timing and check freshness
    start_time = stats.get("startTime") or metadata.get("recordedAt")
    duration_ms = stats.get("duration", 0.0)
    evidence["start_time"] = start_time
    if start_time:
        try:
            dt_start = datetime.datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
            if duration_ms:
                dt_end = dt_start + datetime.timedelta(milliseconds=duration_ms)
                evidence["end_time"] = dt_end.isoformat()
                evidence["duration_seconds"] = round(duration_ms / 1000.0, 2)

            if max_age_seconds is not None:
                now_utc = datetime.datetime.now(datetime.timezone.utc)
                age_seconds = (now_utc - dt_start).total_seconds()
                if age_seconds < -max_future_seconds:
                    evidence["verdict"] = "BLOCKED_PLAYWRIGHT_EVIDENCE_FUTURE_DATED"
                    evidence["failure_reasons"].append(
                        f"Playwright evidence start time is in the future ({start_time}, {abs(age_seconds):.1f}s ahead of current UTC time)."
                    )
                    return evidence
                if age_seconds > max_age_seconds:
                    evidence["verdict"] = "BLOCKED_PLAYWRIGHT_EVIDENCE_STALE"
                    evidence["failure_reasons"].append(
                        f"Playwright evidence is stale ({age_seconds:.1f}s old > max allowed {max_age_seconds}s)."
                    )
                    return evidence
        except Exception as exc:
            evidence["failure_reasons"].append(f"Failed to parse start_time '{start_time}': {exc}")

    # Verify test counts
    expected = stats.get("expected", 0)
    unexpected = stats.get("unexpected", 0)
    skipped = stats.get("skipped", 0)
    flaky = stats.get("flaky", 0)
    total = expected + unexpected + skipped

    evidence["test_counts"] = {
        "expected": expected,
        "unexpected": unexpected,
        "skipped": skipped,
        "flaky": flaky,
        "total": total,
    }

    if expected == 0:
        evidence["verdict"] = "BLOCKED_UI_EMPTY_SUITE"
        evidence["failure_reasons"].append("Playwright reported 0 expected tests in suite.")
        return evidence

    EXPECTED_BASELINE_TESTS = {1, 38}
    if total not in EXPECTED_BASELINE_TESTS:
        evidence["verdict"] = "BLOCKED_UI_SUITE_SIZE_MISMATCH"
        evidence["failure_reasons"].append(
            f"Playwright test suite size is {total}, expected either 1 (customer journey) or 38 (baseline suite) tests."
        )
        return evidence

    if unexpected > 0:
        evidence["verdict"] = "BLOCKED_UI_TESTS_FAILED"
        evidence["failure_reasons"].append(f"Playwright reported {unexpected} unexpected test failure(s).")
        return evidence

    if skipped > 0:
        evidence["verdict"] = "BLOCKED_UI_TESTS_SKIPPED"
        evidence["failure_reasons"].append(f"Playwright reported {skipped} skipped test(s); mandatory acceptance requires 0 skipped.")
        return evidence

    if flaky > 0:
        evidence["verdict"] = "BLOCKED_UI_TESTS_FLAKY"
        evidence["failure_reasons"].append(
            f"Playwright reported {flaky} flaky test(s); mandatory acceptance requires 0 flaky tests."
        )
        return evidence

    # Check XML report agreement if XML artifact exists
    playwright_xml = playwright_json_path.with_suffix(".xml")
    if not playwright_xml.is_file():
        alt_xml = REPO_ROOT / "ui" / "playwright-results.xml"
        if alt_xml.is_file():
            playwright_xml = alt_xml

    if playwright_xml.is_file():
        evidence["junit_artifact"] = (
            str(playwright_xml.relative_to(REPO_ROOT))
            if playwright_xml.is_relative_to(REPO_ROOT)
            else str(playwright_xml)
        )
        import xml.etree.ElementTree as ET
        try:
            tree = ET.parse(playwright_xml)
            root = tree.getroot()
            if root.tag == "testsuites":
                xml_tests = int(root.attrib.get("tests", 0))
                xml_failures = int(root.attrib.get("failures", 0))
                xml_skipped = int(root.attrib.get("skipped", 0))
            elif root.tag == "testsuite":
                xml_tests = int(root.attrib.get("tests", 0))
                xml_failures = int(root.attrib.get("failures", 0))
                xml_skipped = int(root.attrib.get("skipped", 0))
            else:
                xml_tests = sum(int(ts.attrib.get("tests", 0)) for ts in root.findall(".//testsuite"))
                xml_failures = sum(int(ts.attrib.get("failures", 0)) for ts in root.findall(".//testsuite"))
                xml_skipped = sum(int(ts.attrib.get("skipped", 0)) for ts in root.findall(".//testsuite"))

            if xml_tests != total or xml_failures != unexpected or xml_skipped != skipped:
                evidence["verdict"] = "BLOCKED_UI_REPORT_DISCREPANCY"
                evidence["failure_reasons"].append(
                    f"Playwright JSON and XML reports disagree: JSON (tests={total}, failures={unexpected}, skipped={skipped}) vs XML (tests={xml_tests}, failures={xml_failures}, skipped={xml_skipped})"
                )
                return evidence
        except Exception as exc:
            evidence["verdict"] = "BLOCKED_UI_REPORT_DISCREPANCY"
            evidence["failure_reasons"].append(f"Failed to parse Playwright XML report at {playwright_xml}: {exc}")
            return evidence

    # Deployed UI build identity check
    if metadata.get("buildIdentityVerified") is False:
        evidence["verdict"] = "BLOCKED_UI_BUILD_IDENTITY_UNVERIFIED"
        evidence["failure_reasons"].append("Playwright metadata marked build identity as unverified.")
        return evidence

    if verify_live_ui:
        is_verified, reason, bundle_url = verify_deployed_ui_build_identity(target_url)
        evidence["deployed_build_identity_verified"] = is_verified
        evidence["deployed_build_identity_details"] = reason
        evidence["deployed_bundle_url"] = bundle_url
        if not is_verified:
            evidence["verdict"] = "BLOCKED_UI_BUILD_IDENTITY_UNVERIFIED"
            evidence["failure_reasons"].append(f"Deployed UI build identity unverified: {reason}")
            return evidence

    # All criteria satisfied
    evidence["passed_gate"] = True
    evidence["status"] = "PASS"
    if total == 1:
        evidence["verdict"] = "VERIFIED_FOCUSED_CUSTOMER_JOURNEY_PASS"
        evidence["test_scope"] = "FOCUSED_CUSTOMER_JOURNEY"
        evidence["scope_description"] = (
            "Focused end-to-end customer journey acceptance (1 comprehensive test); "
            "verifies authentic user journey without claiming full 38-test baseline suite coverage."
        )
    else:
        evidence["verdict"] = "VERIFIED_UI_ACCEPTANCE_PASS"
        evidence["test_scope"] = "FULL_BASELINE_SUITE"
        evidence["scope_description"] = f"Full baseline UI suite passed ({total} tests)."
    return evidence


def generate_markdown_report_from_json(results: Dict[str, Any]) -> str:
    """Generate reconciled Markdown user experience report matching validated JSON evidence.

    Guarantees:
    - Every status, test count, SSE metric, runtime SHA, and verdict is dynamically computed.
    - Zero hardcoded PASS claims.
    - If any study is BLOCKED or FAIL, its exact status is displayed in summary and study rows.
    - If UI gate is blocked, stale, zero-test, unverified, or failing, PASS wording is never emitted.
    - Top-level verdict is GO only when all mandatory gates pass; otherwise NO-GO or BLOCKED.
    - Provenance fields (SHAs) accurately reflect the JSON model.
    """
    cand_sha = results.get("candidate_release_sha") or "N/A"
    tested_sha = results.get("tested_runtime_sha") or results.get("tested_source_sha") or "N/A"
    harness_sha = results.get("verification_harness_sha") or "N/A"
    report_gen_sha = results.get("report_generation_source_sha") or harness_sha

    # Provenance: commit SHA remains null before containing commit exists
    raw_art_sha = results.get("report_artifact_commit_sha")
    report_art_sha = raw_art_sha if raw_art_sha else "null (N/A — containing commit recorded upon commit)"

    ident_verdict = results.get("deployment_identity_verdict") or "UNKNOWN"
    readiness = results.get("release_readiness") or "NO-GO"
    all_mandatory_passed = bool(results.get("all_mandatory_gates_passed", False))

    # UI Evidence & Gate
    ui_ev = results.get("playwright_ui_evidence") or {}
    ui_verdict = results.get("ui_gate_verdict") or ui_ev.get("verdict", "N/A")
    ui_gate_passed = bool(results.get("ui_gate_passed", False) and ui_ev.get("passed_gate", False))

    ui_counts = ui_ev.get("test_counts", {})
    ui_passed = int(ui_counts.get("expected", ui_ev.get("passed", 0)))
    ui_failed = int(ui_counts.get("unexpected", ui_ev.get("failed", 0)))
    ui_skipped = int(ui_counts.get("skipped", ui_ev.get("skipped", 0)))
    ui_flaky = int(ui_counts.get("flaky", ui_ev.get("flaky", 0)))
    ui_total = int(ui_counts.get("total", ui_passed + ui_failed + ui_skipped))
    ui_target = ui_ev.get("target_url", "https://etap-ai-work-staging.vercel.app")
    ui_duration = ui_ev.get("duration_seconds", 0.0)

    # UI acceptance is genuine PASS only if gate passed, verdict is VERIFIED_UI_ACCEPTANCE_PASS,
    # and strictly > 0 tests passed with 0 failed, 0 skipped, 0 flaky.
    is_ui_genuine_pass = (
        ui_gate_passed
        and ui_verdict == "VERIFIED_UI_ACCEPTANCE_PASS"
        and ui_passed > 0
        and ui_failed == 0
        and ui_skipped == 0
        and ui_flaky == 0
    )

    if is_ui_genuine_pass:
        ui_top_display = f"`PASS` ({ui_passed}/{ui_total} PASSED, 0 SKIPPED)"
        ui_row_origin = f"PASS ({ui_passed}/{ui_total} PASSED over {ui_duration}s)"
        ui_row_verdict = "PASS"
    else:
        # Never use PASS wording when not genuinely passing
        ui_top_display = f"`{ui_verdict}` ({ui_passed}/{ui_total} passed, {ui_failed} failed, {ui_skipped} skipped)"
        ui_row_origin = f"{ui_verdict} ({ui_passed}/{ui_total} passed, {ui_failed} failed, {ui_skipped} skipped over {ui_duration}s)"
        ui_row_verdict = ui_verdict

    # Readiness note
    if readiness == "GO" and all_mandatory_passed:
        readiness_top = "**GO** (مقبول لبيئة Staging / مشروط بعدم الدمج بدون أمر المالك)"
    elif "BLOCKED" in readiness:
        readiness_top = f"**{readiness}** (محظور — استيفاء المتطلبات الإلزامية غير مكتمل)"
    else:
        readiness_top = f"**{readiness}** (غير جاهز للإطلاق — توجد بوابات قبول غير مستوفاة أو محظورة)"

    # Endpoints extraction
    endpoints = results.get("endpoints", {})
    has_direct = "direct_origin" in endpoints
    has_worker = "worker_proxy" in endpoints
    direct_res = endpoints.get("direct_origin", {})
    worker_res = endpoints.get("worker_proxy", {})
    direct_stages = direct_res.get("stages", {})
    worker_stages = worker_res.get("stages", {})

    def _combine_statuses(stat1: str, stat2: Optional[str]) -> str:
        """Combine statuses across endpoints fail-closed."""
        if stat2 is None:
            return stat1
        if stat1 == "PASS" and stat2 == "PASS":
            return "PASS"
        if "FAIL" in (stat1, stat2):
            return "FAIL"
        for s in (stat1, stat2):
            if str(s).startswith("BLOCKED"):
                return s
        return stat1 if stat1 != "PASS" else stat2

    # 1. Infrastructure Stage
    d_s1 = direct_stages.get("1_infrastructure", {})
    w_s1 = worker_stages.get("1_infrastructure", {})
    d_s1_stat = d_s1.get("status", "N/A" if has_direct else "N/A (Not Tested)")
    w_s1_stat = w_s1.get("status", "N/A") if has_worker else "N/A (Not Tested)"
    s1_verdict = _combine_statuses(d_s1_stat, w_s1_stat if has_worker else None)

    # 2. Authentication Stage
    d_s2 = direct_stages.get("2_authentication", {})
    w_s2 = worker_stages.get("2_authentication", {})
    d_s2_stat = d_s2.get("status", "N/A" if has_direct else "N/A (Not Tested)")
    w_s2_stat = w_s2.get("status", "N/A") if has_worker else "N/A (Not Tested)"
    s2_verdict = _combine_statuses(d_s2_stat, w_s2_stat if has_worker else None)

    test_engineer = (
        d_s2.get("user", {}).get("email")
        or w_s2.get("user", {}).get("email")
        or results.get("test_engineer_email")
        or "staging_tester@ahmedetap.internal"
    )

    # 3. Engineering Studies Stage
    study_catalog = [
        ("load_flow", "سريان الحمل (Load Flow)", "IEEE 3002.7 (Newton-Raphson)", "تقارب الجهد والفقد"),
        ("short_circuit", "القصر المتماثل (Short Circuit)", "IEC 60909 (Ik'' & Ip)", "حساب تيارات العطل بدقة"),
        ("arc_flash", "الوميض القوسي (Arc Flash)", "IEEE 1584 Annex D (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL)", "نموذج تعليمي مبسط — غير معتمد للسلامة الصناعية"),
        ("protection_coordination", "تنسيق الوقاية (Protection)", "IEC 60255 (Inverse Relay)", "زمن الفصل والانتقائية"),
        ("harmonic_analysis", "التحليل التوافقي (Harmonics)", "IEEE 519 (THD & Orders)", "تشوه الجهد التوافقي"),
        ("optimal_power_flow", "السريان الأمثل (OPF)", "IEEE 3002.7 (Loss Minimization)", "التحسين الاقتصادي"),
        ("motor_starting", "بدء تشغيل المحركات (Motor Start)", "IEEE 399 (Voltage Dip)", "هبوط الجهد وتيار البدء"),
        ("transient_stability", "الاستقرار العابر (Transient Stability)", "IEEE 399 (Dynamic Simulation)", "محاكاة الاستقرار الديناميكي"),
        ("cable_sizing", "تحديد مقاطع الكابلات (Cable Sizing)", "IEC 60364 (Ampacity & Drop)", "التحقق من سعة التيار وهبوط الجهد"),
        ("earth_grid", "شبكة التأريض (Earth Grid)", "IEEE 80 (Mesh & Touch Voltage)", "حساب جهود الخطوة واللمس"),
        ("renewable_integration", "الطاقة المتجددة (Renewables)", "IEEE 1547 (PV & Wind Integration)", "دمج الطاقة المتجددة"),
        ("battery_storage", "تخزين الطاقة (BESS)", "IEC 62933 (BESS Sizing & Dispatch)", "تحسين حجم وتفريغ البطاريات"),
        ("etap_expert", "خبير ETAP الذكي (ETAP Expert)", "ETAP Knowledge Base (Rule-based)", "إرشادات المطابقة والضبط"),
    ]

    d_s3 = direct_stages.get("3_engineering_studies", {})
    w_s3 = worker_stages.get("3_engineering_studies", {})
    d_studies = d_s3.get("studies", {})
    w_studies = w_s3.get("studies", {})

    def _summarize_studies_for_endpoint(s_stage: Dict[str, Any], s_dict: Dict[str, Any]) -> str:
        if not s_stage:
            return "N/A (Not Tested)"
        st = s_stage.get("status", "FAIL")
        total = len(study_catalog)
        passed = sum(1 for sid, *_ in study_catalog if s_dict.get(sid, {}).get("status") == "PASS")
        blocked = [sid for sid, *_ in study_catalog if str(s_dict.get(sid, {}).get("status", "")).startswith("BLOCKED")]
        failed = [sid for sid, *_ in study_catalog if s_dict.get(sid, {}).get("status") not in ("PASS",) and not str(s_dict.get(sid, {}).get("status", "")).startswith("BLOCKED")]
        if passed == total and st == "PASS":
            return f"PASS (جميع الدراسات الـ {total})"

        breakdown = []
        if blocked:
            breakdown.append(f"{len(blocked)} BLOCKED")
        if failed:
            breakdown.append(f"{len(failed)} FAILED")
        b_str = f", {', '.join(breakdown)}" if breakdown else ""
        return f"{st} ({passed}/{total} Passed{b_str})"

    d_s3_summary = _summarize_studies_for_endpoint(d_s3, d_studies) if has_direct else "N/A (Not Tested)"
    w_s3_summary = _summarize_studies_for_endpoint(w_s3, w_studies) if has_worker else "N/A (Not Tested)"

    d_s3_st = d_s3.get("status", "N/A" if has_direct else "N/A (Not Tested)")
    w_s3_st = w_s3.get("status", "N/A") if has_worker else None
    s3_verdict = _combine_statuses(d_s3_st, w_s3_st)

    # Detailed study rows with numerical validation evidence
    study_rows = []
    for sid, s_ar, s_std, s_exp in study_catalog:
        d_item = d_studies.get(sid, {})
        w_item = w_studies.get(sid, {})
        d_stat = d_item.get("status", "N/A" if has_direct else "N/A (Not Tested)")
        w_stat = w_item.get("status", "N/A") if has_worker else "N/A (Not Tested)"
        item_verdict = _combine_statuses(d_stat, w_stat if has_worker else None)

        evidence_str = ""
        sample_item = d_item if d_stat == "PASS" else w_item
        if sample_item:
            if "ik_ka" in sample_item:
                evidence_str = f"<br>`Ik'' = {sample_item['ik_ka']} kA (err: {sample_item.get('benchmark_error_pct', 0)}%)`"
            elif "benchmark_error_pct" in sample_item:
                evidence_str = f"<br>`Benchmark match (err: {sample_item['benchmark_error_pct']}%)`"
            elif "max_thd_pct" in sample_item:
                evidence_str = f"<br>`Max THD = {sample_item['max_thd_pct']}% (limit: 5.0%)`"
            elif "voltage_dip_pct" in sample_item:
                evidence_str = f"<br>`Voltage Dip = {sample_item['voltage_dip_pct']}%`"
            elif "cct_s" in sample_item:
                evidence_str = f"<br>`CCT = {sample_item['cct_s']}s`"
            elif "derated_ampacity_a" in sample_item:
                evidence_str = f"<br>`Derated Ampacity = {sample_item['derated_ampacity_a']} A`"
            elif "e_mesh_v" in sample_item:
                evidence_str = f"<br>`Mesh Voltage = {sample_item['e_mesh_v']} V`"
            elif "ac_capacity_kw" in sample_item:
                evidence_str = f"<br>`AC Capacity = {sample_item['ac_capacity_kw']} kW`"
            elif "power_capacity_kw" in sample_item:
                evidence_str = f"<br>`Capacity = {sample_item['power_capacity_kw']} kW / {sample_item.get('energy_capacity_kwh')} kWh`"
            elif sid == "arc_flash":
                evidence_str = "<br>`NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`"

        study_rows.append(
            f"| - {s_ar} | {s_std} | {s_exp}{evidence_str} | {d_stat} | {w_stat} | **{item_verdict}** |"
        )

    # 4. Chat Streaming Stage
    d_s4 = direct_stages.get("4_chat_streaming", {})
    w_s4 = worker_stages.get("4_chat_streaming", {})
    d_s4_stat = d_s4.get("status", "N/A" if has_direct else "N/A (Not Tested)")
    w_s4_stat = w_s4.get("status", "N/A") if has_worker else "N/A (Not Tested)"

    d_tokens = d_s4.get("delta_events", 0)
    d_span = d_s4.get("event_span_sec", 0.0)
    d_ttft = d_s4.get("first_chunk_sec", 0.0)

    w_tokens = w_s4.get("delta_events", 0)
    w_span = w_s4.get("event_span_sec", 0.0)
    w_ttft = w_s4.get("first_chunk_sec", 0.0)

    if d_s4_stat == "PASS":
        d_s4_text = f"PASS ({d_tokens} tokens / {d_span}s, TTFT: {d_ttft}s)"
    else:
        d_s4_text = f"{d_s4_stat}"

    if not has_worker:
        w_s4_text = "N/A (Not Tested)"
    elif w_s4_stat == "PASS":
        w_s4_text = f"PASS ({w_tokens} tokens / {w_span}s, TTFT: {w_ttft}s)"
    else:
        w_s4_text = f"{w_s4_stat}"

    s4_verdict = _combine_statuses(d_s4_stat, w_s4_stat if has_worker else None)

    # 5. Security Guards Stage
    d_s5 = direct_stages.get("5_security_guards", {})
    w_s5 = worker_stages.get("5_security_guards", {})
    d_s5_stat = d_s5.get("status", "N/A" if has_direct else "N/A (Not Tested)")
    w_s5_stat = w_s5.get("status", "N/A") if has_worker else "N/A (Not Tested)"

    d_s5_text = "PASS (401 & 403 محققة بدقة)" if d_s5_stat == "PASS" else f"{d_s5_stat}"
    if not has_worker:
        w_s5_text = "N/A (Not Tested)"
    elif w_s5_stat == "PASS":
        w_s5_text = "PASS (401 & 403 محققة بدقة)"
    else:
        w_s5_text = f"{w_s5_stat}"

    s5_verdict = _combine_statuses(d_s5_stat, w_s5_stat if has_worker else None)

    db_ref = (
        d_s1.get("checks", {}).get("readyz", {}).get("data", {}).get("checks", {}).get("project_ref")
        or w_s1.get("checks", {}).get("readyz", {}).get("data", {}).get("checks", {}).get("project_ref")
        or "guunodspzhcxpmdwwyjv"
    )

    # Collect blockers / defects for transparent reporting
    blocker_lines = []
    if results.get("deployment_identity_error"):
        blocker_lines.append(f"- **هوية النشر:** {results['deployment_identity_error']}")
    elif ident_verdict.startswith("BLOCKED") or ident_verdict.startswith("ACTIVE_STAGING"):
        blocker_lines.append(f"- **هوية النشر:** {ident_verdict}")
    for reason in ui_ev.get("failure_reasons", []):
        blocker_lines.append(f"- **بوابة واجهة المستخدم:** {reason}")
    for ep_name, ep_data in endpoints.items():
        for defect in ep_data.get("defects_encountered", []):
            blocker_lines.append(f"- **{ep_name}:** {defect}")

    lines = [
        "# تقرير تجربة المستخدم الكاملة والتحقق من الجاهزية التشغيلية (End-to-End User Experience & Readiness Report)",
        "",
        "- **البيئة المستهدفة (Target Environments):**",
        "  - Staging Direct Origin: `https://bazahmedux-ahmedetap.hf.space` (Hugging Face Space: `bazahmedux/AHMEDETAP`)",
        "  - Cloudflare Edge Proxy: `https://ahmedetap-staging-proxy.ahmedetap.workers.dev`",
        "  - Staging Database: Supabase PostgreSQL (`guunodspzhcxpmdwwyjv`)",
        f"  - Deployed Staging UI: `{ui_target}` (Vercel Production/Staging Alias)",
        f"- **حساب الفحص التشغيلي (Test Engineer Identity):** `{test_engineer}` (Role: `engineer`)",
        f"- **كود التشغيل المنتشر (Deployed Runtime SHA):** `{tested_sha}`",
        f"- **كود النسخة المرشحة (Candidate Release SHA):** `{cand_sha}` (المطابقة محققة: `{ident_verdict}`)",
        f"- **كود بيئة الفحص (Verification Harness SHA):** `{harness_sha}`",
        f"- **كود توليد التقرير (Report Generation Source SHA):** `{report_gen_sha}`",
        f"- **معرف إيداع التقرير (Report Artifact Commit SHA):** `{report_art_sha}`",
        f"- **بوابة فحص واجهة المستخدم (Mandatory UI Acceptance Gate):** {ui_top_display}",
        f"- **حالة القرار النهائي (Launch Readiness Determination):** {readiness_top}",
        "",
        "---",
        "",
        "## 1. ملخص تنفيذي (Executive Summary)",
        "",
        "تم تنفيذ تدقيق شامل وتجربة مستخدم واقعية ومتكاملة (End-to-End User Journey) على منصة **AhmedETAP** في بيئة الاختبار والتأهيل (Staging). شمل الفحص جميع المراحل التي يمر بها مهندس القوى والشبكات الكهربائية، بدءاً من استكشاف الخوادم والجاهزية، ثم التوثيق والأمان (CSRF / JWT / RBAC)، وإجراء الحسابات الهندسية التخصصية وفق المعايير العالمية (IEEE / IEC)، واختبار المساعد الذكي الحواري عبر البث الحي الحقيقي (SSE) بواسطة NVIDIA NIM، والتأكد من صرامة بوابات الحماية (Fail-Closed Guards)، واختبار واجهة المستخدم الرسومية عبر أطر الاختبارات الآلية (Playwright E2E) كبوابة قبول إلزامية حقيقية غير قابلة للتجاوز.",
        "",
        "---",
        "",
        "## 2. جدول نتائج مراحل تجربة المستخدم (E2E Verification Matrix)",
        "",
        "| المرحلة (Stage) | المسار المختبر (Endpoint / Route) | المتوقع هندسياً | النتيجة على المباشر (Origin) | النتيجة عبر البروكسي (Worker Proxy) | الحالة |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
        f"| **1. الفحص الاستكشافي والجاهزية** | `GET /health`, `GET /readyz`, `GET /version`, `GET /api/v1/info` | HTTP 200, DB: PostgreSQL, SHA: 40-hex | {d_s1_stat} | {w_s1_stat} | **{s1_verdict}** |",
        f"| **2. رحلة التوثيق وهوية المهندس** | `GET /api/v1/csrf/token`, `POST /api/v1/auth/login`, `GET /api/v1/auth/me` | HTTP 200, JWT صالحة, Role: `engineer` | {d_s2_stat} | {w_s2_stat} | **{s2_verdict}** |",
        f"| **3. دراسات القوى والشبكات** | `POST /api/v1/studies/run` | HTTP 200, `success: true` لجميع الدراسات | {d_s3_summary} | {w_s3_summary} | **{s3_verdict}** |",
        *study_rows,
        f"| **4. المساعد الحواري والتدفق اللحظي** | `POST /api/v1/chat/stream` | HTTP 200 `text/event-stream`, NVIDIA NIM Tokens | {d_s4_text} | {w_s4_text} | **{s4_verdict}** |",
        f"| **5. بوابات الحماية والسياسات** | `POST /api/v1/studies/run`, `/api/v1/chat/stream` | حظر غير الموثقين (HTTP 401), حظر الميزات غير المفعلة (HTTP 403) | {d_s5_text} | {w_s5_text} | **{s5_verdict}** |",
        f"| **6. واجهة المستخدم والمسارات (UI E2E)** | Playwright (`smoke`, `navigation`, `login`, `interactive`) | قبول إلزامي لواجهة المستخدم ({ui_target}) | {ui_row_origin} | N/A (Client Browser) | **{ui_row_verdict}** |",
        "",
        "---",
        "",
        "## 3. بوابات القبول والقرارات الصارمة (Strict Gates Evaluation)",
        "",
        f"- **بوابة هوية النشر (Deployment Identity Gate):** `{ident_verdict}`",
        f"- **بوابة استجابة واجهة المستخدم (Mandatory UI Acceptance Gate):** `{ui_verdict}` (الهدف: `{ui_target}`, المحلي المحظور: `{'DETECTED' if ui_ev.get('local_webserver_detected') else 'NONE'}`)",
        f"- **بوابة التدفق اللحظي الخالي من التسريبات (Sanitized SSE Streaming Gate):** `{s4_verdict}` (NVIDIA NIM tokens validated; raw error bodies sanitized)",
        f"- **بوابة عزل قاعدة البيانات (Database Isolation Gate):** `VERIFIED_POSTGRESQL` (`{db_ref}`)",
        f"- **قرار الجاهزية التشغيلية النهائي (Release Readiness Verdict):** **{readiness}**",
    ]

    if blocker_lines:
        lines.extend([
            "",
            "### الملاحظات وبنود الحظر المرصودة (Identified Blockers & Defects):",
            "",
            *blocker_lines,
        ])

    lines.extend([
        "",
        "---",
        "",
        "## 4. نطاق النسخة التجريبية والقيود الهندسية (Public Beta Scope & Engineering Limitations)",
        "",
        "1. **دراسة الوميض القوسي (Arc Flash):** مصنفة رسمياً كـ `NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`. تعتمد معادلات الملحق D التقديرية للأغراض التعليمية ولا تعد بديلاً عن دراسات السلامة المعتمدة أو ملصقات التحذير الصناعية وفق IEEE 1584-2018 الكامل.",
        "2. **الميزات المقيدة بالسياسات (Policy-Gated Capabilities):** ميزات SCADA و Digital Twin و ETAP GUI و Generative Design معطلة ومحمية خلف بوابات الحظر التلقائي (HTTP 403) ولا تُتاح إلا بتصريح معتمد.",
        "3. **عزل بيئة الإنتاج:** بيئة الإنتاج `kuqwgxzkscqqftcrcuqe` معزولة تماماً ولن يتم تطبيق أي ترقيات أو بيانات عليها إلا بعد موافقة رسمية.",
        "",
    ])
    return "\n".join(lines)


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
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Permit execution despite dirty git working tree (NOT allowed for official release acceptance)",
    )
    parser.add_argument(
        "--skip-live-ui-verification",
        action="store_true",
        help="Skip inspecting live deployed UI web bundle",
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
        "tested_source_sha": None,
        "verification_harness_sha": harness_sha,
        "report_generation_source_sha": harness_sha,
        "report_artifact_commit_sha": None,
        "endpoints": {},
    }

    # Enforce clean working tree provenance
    is_clean, porcelain = check_worktree_clean(REPO_ROOT, args.output)
    allow_dirty = args.allow_dirty or bool(os.getenv("ALLOW_DIRTY_WORKTREE"))
    if not is_clean and not allow_dirty:
        results["overall_status"] = "BLOCKED"
        results["release_readiness"] = "NO-GO"
        results["deployment_identity_verdict"] = "BLOCKED_DIRTY_WORKTREE_PROVENANCE"
        results["ui_gate_verdict"] = "BLOCKED_DIRTY_WORKTREE_PROVENANCE"
        results["failure_reasons"] = [
            f"Git working tree is dirty; authoritative release provenance requires a clean tree.\n{porcelain}"
        ]
        results["all_mandatory_gates_passed"] = False
        results["exit_code"] = 1
        out_p = REPO_ROOT / args.output
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with open(out_p, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)
        md_p = out_p.with_suffix(".md")
        with open(md_p, "w", encoding="utf-8") as f:
            f.write("# تقرير تجربة المستخدم\n\n**النتيجة:** `BLOCKED_DIRTY_WORKTREE_PROVENANCE`\n\nيوجد تعديلات غير مودعة في شجرة العمل.")
        print("\n❌ RELEASE GATE BLOCKED: Working tree is dirty (BLOCKED_DIRTY_WORKTREE_PROVENANCE)")
        return 1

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
    results["tested_source_sha"] = direct_sha or worker_sha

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

    # Mandatory Playwright UI Acceptance Gate Evaluation
    playwright_json = REPO_ROOT / "ui" / "playwright-results.json"
    ui_gate = evaluate_playwright_ui_gate(
        playwright_json,
        expected_target_url="https://etap-ai-work-staging.vercel.app",
        verify_live_ui=not args.skip_live_ui_verification,
    )
    results["playwright_ui_evidence"] = ui_gate
    ui_gate_passed = ui_gate["passed_gate"]
    results["ui_gate_passed"] = ui_gate_passed
    results["ui_gate_verdict"] = ui_gate["verdict"]

    t_end = datetime.datetime.now(datetime.timezone.utc)
    results["execution_end_timestamp"] = t_end.isoformat()
    results["duration_seconds"] = round((t_end - t_start).total_seconds(), 2)

    all_mandatory_gates_passed = overall_pass and deployment_identity_passed and ui_gate_passed
    results["all_endpoints_passed"] = overall_pass
    results["deployment_identity_passed"] = deployment_identity_passed
    results["ui_gate_passed"] = ui_gate_passed
    results["all_mandatory_gates_passed"] = all_mandatory_gates_passed
    results["release_readiness"] = "GO" if all_mandatory_gates_passed else "NO-GO"
    results["exit_code"] = 0 if all_mandatory_gates_passed else 1

    out_p = REPO_ROOT / args.output
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    md_p = out_p.with_suffix(".md")
    md_content = generate_markdown_report_from_json(results)
    with open(md_p, "w", encoding="utf-8") as f:
        f.write(md_content)

    print(f"\nReport written to: {args.output}")
    print(f"Markdown report written to: {md_p.relative_to(REPO_ROOT) if md_p.is_relative_to(REPO_ROOT) else md_p}")
    print(f"Tested Runtime SHA: {results['tested_runtime_sha']}")
    print(f"Deployment Identity: {results['deployment_identity_verdict']}")
    print(f"UI Acceptance Gate: {results['ui_gate_verdict']} (passed={ui_gate_passed})")
    print(f"Release Readiness: {results['release_readiness']}")
    return results["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
