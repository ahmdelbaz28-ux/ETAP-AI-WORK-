"""Local reproduction of the live transient_stability 500 (Postman phase)."""
import asyncio
import json
import os
import secrets
import sys

os.environ.setdefault("JWT_SECRET_KEY", secrets.token_hex(32))
sys.path.insert(0, "/home/z/my-project/etap-work")

from services.execution_orchestrator import get_execution_orchestrator
from services.execution_request import ExecutionRequest

with open("/home/z/my-project/etap-work/protocol/cases/round4-wing-a-live-addendum.json") as _add_fh:
    ADD = json.load(_add_fh)
PC = ADD["pc_system_fixture"]

PARAMS = {
    "analysis_type": "critical_clearing_time",
    "smib_H": 5.0, "smib_Pm": 0.9, "smib_E": 1.1, "smib_V_inf": 1.0,
    "smib_X_total": 0.4, "smib_X_faulted": 1000000.0, "smib_delta0": 0.3334,
}


async def main():
    req = ExecutionRequest(
        capability_id="transient_stability",
        input={"parameters": dict(PARAMS), "system": PC, "use_etap": False},
        user_id="r61-debug", tenant_id="r61-debug-tenant", user_role="engineer",
    )
    orch = get_execution_orchestrator()
    res = await orch.execute(req)
    print("status:", res.status, "| success:", res.success)
    print("errors:", res.errors[:5])
    print("validation_status:", res.validation_status)
    print("data keys:", list((res.data or {}).keys())[:15])
    if res.data.get("error"):
        print("data.error:", str(res.data.get("error"))[:400])
    if res.validation_report:
        print("validation_report:", json.dumps(res.validation_report, default=str)[:600])
    if not res.success:
        print("FULL data:", json.dumps(res.data, default=str)[:1500])


asyncio.run(main())
