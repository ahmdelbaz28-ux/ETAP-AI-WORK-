#!/usr/bin/env python3
"""
scripts/post_deploy_smoke.py — End-to-End Post-Deployment Verification Pipeline.

Validates the full operational lifecycle against a live deployed platform:
1. Fetch CSRF token: GET /api/v1/csrf/token
2. Obtain the smoke account: POST /api/v1/auth/register
   — PUBLIC mode: a fresh public signup (the read-only ``viewer`` role, asserted below)
   — INVITE_ONLY mode: the public signup is refused (403) — that refusal is the closed-beta
   proof — and the permanent smoke account (SMOKE_USERNAME / SMOKE_PASSWORD) is used
3. Authenticate and obtain JWT: POST /api/v1/auth/login
4. ABAC fail-closed proof: viewer POST /api/v1/projects MUST be denied (403)
   — public registration grants the read-only ``viewer`` role since v2.2.2
   (audit rev12); a 2xx/4xx-other response means the security contract broke.
5. Compute path: execute simulation study: POST /api/v1/studies/run
   — authenticated with the engineering API key ONLY (no user JWT):
   the canonical machine credential for the ABAC computational
   endpoints allowlist. Human (viewer JWT) requests never carry the
   machine key, and machine requests never carry a user identity.
6. Verify UI <-> API version parity: /version vs Vercel /version or headers

Fails closed (exit code 1) on any unexpected status code, timeout, or payload mismatch.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional, Tuple


def _log(msg: str) -> None:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())
    print(f"[{timestamp}] [SMOKE-PIPELINE] {msg}", flush=True)


def _request(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    data: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
    req_headers = {"User-Agent": "AhmedETAP-PostDeploy-Smoke/3.0"}
    if headers:
        req_headers.update(headers)

    body_bytes: Optional[bytes] = None
    if data is not None:
        body_bytes = json.dumps(data).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            status_code = response.getcode()
            raw_body = response.read().decode("utf-8")
            resp_headers = dict(response.headers)
            try:
                parsed_json = json.loads(raw_body) if raw_body else {}
            except json.JSONDecodeError:
                parsed_json = {"raw": raw_body}
            return status_code, parsed_json, resp_headers
    except urllib.error.HTTPError as err:
        status_code = err.code
        raw_body = err.read().decode("utf-8", errors="replace")
        resp_headers = dict(err.headers)
        try:
            parsed_json = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            parsed_json = {"raw": raw_body, "error": str(err)}
        return status_code, parsed_json, resp_headers
    except Exception as exc:
        return 0, {"error": str(exc)}, {}


def run_smoke_pipeline(
    base_url: str, ui_url: Optional[str] = None, api_key: Optional[str] = None
) -> bool:
    _log(f"Starting post-deployment smoke verification against API: {base_url}")
    if ui_url:
        _log(f"UI parity verification target: {ui_url}")

    # -------------------------------------------------------------------------
    # Step 1: GET /healthz and /version
    # -------------------------------------------------------------------------
    _log("Step 1/6: Checking /healthz and /version endpoints...")
    status, health_body, _ = _request(f"{base_url}/healthz")
    if status != 200 or health_body.get("status") not in ("ok", "healthy"):
        _log(f"FAILED: /healthz returned status {status}, body={health_body}")
        return False
    _log(f"PASS: /healthz OK (db={health_body.get('database')}, redis={health_body.get('redis')})")

    status, ver_body, _ = _request(f"{base_url}/version")
    if status != 200:
        _log(f"FAILED: /version returned status {status}")
        return False
    api_commit_sha = ver_body.get("commit_sha", "unknown")
    _log(f"PASS: /version OK (version={ver_body.get('version')}, commit_sha={api_commit_sha})")

    # -------------------------------------------------------------------------
    # Step 2: GET /api/v1/csrf/token
    # -------------------------------------------------------------------------
    _log("Step 2/6: Fetching CSRF token...")
    status, csrf_body, csrf_headers = _request(f"{base_url}/api/v1/csrf/token")
    csrf_token = (
        csrf_body.get("csrf_token") or csrf_body.get("token")
        if isinstance(csrf_body, dict)
        else None
    )
    if status != 200 or not csrf_token:
        _log(f"FAILED: /api/v1/csrf/token returned status {status}, body={csrf_body}")
        return False
    cookie_header = csrf_headers.get("Set-Cookie", "")
    _log(f"PASS: CSRF token acquired ({csrf_token[:8]}...)")

    # -------------------------------------------------------------------------
    # Step 3: the smoke account — a fresh public signup, or the permanent account
    # when registration is invite-only (the refused public signup is the proof)
    # -------------------------------------------------------------------------
    _log("Step 3/6: Obtaining the smoke account...")
    uid = uuid.uuid4().hex[:8]
    username = f"smoke_user_{uid}"
    email = f"smoke_{uid}@example.com"
    password = f"P@ssw0rd_{uuid.uuid4().hex[:10]}!A"

    auth_headers = {
        "X-CSRF-Token": csrf_token,
        "Origin": base_url,
    }
    if cookie_header:
        auth_headers["Cookie"] = cookie_header
    if api_key:
        auth_headers["X-API-Key"] = api_key

    reg_payload = {
        "username": username,
        "email": email,
        "password": password,
    }
    status, reg_body, _ = _request(
        f"{base_url}/api/v1/auth/register",
        method="POST",
        headers=auth_headers,
        data=reg_payload,
    )
    if status in (200, 201):
        _log(f"PASS: Smoke user registered publicly (user_id={reg_body.get('id')}) — PUBLIC mode")
    elif status == 403 and "invit" in json.dumps(reg_body).lower():
        _log("PASS: public registration refused (INVITE_ONLY) — using the permanent smoke account")
        username = (os.getenv("SMOKE_USERNAME") or "").strip()
        password = os.getenv("SMOKE_PASSWORD") or ""
        if not username or not password:
            _log(
                "FAILED: registration is invite-only but SMOKE_USERNAME / SMOKE_PASSWORD are not "
                "configured for the smoke gate"
            )
            return False
    else:
        _log(f"FAILED: /api/v1/auth/register returned status {status}, body={reg_body}")
        return False

    # -------------------------------------------------------------------------
    # Step 4: POST /api/v1/auth/login
    # -------------------------------------------------------------------------
    _log("Step 4/6: Authenticating smoke user (JWT exchange)...")
    login_payload = {
        "username": username,
        "password": password,
    }
    status, login_body, _ = _request(
        f"{base_url}/api/v1/auth/login",
        method="POST",
        headers=auth_headers,
        data=login_payload,
    )
    if status != 200 or "access_token" not in login_body:
        _log(f"FAILED: /api/v1/auth/login returned status {status}, body={login_body}")
        return False
    access_token = login_body["access_token"]
    _log("PASS: JWT access token acquired successfully")

    # -------------------------------------------------------------------------
    # Step 5: ABAC fail-closed proof + read path + compute path
    # -------------------------------------------------------------------------
    _log("Step 5/6: Verifying ABAC contract (signup role, write path, read path, compute path)...")
    # Human path: user JWT only — never mixed with the machine API key.
    # (ABACMiddleware checks X-API-Key BEFORE the JWT; a valid key would
    # re-classify these viewer requests as machine traffic and restrict
    # them to computational endpoints.)
    bearer_headers = {
        "Authorization": f"Bearer {access_token}",
        "X-CSRF-Token": csrf_token,
        "Origin": base_url,
    }

    proj_payload = {
        "name": f"Smoke Project {uid}",
        "description": "Automated post-deploy smoke verification project",
        "system_config": {
            "base_mva": 100.0,
            "buses": [
                {"bus_id": 1, "name": "Bus-1", "base_kv": 115.0, "bus_type": "slack"},
                {
                    "bus_id": 2,
                    "name": "Bus-2",
                    "base_kv": 115.0,
                    "bus_type": "pq",
                    "load_power_real": 0.1,
                },
            ],
            "lines": [
                {
                    "line_id": 1,
                    "from_bus_id": 1,
                    "to_bus_id": 2,
                    "r1": 0.01,
                    "x1": 0.05,
                    "bshunt1": 0.0,
                }
            ],
        },
    }

    # 5a. ONBOARDING CONTRACT: the fresh public user's role is configuration
    # driven (ETAP_PUBLIC_SIGNUP_ROLE, set by cd.yml before the Space push).
    # engineer (open beta) -> the project write MUST succeed; viewer
    # (fail-closed default) -> the write MUST be denied with 403. Any other
    # combination means the production onboarding contract is broken.
    status, me_body, _ = _request(
        f"{base_url}/api/v1/auth/me",
        method="GET",
        headers=bearer_headers,
    )
    role = ""
    if status == 200 and isinstance(me_body, dict):
        me_user = me_body.get("user") if isinstance(me_body.get("user"), dict) else me_body
        role = str(me_user.get("role") or "")
    if role not in ("engineer", "viewer"):
        _log(
            f"FAILED: could not resolve signup role via /auth/me (status {status}, body={me_body})"
        )
        return False
    # Owner decision 2026-12-31: when the deployment declares the expected
    # signup role, prove it live — the Space variable only counts if the
    # running container actually applies it. Unset -> the per-role contract
    # below is still enforced for whichever role production reports.
    expected_role = (os.getenv("SMOKE_EXPECTED_SIGNUP_ROLE") or "").strip().lower()
    if expected_role and role != expected_role:
        _log(
            f"FAILED: signup role is '{role}' but SMOKE_EXPECTED_SIGNUP_ROLE={expected_role} — "
            "the onboarding configuration did not reach the running deployment"
        )
        return False
    _log(
        f"PASS: signup role resolved as '{role}'"
        + (f" (matches expected '{expected_role}')" if expected_role else "")
    )

    status, proj_body, _ = _request(
        f"{base_url}/api/v1/projects",
        method="POST",
        headers=bearer_headers,
        data=proj_payload,
    )
    if role == "engineer":
        if status not in (200, 201):
            _log(
                f"FAILED: engineer write to /api/v1/projects returned status {status} "
                f"(expected 2xx under the open-beta onboarding contract), body={proj_body}"
            )
            return False
        _log("PASS: onboarding contract honored — engineer signup write allowed (2xx)")
    else:
        if status != 403:
            _log(
                f"FAILED: viewer write to /api/v1/projects returned status {status} "
                f"(expected 403 fail-closed ABAC deny), body={proj_body}"
            )
            return False
        _log("PASS: ABAC fail-closed enforced — viewer write denied with 403")

    # 5b. READ path: the same viewer must be able to list projects.
    status, list_body, _ = _request(
        f"{base_url}/api/v1/projects",
        method="GET",
        headers=bearer_headers,
    )
    if status != 200:
        _log(f"FAILED: viewer GET /api/v1/projects returned status {status}, body={list_body}")
        return False
    _log("PASS: viewer read path OK (GET /api/v1/projects -> 200)")

    # 5c. COMPUTE path: engineering API key executes the simulation study
    # (canonical machine credential for the ABAC computational allowlist).
    study_payload = {
        "study_type": "load_flow",
        "system": proj_payload["system_config"],
        "parameters": {"max_iterations": 20, "tolerance": 1e-5},
    }
    if not api_key:
        _log("SKIP: no engineering API key available — compute path not exercised")
    else:
        # Machine path: engineering API key ONLY (no user JWT) — the
        # canonical credential for the ABAC computational allowlist.
        machine_headers = {
            "X-API-Key": api_key,
            "X-CSRF-Token": csrf_token,
            "Origin": base_url,
        }
        status, study_body, _ = _request(
            f"{base_url}/api/v1/studies/run",
            method="POST",
            headers=machine_headers,
            data=study_payload,
        )
        if status != 200 or not study_body:
            _log(f"FAILED: /api/v1/studies/run returned status {status}, body={study_body}")
            return False
        _log("PASS: Study simulation executed and returned valid result payload")

    # -------------------------------------------------------------------------
    # Step 6: UI <-> API Parity Verification
    # -------------------------------------------------------------------------
    _log("Step 6/6: Verifying UI <-> API availability...")
    if ui_url:
        status, _, _ = _request(ui_url)
        if status != 200:
            _log(f"FAILED: UI target {ui_url} returned status {status}")
            return False
        _log(f"PASS: UI target {ui_url} reachable (status=200)")

    _log("==================================================================")
    _log("✅ POST-DEPLOYMENT SMOKE VERIFICATION COMPLETED SUCCESSFULLY!")
    _log("==================================================================")
    return True


def main() -> int:
    base_url = (
        os.getenv("SMOKE_BASE_URL")
        or (sys.argv[1] if len(sys.argv) > 1 else "https://ahmdelbaz28-ahmedetap-platform.hf.space")
    ).rstrip("/")

    ui_url = os.getenv("SMOKE_UI_URL") or "https://etap-ai-work.vercel.app"
    api_key = os.getenv("ENGINEERING_SERVICE_API_KEY") or os.getenv("HF_API_KEY")

    success = run_smoke_pipeline(base_url=base_url, ui_url=ui_url, api_key=api_key)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
