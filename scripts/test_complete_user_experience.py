#!/usr/bin/env python3
"""
scripts/test_complete_user_experience.py — Full End-to-End User Experience Verification Suite.

Performs an exhaustive, real-world user journey across the AhmedETAP platform on Staging:
1. Public Health & Identity Discovery (/health, /healthz, /readyz, /version, /api/v1/info)
2. Authentication Journey (CSRF acquisition, Login, JWT session, /api/v1/auth/me profile verification)
3. Power System Study Journey (Load Flow, Short Circuit, Arc Flash, Protection, Motor Starting, Harmonic, OPF, ETAP Expert)
4. Conversational Chat Copilot Journey (Real-time SSE token delivery via NVIDIA NIM)
5. Security Policy Enforcement Journey (HTTP 401 unauth checks, HTTP 403 policy gate verification)

Outputs comprehensive forensic JSON report and human-readable audit summary.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict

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
DEFAULT_PASS = "StagingAcceptance2026!"


def run_user_experience_audit(
    base_url: str,
    email: str = DEFAULT_USER,
    password: str = DEFAULT_PASS,
    llm_provider: str = "nvidia",
) -> Dict[str, Any]:
    print(f"\n{'='*80}")
    print(f"🚀 INITIATING COMPLETE USER EXPERIENCE (E2E) ON: {base_url}")
    print(f"{'='*80}\n")

    client = httpx.Client(timeout=45.0, follow_redirects=True)
    report: Dict[str, Any] = {
        "target_url": base_url,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "stages": {},
        "defects_encountered": [],
        "overall_status": "PENDING",
    }

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 1: Discovery & Infrastructure Preflight
    # ─────────────────────────────────────────────────────────────────────────
    print("[STAGE 1/5] Infrastructure Discovery & Health Preflight...")
    stage1: Dict[str, Any] = {"name": "infrastructure_discovery", "status": "FAIL", "checks": {}}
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
        ver_ok = r_ver.status_code == 200 and "commit_sha" in r_ver.json()

        if health_ok and ready_ok and ver_ok:
            stage1["status"] = "PASS"
            print("  ✓ Core Health & Readiness: PASS")
            print(f"  ✓ Deployed SHA: {r_ver.json().get('commit_sha')[:10]}")
            print(f"  ✓ Database: {r_ready.json().get('checks', {}).get('db')}")
        else:
            stage1["status"] = "FAIL"
            report["defects_encountered"].append("Preflight endpoints returned degraded status")
    except Exception as exc:
        stage1["status"] = "ERROR"
        stage1["error"] = str(exc)
        report["defects_encountered"].append(f"Preflight error: {exc}")
        print(f"  ✗ Preflight error: {exc}")

    report["stages"]["1_infrastructure"] = stage1

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 2: Authentication Journey (CSRF -> Login -> Profile /me)
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 2/5] Authentication & Identity Journey...")
    stage2: Dict[str, Any] = {"name": "authentication", "status": "FAIL", "user": {}}
    jwt_token = ""
    csrf_token = ""

    try:
        # 1. Obtain CSRF Token
        r_csrf = client.get(f"{base_url}/api/v1/csrf/token")
        if r_csrf.status_code == 200:
            csrf_data = r_csrf.json()
            csrf_token = csrf_data.get("token") or csrf_data.get("csrf_token") or ""
            print(f"  ✓ CSRF Token obtained: {csrf_token[:12]}...")
        else:
            print(f"  ✗ CSRF Token acquisition returned HTTP {r_csrf.status_code}")
            report["defects_encountered"].append(f"CSRF acquisition failed: HTTP {r_csrf.status_code}")

        # 2. Login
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
            print(f"  ✓ User logged in successfully (JWT length: {len(jwt_token)} chars)")
        else:
            print(f"  ✗ Login rejected: HTTP {r_login.status_code} {r_login.text}")
            report["defects_encountered"].append(f"Login rejected: HTTP {r_login.status_code}")

        # 3. Fetch authenticated profile
        if jwt_token:
            r_me = client.get(
                f"{base_url}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {jwt_token}"},
            )
            if r_me.status_code == 200:
                user_prof = r_me.json()
                stage2["user"] = user_prof
                print(f"  ✓ Authenticated Profile (/me): {user_prof.get('email')} (Role: {user_prof.get('role')})")
                if user_prof.get("role") in ("engineer", "admin", "service_principal"):
                    stage2["status"] = "PASS"
                else:
                    report["defects_encountered"].append(f"User role '{user_prof.get('role')}' has insufficient privileges for studies")
            else:
                print(f"  ✗ /me profile fetch failed: HTTP {r_me.status_code}")
                report["defects_encountered"].append(f"/me returned HTTP {r_me.status_code}")
    except Exception as exc:
        stage2["status"] = "ERROR"
        stage2["error"] = str(exc)
        report["defects_encountered"].append(f"Authentication exception: {exc}")
        print(f"  ✗ Auth error: {exc}")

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
        ("arc_flash", "Parametric Arc Flash Hazard Assessment (IEEE 1584)"),
        ("protection_coordination", "Relay Operating Time & Selectivity (IEC 60255)"),
        ("motor_starting", "Motor Inrush & Voltage Dip Evaluation (IEEE 399)"),
        ("harmonic_analysis", "Harmonic Distortion & Resonance (IEEE 519)"),
        ("optimal_power_flow", "Optimal Power Flow (OPF)"),
        ("etap_expert", "ETAP Expert Knowledge Base Analysis"),
    ]

    all_studies_pass = True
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
                    stage3["studies"][sid] = {"status": "PASS", "duration_sec": dt, "data_summary": "verified"}
                    print(f"  ✓ [{sid:24}] {sname}: PASS ({dt}s)")
                else:
                    all_studies_pass = False
                    stage3["studies"][sid] = {"status": "FAIL", "duration_sec": dt, "errors": sdata.get("errors")}
                    print(f"  ✗ [{sid:24}] {sname}: Study returned success=False")
                    report["defects_encountered"].append(f"Study '{sid}' failed: {sdata.get('errors')}")
            else:
                all_studies_pass = False
                stage3["studies"][sid] = {"status": "FAIL", "http_status": r_study.status_code, "text": r_study.text[:120]}
                print(f"  ✗ [{sid:24}] {sname}: HTTP {r_study.status_code}")
                report["defects_encountered"].append(f"Study '{sid}' HTTP {r_study.status_code}: {r_study.text[:120]}")
        except Exception as exc:
            all_studies_pass = False
            stage3["studies"][sid] = {"status": "ERROR", "error": str(exc)}
            print(f"  ✗ [{sid:24}] {sname}: Exception {exc}")
            report["defects_encountered"].append(f"Study '{sid}' exception: {exc}")

    stage3["status"] = "PASS" if all_studies_pass else "FAIL"
    report["stages"]["3_engineering_studies"] = stage3

    # ─────────────────────────────────────────────────────────────────────────
    # STAGE 4: Conversational Chat Copilot Journey (Real-time SSE Streaming)
    # ─────────────────────────────────────────────────────────────────────────
    print("\n[STAGE 4/5] Conversational Copilot & Real-Time SSE Token Stream Journey...")
    stage4: Dict[str, Any] = {"name": "chat_streaming", "status": "FAIL"}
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

        t_sse_start = time.time()
        chunk_count = 0
        arrival_offsets = []
        token_preview = []

        with client.stream(
            "POST",
            f"{base_url}/api/v1/chat/stream",
            json=chat_payload,
            headers=sse_headers,
            timeout=60.0,
        ) as sse_resp:
            stage4["http_status"] = sse_resp.status_code
            stage4["content_type"] = sse_resp.headers.get("content-type", "")

            if sse_resp.status_code == 200 and "text/event-stream" in stage4["content_type"]:
                for line in sse_resp.iter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        raw_data = line[5:].strip()
                        if raw_data == "[DONE]":
                            break
                        try:
                            evt = json.loads(raw_data)
                            delta = evt.get("delta") or evt.get("content") or evt.get("text") or ""
                            if delta:
                                chunk_count += 1
                                offset = round(time.time() - t_sse_start, 3)
                                arrival_offsets.append(offset)
                                if len(token_preview) < 5:
                                    token_preview.append(delta)
                        except Exception:
                            chunk_count += 1
                            arrival_offsets.append(round(time.time() - t_sse_start, 3))

            t_sse_end = time.time()
            sse_duration = round(t_sse_end - t_sse_start, 3)
            stage4["chunks"] = chunk_count
            stage4["duration_sec"] = sse_duration
            stage4["first_chunk_sec"] = arrival_offsets[0] if arrival_offsets else None
            stage4["token_preview"] = token_preview

            if chunk_count >= 10 and sse_duration >= 0.5:
                stage4["status"] = "PASS"
                print(f"  ✓ Live SSE Streaming Verified: {chunk_count} tokens streamed in {sse_duration}s")
                print(f"  ✓ First token latency (TTFT): {arrival_offsets[0]}s")
            else:
                stage4["status"] = "FAIL"
                print(f"  ✗ Insufficient streaming packets ({chunk_count} chunks in {sse_duration}s)")
                report["defects_encountered"].append(f"Chat stream produced only {chunk_count} chunks")
    except Exception as exc:
        stage4["status"] = "ERROR"
        stage4["error"] = str(exc)
        print(f"  ✗ Chat streaming error: {exc}")
        report["defects_encountered"].append(f"Chat stream exception: {exc}")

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
        stage5["guards"]["unauth_study"] = {"status_code": r_unauth_study.status_code}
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
        stage5["guards"]["unauth_chat"] = {"status_code": r_unauth_chat.status_code}
        if r_unauth_chat.status_code == 401:
            print("  ✓ Unauthenticated Chat Stream: Strictly Rejected with HTTP 401")
        else:
            guards_ok = False
            print(f"  ✗ Unauthenticated Chat Stream NOT 401 (got {r_unauth_chat.status_code})")
            report["defects_encountered"].append(f"Unauth chat returned {r_unauth_chat.status_code}")

        # 3. Policy-gated studies (e.g. SCADA, CUA GUI) MUST return HTTP 403 EXPECTED_POLICY_BLOCK
        r_gated = client.post(
            f"{base_url}/api/v1/studies/run",
            json={"study_type": "scada", "system": {}, "parameters": {}},
            headers=auth_headers,
        )
        stage5["guards"]["policy_gated_scada"] = {"status_code": r_gated.status_code}
        if r_gated.status_code == 403:
            print("  ✓ Policy-Gated Capability ('scada'): Strictly Protected with HTTP 403")
        else:
            guards_ok = False
            print(f"  ✗ Policy-Gated Capability NOT 403 (got {r_gated.status_code})")
            report["defects_encountered"].append(f"Policy-gated study returned {r_gated.status_code}")

        stage5["status"] = "PASS" if guards_ok else "FAIL"
    except Exception as exc:
        stage5["status"] = "ERROR"
        stage5["error"] = str(exc)
        report["defects_encountered"].append(f"Security guards exception: {exc}")
        print(f"  ✗ Security guard check error: {exc}")

    report["stages"]["5_security_guards"] = stage5

    # ─────────────────────────────────────────────────────────────────────────
    # Overall Verdict
    # ─────────────────────────────────────────────────────────────────────────
    all_stages_pass = all(s.get("status") == "PASS" for s in report["stages"].values())
    report["overall_status"] = "PASS" if all_stages_pass else "FAIL"

    print(f"\n{'-'*80}")
    print(f"OVERALL USER EXPERIENCE VERDICT: {report['overall_status']}")
    print(f"Total Defects Encountered: {len(report['defects_encountered'])}")
    if report["defects_encountered"]:
        for d in report["defects_encountered"]:
            print(f"  - {d}")
    print(f"{'-'*80}\n")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Test full end-to-end user experience on Staging")
    parser.add_argument("--url", default=STAGING_ORIGIN, help="Target application URL")
    parser.add_argument("--test-both", action="store_true", help="Test both Direct Space Origin and Cloudflare Worker Proxy")
    parser.add_argument("--output", default="docs/complete_user_experience_report.json", help="Output path for JSON report")
    args = parser.parse_args()

    results: Dict[str, Any] = {
        "execution_timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "endpoints": {},
    }

    targets = [args.url]
    if args.test_both:
        targets = [STAGING_ORIGIN, STAGING_WORKER]

    overall_pass = True
    for tgt in targets:
        key = "direct_origin" if "hf.space" in tgt else "worker_proxy"
        res = run_user_experience_audit(base_url=tgt)
        results["endpoints"][key] = res
        if res.get("overall_status") != "PASS":
            overall_pass = False

    results["all_endpoints_passed"] = overall_pass
    results["release_readiness"] = "GO" if overall_pass else "NO-GO"

    out_p = Path(args.output)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    print(f"\nReport written to: {args.output}")
    print(f"Release Readiness: {results['release_readiness']}")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    sys.exit(main())
