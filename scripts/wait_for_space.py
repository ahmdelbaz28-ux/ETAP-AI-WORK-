import json
import time
import urllib.request
import sys

URL = "https://huggingface.co/api/spaces/bazahmedux/AHMEDETAP"
target_sha = sys.argv[1] if len(sys.argv) > 1 else "3e1fe47"

print(f"Waiting for Space bazahmedux/AHMEDETAP to reach RUNNING on SHA starting with {target_sha}...")
start = time.time()
while time.time() - start < 300:
    req = urllib.request.Request(URL)
    with urllib.request.urlopen(req) as resp:
        d = json.load(resp)
        rt = d.get("runtime", {})
        stage = rt.get("stage", "UNKNOWN")
        cur_sha = d.get("sha", "?")
        print(f"[{int(time.time() - start)}s] Stage: {stage} (SHA: {cur_sha[:12]})")
        if stage == "RUNNING" and cur_sha.startswith(target_sha):
            print(f"SUCCESS: Deployment {cur_sha[:12]} is RUNNING!")
            sys.exit(0)
        if "ERROR" in stage:
            print(f"ERROR: Stage {stage}: {rt.get('errorMessage')}")
            sys.exit(1)
    time.sleep(15)

print("TIMEOUT waiting for space.")
sys.exit(2)
