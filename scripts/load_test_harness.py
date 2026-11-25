"""scripts/load_test_harness.py — Concurrency & Load Test Harness (Track P6).

Supports:
1. Protection Verification Mode (default):
   Fires 50 concurrent study requests for a single tenant and proves that the
   first 4 requests succeed while the remaining 46 are rejected with HTTP 429
   (Too Many Requests), validating fail-closed server concurrency protection.
2. Scaled Mode (--elevate-limits):
   Elevates tenant/global concurrency limits for capacity benchmarking under
   controlled resources without OOM/crash.
3. Live Server Mode (--base-url):
   Targets a running FastAPI server over HTTP instead of in-process ASGITransport.
4. Real Engine Mode (--real-engine):
   Executes real power-system calculations through ExecutionOrchestrator without
   mocking the orchestrator.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any, Optional

# Ensure repo root is importable when executed as `python scripts/load_test_harness.py`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


_SAMPLE_SYSTEM = {
    "buses": [
        {"bus_id": 1, "name": "Swing", "base_kv": 13.8, "bus_type": "slack", "voltage_pu": 1.0, "angle_deg": 0.0},
        {"bus_id": 2, "name": "Load1", "base_kv": 13.8, "bus_type": "pq", "p_load_mw": 2.0, "q_load_mvar": 0.8},
    ],
    "lines": [
        {"line_id": 1, "from_bus": 1, "to_bus": 2, "r_ohm": 0.15, "x_ohm": 0.45, "length_km": 1.0, "ampacity_a": 400.0},
    ],
}


async def run_harness(
    *,
    concurrency: int = 50,
    elevate_limits: bool = False,
    simulated_study_delay_sec: float = 0.25,
    base_url: Optional[str] = None,
    real_engine: bool = False,
    api_key: Optional[str] = None,
    bearer_token: Optional[str] = None,
) -> dict[str, Any]:
    """Execute concurrent study burst against /api/v1/studies/run."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from httpx2 import ASGITransport, AsyncClient

    payload = {
        "study_type": "load_flow",
        "system": _SAMPLE_SYSTEM,
        "parameters": {},
    }
    headers: dict[str, str] = {}
    if api_key:
        headers["X-API-Key"] = api_key
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"

    tracemalloc.start()
    started = time.perf_counter()

    if base_url:
        async with AsyncClient(base_url=base_url.rstrip("/"), headers=headers, timeout=60.0) as client:
            tasks = [client.post("/api/v1/studies/run", json=payload) for _ in range(concurrency)]
            responses = await asyncio.gather(*tasks)
    else:
        from fastapi import FastAPI

        import api.shared_handlers as sh
        from api.dependencies import (
            CurrentUser,
            get_api_key,
            get_optional_current_user_from_header,
        )
        from api.studies import router as studies_router

        app = FastAPI()
        app.include_router(studies_router)
        app.dependency_overrides[get_api_key] = lambda: ""
        app.dependency_overrides[get_optional_current_user_from_header] = lambda: CurrentUser(
            user_id="loadtest-user",
            username="loadtest-user",
            email="loadtest@etap.local",
            tenant_id="loadtest-tenant",
            role="engineer",
        )

        orig_tenant_max = sh.MAX_CONCURRENT_PER_TENANT
        orig_sem = sh._STUDY_SEMAPHORE

        if elevate_limits:
            sh.MAX_CONCURRENT_PER_TENANT = max(concurrency, 64)
            sh._STUDY_SEMAPHORE = asyncio.Semaphore(max(concurrency, 64))
        else:
            sh.MAX_CONCURRENT_PER_TENANT = 4
            sh._STUDY_SEMAPHORE = asyncio.Semaphore(8)

        async def _slow_execute(_exec_req: Any) -> Any:
            from core_model.specs import StudyResult

            await asyncio.sleep(simulated_study_delay_sec)
            return SimpleNamespace(
                status="completed",
                success=True,
                errors=[],
                to_study_result=lambda: StudyResult(
                    study_type="load_flow",
                    status="completed",
                    success=True,
                    data={"converged": True},
                    results={"converged": True},
                ),
            )

        try:
            transport = ASGITransport(app=app)
            if real_engine:
                async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                    tasks = [client.post("/api/v1/studies/run", json=payload) for _ in range(concurrency)]
                    responses = await asyncio.gather(*tasks)
            else:
                with patch("api.studies.get_execution_orchestrator") as mock_orch:
                    mock_orch.return_value = SimpleNamespace(execute=AsyncMock(side_effect=_slow_execute))
                    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                        tasks = [client.post("/api/v1/studies/run", json=payload) for _ in range(concurrency)]
                        responses = await asyncio.gather(*tasks)
        finally:
            sh.MAX_CONCURRENT_PER_TENANT = orig_tenant_max
            sh._STUDY_SEMAPHORE = orig_sem
            sh._TENANT_ACTIVE_STUDIES.clear()

    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    current_mem, peak_mem = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    status_counts: dict[int, int] = {}
    for r in responses:
        status_counts[r.status_code] = status_counts.get(r.status_code, 0) + 1

    return {
        "mode": "scaled" if elevate_limits else "protection_verification",
        "target": base_url or "in_process_asgi",
        "engine": "real_orchestrator" if (real_engine or base_url) else "simulated_delay",
        "concurrency": concurrency,
        "elapsed_ms": elapsed_ms,
        "peak_memory_mb": round(peak_mem / (1024 * 1024), 3),
        "current_memory_mb": round(current_mem / (1024 * 1024), 3),
        "status_counts": status_counts,
        "succeeded_200": status_counts.get(200, 0),
        "rate_limited_429": status_counts.get(429, 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="AhmedETAP Concurrency & Load Test Harness (P6)")
    parser.add_argument("--concurrency", type=int, default=50, help="Number of parallel requests (default: 50)")
    parser.add_argument(
        "--elevate-limits",
        action="store_true",
        help="Run in Scaled Mode with elevated concurrency limits",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Optional live FastAPI server base URL (e.g. http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--real-engine",
        action="store_true",
        help="Execute against the real ExecutionOrchestrator without mocking",
    )
    parser.add_argument("--api-key", default=None, help="Optional X-API-Key header for --base-url")
    parser.add_argument("--bearer-token", default=None, help="Optional Bearer token for --base-url")
    args = parser.parse_args()

    report = asyncio.run(
        run_harness(
            concurrency=args.concurrency,
            elevate_limits=args.elevate_limits,
            base_url=args.base_url,
            real_engine=args.real_engine,
            api_key=args.api_key,
            bearer_token=args.bearer_token,
        )
    )
    print(json.dumps(report, indent=2))

    if not args.elevate_limits:
        if report["succeeded_200"] == 4 and report["rate_limited_429"] == args.concurrency - 4:
            print("PROTECTION_VERIFIED: 4 succeeded, remaining rejected with 429 Too Many Requests.")
            return 0
        print("PROTECTION_CHECK_FAILED: unexpected status distribution.", file=sys.stderr)
        return 1

    if report["succeeded_200"] == args.concurrency:
        print(f"SCALED_MODE_PASSED: {args.concurrency}/{args.concurrency} concurrent requests succeeded.")
        return 0
    print("SCALED_MODE_FAILED: not all concurrent requests succeeded.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
