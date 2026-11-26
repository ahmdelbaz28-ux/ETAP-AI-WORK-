"""Live Zenon Process Gateway Verification Runner (P1-2, Manual — NOT run in CI).

Connects to a real COPA-DATA zenon Process Gateway endpoint and runs
``enrich_zenon_live_values()`` against a sample ``ZenonImportResult``. Fails closed
with exit code 2 (BLOCKED) if ``ZENON_GATEWAY_URL`` is unset or unreachable.

Exit codes:
    0  PASS    Live telemetry retrieved and applied cleanly without BLOCKED warnings.
    1  FAIL    Telemetry check raised an unexpected validation/runtime error.
    2  BLOCKED ZENON_GATEWAY_URL missing or live gateway unreachable/telemetry unavailable.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core_model.bus import Bus
from core_model.load import Load
from core_model.system import System
from integrations.zenon_network_export.contract import (
    ZenonNetworkExport,
    ZenonProjectMetadata,
)
from integrations.zenon_network_export.live_values import enrich_zenon_live_values
from integrations.zenon_network_export.reader import ZenonImportResult


def _build_probe_import_result(project_name: str, gateway_url: str = "") -> ZenonImportResult:
    sys_model = System(base_mva=100.0)
    b1 = Bus(bus_id="BUS_132", base_kv=110.0, voltage_magnitude=1.0)
    b2 = Bus(bus_id="BUS_33", base_kv=30.0, voltage_magnitude=1.0)
    sys_model.add_bus(b1)
    sys_model.add_bus(b2)
    sys_model.add_load(Load(load_id="LOAD_1", bus=b2, load_power=complex(10.0, 5.0)))
    contract = ZenonNetworkExport(
        project=ZenonProjectMetadata(name=project_name, source_system="zenon")
    )
    extra: dict[str, object] = {
        "breakers": [{"id": "BRK_1", "status": 0}],
    }
    if gateway_url.lower().startswith("opc.tcp://"):
        extra["opcua_tag_map"] = {
            "voltages": {
                "BUS_132": os.getenv("ZENON_OPCUA_BUS1_TAG", "STA000_XXXXKV_DIR023_XXXXXU_XXXXMV"),
                "BUS_33": os.getenv("ZENON_OPCUA_BUS2_TAG", "STA000_XXXXKV_DIR011_XXXXXU_XXXXMV"),
            },
            "loads": {
                "LOAD_1": os.getenv("ZENON_OPCUA_LOAD1_TAG", "STA000_XXXXKV_DIR011_XXXXXP_XXXXMV"),
            },
            "status": {
                "BRK_1": os.getenv("ZENON_OPCUA_BRK1_TAG", "STA000_XXXXKV_DIR011_SWI000_XXXXRV"),
            },
        }
    return ZenonImportResult(
        system=sys_model,
        contract=contract,
        extra_elements=extra,
        warnings=[],
        errors=[],
        incomplete=[],
    )


async def run_live_probe(gateway_url: str, project_name: str) -> int:
    if not gateway_url.strip():
        print("BLOCKED: ZENON_GATEWAY_URL is not configured.")
        return 2

    os.environ["FEATURE_FLAG_ZENON_LIVE_VALUES"] = "true"
    sample = _build_probe_import_result(project_name, gateway_url=gateway_url)
    res = await enrich_zenon_live_values(sample, endpoint=gateway_url)

    blocked = any(
        isinstance(item, dict)
        and item.get("status") in ("BLOCKED", "TELEMETRY_UNAVAILABLE", "EMPTY_TELEMETRY", "NO_MATCHING_TAGS")
        for item in res.incomplete
    )
    if blocked:
        reason = "; ".join(res.warnings) if res.warnings else "Gateway unreachable or telemetry unavailable"
        print(f"BLOCKED: {reason}")
        return 2

    print(
        f"PASS: project={project_name} endpoint={gateway_url} "
        f"enrichment={res.extra_elements.get('zenon_live_enrichment')} "
        f"counts={res.extra_elements.get('zenon_live_telemetry_counts')} "
        f"discovered_nodes={res.extra_elements.get('opcua_discovered_nodes_count', 0)}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Live Zenon Process Gateway probe (P1-2)")
    parser.add_argument(
        "--gateway-url",
        default=os.getenv("ZENON_GATEWAY_URL", ""),
        help="Real Zenon Process Gateway URL (defaults to ZENON_GATEWAY_URL env var)",
    )
    parser.add_argument("--project", default="SUBSTATION_001", help="Target Zenon project name")
    args = parser.parse_args()
    if not args.gateway_url:
        print("BLOCKED: ZENON_GATEWAY_URL is required for live Zenon gateway verification.")
        return 2
    return asyncio.run(run_live_probe(args.gateway_url, args.project))


if __name__ == "__main__":
    raise SystemExit(main())
