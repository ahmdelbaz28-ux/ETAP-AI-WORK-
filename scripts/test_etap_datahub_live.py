"""Live ETAP DataHub & Post-Draw Verification Runner (P1-1, Manual — NOT run in CI).

Executes real health_check(), bounded test bus draw via EtapRestClient.apply_draw(),
readback verification, cleanup via delete_elements(), and post-draw Load Flow verification
via dispatch_load_flow_verification() against a real ETAP DataHub + ETAP Worker host.

Exit codes:
    0  PASS    All DataHub draw, readback, and post-draw Load Flow checks passed.
    1  FAIL    Connected to live host, but draw/verification check failed.
    2  BLOCKED ETAP_REST_URL/ETAP_REST_TOKEN missing or target host unreachable.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from etap_integration.etap_rest import EtapDrawPlan, EtapRestClient
from etap_integration.post_draw_verifier import DEFAULT_WORKER_URL, dispatch_load_flow_verification


async def run_live_flow(project_id: str, etap_url: str, token: str, worker_url: str) -> int:
    parsed = urlparse(etap_url)
    host = parsed.hostname or ""
    if not host or "<" in etap_url or ">" in etap_url or any(ord(c) > 127 for c in host):
        print("BLOCKED: Invalid ETAP_REST_URL. Supply a real ASCII HTTP(S) URL for DataHub.")
        return 2
    if not token.strip():
        print("BLOCKED: ETAP_REST_TOKEN is missing.")
        return 2

    client = EtapRestClient(base_url=etap_url, token=token)
    if not await client.health_check():
        print(f"BLOCKED: ETAP DataHub unreachable at {etap_url} — etap_rest_draw stays blocked.")
        return 2

    import time
    from uuid import uuid4

    live_bus_name = f"VERIFY_LIVE_BUS_{int(time.time())}_{uuid4().hex[:4]}"
    plan = EtapDrawPlan(
        project_id=project_id,
        items=[
            {"element_type": "bus", "name": live_bus_name, "properties": {"base_kv": 13.8}},
        ],
        reason="P1-1 live ETAP DataHub + post-draw verification",
    )

    result = None
    try:
        result = await client.apply_draw(plan)
        if not result.readback_verified or not result.created_ids:
            print("FAIL: apply_draw completed without readback verification.")
            return 1

        if client._is_datahub21():
            await client.delete_elements(project_id, result.created_ids)
            result.created_ids.clear()
            lf_out = await client.run_load_flow(output_report="Untitled")
            report_path = lf_out.get("ReportPath", "")
            if not report_path or not Path(report_path).exists():
                print(f"FAIL: ETAP 21 RunLF returned invalid ReportPath: {lf_out}")
                return 1
            print(
                f"PASS: drawing={result.drawing_id}, created={live_bus_name} (cleaned), "
                f"runlf_report={report_path} ({Path(report_path).stat().st_size} bytes)"
            )
            return 0

        verification = await dispatch_load_flow_verification(
            project_path=project_id,
            baseline_model={"buses": [{"id": "VERIFY_LIVE_BUS_1", "v_mag": 1.0}]},
            worker_url=worker_url,
            auth_token=token,
        )
        if verification.status == "blocked":
            print(f"BLOCKED: Post-draw verification worker unavailable: {verification.reason}")
            return 2
        if not verification.passed:
            print(f"FAIL: Post-draw Load Flow verification failed ({verification.status}): {verification.reason}")
            return 1

        print(
            f"PASS: drawing={result.drawing_id}, created={len(result.created_ids)}, "
            f"verification={verification.status} (max_diff={verification.max_voltage_diff_pct:.2f}%)"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if result is not None and result.created_ids:
            try:
                await client.delete_elements(project_id, result.created_ids)
            except Exception as cleanup_exc:  # noqa: BLE001
                print(f"WARNING: cleanup delete_elements failed: {cleanup_exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Live ETAP DataHub & Post-Draw Verifier runner (P1-1)")
    parser.add_argument("--project-id", required=True, help="Target ETAP project ID or path")
    parser.add_argument(
        "--etap-url",
        default=os.getenv("ETAP_REST_URL", ""),
        help="Real ETAP DataHub REST base URL (defaults to ETAP_REST_URL env var)",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("ETAP_REST_TOKEN", ""),
        help="DataHub bearer token (defaults to ETAP_REST_TOKEN env var)",
    )
    parser.add_argument(
        "--worker-url",
        default=os.getenv("ETAP_WORKER_SERVICE_URL", DEFAULT_WORKER_URL),
        help="ETAP worker service base URL for Load Flow verification",
    )
    args = parser.parse_args()
    if not args.etap_url or not args.token:
        print("BLOCKED: ETAP_REST_URL and ETAP_REST_TOKEN are required for live DataHub verification.")
        return 2
    return asyncio.run(run_live_flow(args.project_id, args.etap_url, args.token, args.worker_url))


if __name__ == "__main__":
    raise SystemExit(main())
