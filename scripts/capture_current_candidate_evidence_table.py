import hashlib
import json
import os
import sys
import httpx
import dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scripts.test_all_engineering_capabilities as harness
from scripts.test_complete_user_experience import get_staging_test_credentials

dotenv.load_dotenv(".env")
dotenv.load_dotenv(".env.staging")

DIRECT_URL = "https://bazahmedux-ahmedetap.hf.space"
WORKER_URL = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"

PROD_STUDIES = [
    "load_flow",
    "short_circuit",
    "arc_flash",
    "protection_coordination",
    "harmonic_analysis",
    "optimal_power_flow",
    "motor_starting",
    "transient_stability",
    "cable_sizing",
    "earth_grid",
    "renewable_integration",
    "battery_storage",
    "etap_expert",
]

def main():
    client = httpx.Client(timeout=45.0)

    # 1. Login to Direct origin
    username, password = get_staging_test_credentials()
    csrf_res = client.get(f"{DIRECT_URL}/api/v1/csrf/token")
    csrf_token = csrf_res.json().get("token", "")
    login_headers = {"Content-Type": "application/json"}
    if csrf_token:
        login_headers["X-CSRF-Token"] = csrf_token

    login_res = client.post(
        f"{DIRECT_URL}/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=login_headers,
    )
    assert login_res.status_code == 200, f"Login failed: {login_res.text}"
    token = login_res.json()["access_token"]
    print("Direct Auth Token acquired successfully.")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf_token,
    }

    # 2. Login to Worker Proxy
    csrf_w = client.get(f"{WORKER_URL}/api/v1/csrf/token").json().get("token", "")
    w_login_headers = {"Content-Type": "application/json", "X-CSRF-Token": csrf_w}
    login_w = client.post(
        f"{WORKER_URL}/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=w_login_headers,
    )
    assert login_w.status_code == 200
    token_w = login_w.json()["access_token"]
    headers_w = {
        "Authorization": f"Bearer {token_w}",
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf_w,
    }
    print("Worker Auth Token acquired successfully.")

    records = []
    print("\nRunning 13 Production Studies against Direct HF Space & Worker Proxy...")
    print("-" * 150)
    print(f"{'capability_id':<25} | {'Direct HTTP':<11} | {'Worker HTTP':<11} | {'exec status':<10} | {'result_id':<20} | {'input_sha256[:10]':<12} | {'output_sha256[:10]':<12} | {'validation'}")
    print("-" * 150)

    for cap in PROD_STUDIES:
        fixture = harness.CAPABILITY_PAYLOADS.get(cap, {})
        req_data = {
            "study_type": cap,
            "system": fixture.get("system", {}),
            "parameters": fixture.get("parameters", {}),
        }
        raw_input = json.dumps(req_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
        input_sha256 = hashlib.sha256(raw_input).hexdigest()

        # Run on Direct Origin
        r_direct = harness._request_with_retry(
            client, "POST", f"{DIRECT_URL}/api/v1/studies/run", idempotent=True, json=req_data, headers=headers, timeout=35.0
        )
        output_bytes = r_direct.content
        output_sha256 = hashlib.sha256(output_bytes).hexdigest()

        # Run on Worker Proxy
        r_worker = harness._request_with_retry(
            client, "POST", f"{WORKER_URL}/api/v1/studies/run", idempotent=True, json=req_data, headers=headers_w, timeout=35.0
        )

        if r_direct.status_code == 200 and r_worker.status_code == 200:
            res_json = r_direct.json()
            exec_status = res_json.get("status", "completed" if res_json.get("success") else "failed")
            result_id = str(res_json.get("reference") or res_json.get("task_id") or res_json.get("study_id") or "N/A")
            res_data = res_json.get("results") or res_json.get("data")
            val = harness.validate_engineering_output(cap, res_data)
            val_status = "PASS" if val.get("valid") else f"FAIL ({val.get('reason')})"
        else:
            exec_status = "error"
            result_id = "N/A"
            val_status = f"FAIL (Direct HTTP {r_direct.status_code}, Worker HTTP {r_worker.status_code})"

        rec = {
            "capability_id": cap,
            "direct_http_status": r_direct.status_code,
            "worker_http_status": r_worker.status_code,
            "execution_status": exec_status,
            "result_id": result_id,
            "input_payload_sha256": input_sha256,
            "output_sha256": output_sha256,
            "validation_status": val_status,
        }
        records.append(rec)

        print(f"{cap:<25} | {r_direct.status_code:<11} | {r_worker.status_code:<11} | {exec_status:<10} | {result_id:<20} | {input_sha256[:10]}... | {output_sha256[:10]}... | {val_status}")

    with open("docs/current_candidate_13_production_evidence.json", "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)

    print("\nSaved records to docs/current_candidate_13_production_evidence.json")

if __name__ == "__main__":
    main()
