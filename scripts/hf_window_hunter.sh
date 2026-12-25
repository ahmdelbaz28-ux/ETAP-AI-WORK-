#!/bin/bash
# HF rate-limit window hunter: retries staging-key alignment + prod deploy
# until both succeed or the call budget ends. Values never printed.
set +x
source /home/z/my-project/.secrets/env.sh
cd /home/z/my-project/etap-work

K_OK=0
P_OK=0
for i in 1 2 3; do
  echo "=== cycle $i ==="
  if [ "$K_OK" = "0" ]; then
    python3 - <<'EOF'
import json, os, urllib.request, urllib.error
env = {}
for line in open("/home/z/my-project/.secrets/env.sh"):
    line = line.strip()
    if line.startswith("export ") and "=" in line:
        k, _, v = line[7:].partition("=")
        env[k] = v.strip('"').strip("'")
tok = env["HF_TOKEN_STAGING"]
key = env["ENG_KEY_STAGING"]
req = urllib.request.Request(
    "https://huggingface.co/api/spaces/bazahmedux/AHMEDETAP/secrets",
    data=json.dumps({"key": "ENGINEERING_SERVICE_API_KEY", "value": key}).encode(),
    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=60) as r:
        print(f"staging-key-align -> {r.status} (secret set; value never printed)")
    open("/tmp/stag_key_ok", "w").write("1")
except urllib.error.HTTPError as e:
    print(f"staging-key-align -> {e.code} (rate-limited or rejected)")
EOF
    [ -f /tmp/stag_key_ok ] && K_OK=1
  fi
  if [ "$P_OK" = "0" ]; then
    export HF_TOKEN="$HF_TOKEN_PROD"
    OUT=$(python3 scripts/deploy_to_hf_space.py 2>&1 | tail -3)
    echo "$OUT" | sed 's/429/HTTP-429/'
    echo "$OUT" | rg -q "SUCCESS" && { echo "PROD DEPLOY SUCCESS"; P_OK=1; touch /tmp/prod_ok; }
  fi
  [ "$K_OK" = "1" ] && [ "$P_OK" = "1" ] && { echo "ALL DONE"; break; }
  [ $i -lt 3 ] && sleep 150
done
echo "cycle summary: key_align=$K_OK prod_deploy=$P_OK"
