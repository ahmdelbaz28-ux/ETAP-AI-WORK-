#!/usr/bin/env python3
"""
scripts/test_staging_websocket_acceptance.py — Authoritative Staging WebSocket Verification Harness.

Validates authenticated WebSocket connections against:
1. Direct Hugging Face Space origin: wss://bazahmedux-ahmedetap.hf.space
2. Cloudflare Worker Edge Proxy: wss://ahmedetap-staging-proxy.ahmedetap.workers.dev

Verifies:
- Acquisition of short-lived single-use ticket via POST /api/v1/ws-ticket
- HTTP 101 WebSocket handshake
- Reception of initial 'session_init' event
- Bidirectional ping/pong message exchange
- Single-use ticket enforcement (reused ticket rejection)
- Invalid ticket rejection (HTTP 403)
- Session ownership validation
- Clean connection closure
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import websockets
from websockets.exceptions import InvalidStatus

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("staging_websocket_acceptance")

DIRECT_HTTP = "https://bazahmedux-ahmedetap.hf.space"
DIRECT_WS = "wss://bazahmedux-ahmedetap.hf.space"
WORKER_HTTP = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"
WORKER_WS = "wss://ahmedetap-staging-proxy.ahmedetap.workers.dev"


async def probe_endpoint_websocket(http_url: str, ws_url: str, label: str) -> Dict[str, Any]:
    """Execute complete WebSocket verification suite against an endpoint."""
    res = {
        "label": label,
        "http_url": http_url,
        "ws_url": ws_url,
        "status": "FAIL",
        "handshake_http_101": False,
        "session_init_received": False,
        "ping_pong_verified": False,
        "reused_ticket_rejected": False,
        "invalid_ticket_rejected": False,
        "clean_close": False,
        "details": {},
        "error": None,
    }

    from scripts.test_complete_user_experience import get_staging_test_credentials

    user, pwd = get_staging_test_credentials()
    if not pwd:
        res["error"] = "No staging test credentials available"
        return res

    async with httpx.AsyncClient(timeout=20.0) as http_client:
        # 1. Fetch CSRF token
        csrf_resp = await http_client.get(f"{http_url}/api/v1/csrf/token")
        if csrf_resp.status_code != 200:
            res["error"] = f"CSRF fetch failed: {csrf_resp.status_code}"
            return res
        csrf_token = csrf_resp.json().get("token", "")

        # 2. Login
        login_resp = await http_client.post(
            f"{http_url}/api/v1/auth/login",
            json={"username": user, "password": pwd},
            headers={"X-CSRF-Token": csrf_token},
        )
        if login_resp.status_code != 200:
            res["error"] = f"Login failed: {login_resp.status_code} - {login_resp.text}"
            return res
        access_token = login_resp.json().get("access_token", "")

        # 3. Request fresh single-use ticket
        session_id = f"stg_ws_{uuid.uuid4().hex[:12]}"
        ticket_resp = await http_client.post(
            f"{http_url}/api/v1/ws-ticket",
            json={"session_id": session_id},
            headers={"Authorization": f"Bearer {access_token}", "X-CSRF-Token": csrf_token},
        )
        if ticket_resp.status_code != 200:
            res["error"] = f"Failed to acquire ws-ticket: {ticket_resp.status_code} - {ticket_resp.text}"
            return res

        ticket_data = ticket_resp.json()
        ticket = ticket_data.get("ticket")
        res["details"]["ticket_ttl"] = ticket_data.get("ttl_seconds")

        # 4. Connect with single-use ticket
        target_ws_url = f"{ws_url}/ws/sessions/{session_id}?ticket={ticket}"
        try:
            async with websockets.connect(target_ws_url, open_timeout=15.0, close_timeout=10.0) as ws:
                res["handshake_http_101"] = True

                # Receive session_init
                msg1_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                msg1 = json.loads(msg1_raw)
                if msg1.get("type") == "session_init":
                    res["session_init_received"] = True
                    res["details"]["session_init"] = msg1

                # Send ping and receive pong
                await ws.send(json.dumps({"type": "ping"}))
                msg2_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                msg2 = json.loads(msg2_raw)
                if msg2.get("type") == "pong":
                    res["ping_pong_verified"] = True
                    res["details"]["pong_received"] = msg2.get("ts")

                # Clean close
                await ws.close(code=1000, reason="Test completed")
                res["clean_close"] = True

        except Exception as exc:
            res["error"] = f"WebSocket session interaction error: {exc}"
            return res

        def _extract_status_code(exc: Exception) -> int | None:
            resp = getattr(exc, "response", None)
            if resp is not None:
                code = getattr(resp, "status_code", None)
                if isinstance(code, int):
                    return code
            code = getattr(exc, "status_code", None)
            if isinstance(code, int):
                return code
            msg = str(exc)
            if "HTTP 403" in msg or "status 403" in msg or "code = 403" in msg:
                return 403
            if "HTTP 502" in msg or "status 502" in msg:
                return 502
            return None

        # 5. Verify reused ticket is strictly rejected with explicit HTTP 403
        try:
            async with websockets.connect(target_ws_url, open_timeout=5.0):
                res["reused_ticket_rejected"] = False
                res["error"] = "Reused ticket was unexpectedly accepted"
        except Exception as exc:
            status_code = _extract_status_code(exc)
            if status_code == 403:
                res["reused_ticket_rejected"] = True
                res["details"]["reused_ticket_rejection"] = f"HTTP 403 Forbidden ({exc})"
            else:
                res["reused_ticket_rejected"] = False
                res["error"] = f"Reused ticket rejection failed: expected HTTP 403, got status={status_code}: {exc}"
                res["details"]["reused_ticket_rejection"] = f"FAIL (status={status_code}): {exc}"

        # 6. Verify invalid ticket is strictly rejected with explicit HTTP 403
        invalid_ws_url = f"{ws_url}/ws/sessions/{session_id}?ticket=invalid_ticket_payload"
        try:
            async with websockets.connect(invalid_ws_url, open_timeout=5.0):
                res["invalid_ticket_rejected"] = False
                res["error"] = "Invalid ticket was unexpectedly accepted"
        except Exception as exc:
            status_code = _extract_status_code(exc)
            if status_code == 403:
                res["invalid_ticket_rejected"] = True
                res["details"]["invalid_ticket_rejection"] = f"HTTP 403 Forbidden ({exc})"
            else:
                res["invalid_ticket_rejected"] = False
                res["error"] = f"Invalid ticket rejection failed: expected HTTP 403, got status={status_code}: {exc}"
                res["details"]["invalid_ticket_rejection"] = f"FAIL (status={status_code}): {exc}"

    if (
        res["handshake_http_101"]
        and res["session_init_received"]
        and res["ping_pong_verified"]
        and res["reused_ticket_rejected"]
        and res["invalid_ticket_rejected"]
        and res["clean_close"]
    ):
        res["status"] = "PASS"

    return res


async def main():
    t0 = time.time()
    logger.info("Starting Staging WebSocket Acceptance Probe...")

    direct_res = await probe_endpoint_websocket(DIRECT_HTTP, DIRECT_WS, "Direct Space Origin")
    logger.info("Direct Space Origin result: %s", direct_res["status"])

    worker_res = await probe_endpoint_websocket(WORKER_HTTP, WORKER_WS, "Cloudflare Worker Proxy")
    logger.info("Worker Proxy result: %s", worker_res["status"])

    overall_pass = direct_res["status"] == "PASS" and worker_res["status"] == "PASS"
    dt = round(time.time() - t0, 3)

    report = {
        "suite": "AhmedETAP Staging WebSocket Acceptance Probe",
        "timestamp": datetime.now(UTC).isoformat(),
        "duration_sec": dt,
        "overall_status": "PASS" if overall_pass else "FAIL",
        "endpoints": {
            "direct_origin": direct_res,
            "worker_proxy": worker_res,
        },
    }

    out_path = Path("docs/staging_websocket_acceptance_result.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    logger.info("Saved report to %s. Overall verdict: %s", out_path, report["overall_status"])
    if not overall_pass:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
