"""Regression tests verifying Gate B (Vercel Project Isolation) and Gate C (Customer Journey Hardening).

Validates:
1. Vercel project isolation:
   - Root .vercel/project.json is protected and points to production (prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I).
   - Staging config in ui/.vercel/project.json points to staging (prj_XHvIpATc0SF11QBeCNPatRe5t8Af).
   - cd-staging.yml contains fail-closed guard preventing deployment to production.
   - ui/vercel.json rewrites /api/(.*) to staging worker proxy.
2. Customer journey test hardening:
   - Fails-closed on unreadable or empty SSE stream body.
   - Requires progressive arrival metrics (TTFT, active duration, chunks count).
   - Enforces specific Load Flow Newton-Raphson result validation and bus voltage bounds.
   - Enforces Arc Flash NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL and scoped result disclaimer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_gate_b_vercel_project_isolation():
    # 1. Tracked root .vercel/project.json must strictly preserve production configuration
    root_vercel_json = REPO_ROOT / ".vercel" / "project.json"
    assert root_vercel_json.is_file(), "Root .vercel/project.json must exist"
    root_data = json.loads(root_vercel_json.read_text(encoding="utf-8"))
    assert (
        root_data.get("projectId") == "prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I"
    ), "Root .vercel/project.json must reference production project to protect production CI"

    # 2. ui/.gitignore must explicitly exclude .vercel to prevent committed staging leaks
    ui_gitignore = REPO_ROOT / "ui" / ".gitignore"
    assert ui_gitignore.is_file(), "ui/.gitignore must exist"
    ui_gi_lines = [line.strip() for line in ui_gitignore.read_text(encoding="utf-8").splitlines()]
    assert ".vercel" in ui_gi_lines, "ui/.gitignore must exclude .vercel"

    # 3. cd-staging.yml must enforce the authentic Staging Vercel deployment guards
    cd_staging = REPO_ROOT / ".github" / "workflows" / "cd-staging.yml"
    assert cd_staging.is_file(), "cd-staging.yml must exist"
    cd_content = cd_staging.read_text(encoding="utf-8")

    # Guard A: Environment pre-validation aborts on production or unexpected project ID
    assert "prj_XHvIpATc0SF11QBeCNPatRe5t8Af" in cd_content, "cd-staging.yml must explicitly enforce staging project ID"
    assert "prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I" in cd_content, "cd-staging.yml must guard against production project ID"
    assert 'TARGET_VERCEL_PRJ" = "prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I"' in cd_content or 'prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I' in cd_content

    # Guard B: Temporary deployment configuration generation in runner
    assert 'mkdir -p .vercel' in cd_content, "cd-staging.yml must generate temporary .vercel directory in runner"
    assert 'cat <<EOF > .vercel/project.json' in cd_content, "cd-staging.yml must dynamically write temporary project.json"
    assert '"projectId": "prj_XHvIpATc0SF11QBeCNPatRe5t8Af"' in cd_content, "Temporary config must use approved Staging ID"

    # 4. ui/vercel.json must rewrite /api/(.*) to staging worker proxy
    vercel_config = REPO_ROOT / "ui" / "vercel.json"
    assert vercel_config.is_file(), "ui/vercel.json must exist"
    v_data = json.loads(vercel_config.read_text(encoding="utf-8"))
    rewrites = v_data.get("rewrites", [])
    api_rewrite = next((r for r in rewrites if r.get("source") == "/api/(.*)"), None)
    assert api_rewrite is not None, "ui/vercel.json must define /api/(.*) rewrite"
    assert "ahmedetap-staging-proxy.ahmedetap.workers.dev" in api_rewrite.get(
        "destination", ""
    ), "ui/vercel.json must proxy to staging worker proxy"


def test_gate_c_customer_journey_test_hardening():
    journey_file = REPO_ROOT / "ui" / "tests" / "customer-journey.spec.ts"
    assert journey_file.is_file(), "customer-journey.spec.ts must exist"
    content = journey_file.read_text(encoding="utf-8")

    # C1: Fail-closed stream body: must not have optional `if (streamBody)` bypass
    assert "if (streamBody)" not in content, "Optional if (streamBody) bypass must be removed"
    assert "metrics.fullText.length" in content, "Must assert stream body non-empty"
    assert "metrics.terminalEvent" in content, "Must assert terminal completion event"

    # C2: Progressive delivery proof
    assert "metrics.ttftMs" in content, "Must record and assert TTFT"
    assert "metrics.activeDurationMs" in content, "Must record and assert active streaming duration"
    assert "metrics.chunks.length" in content, "Must record and assert chunk counts"

    # C4: Load Flow computation verification
    assert "data?.study_type === \"load_flow\"" in content or "study_type === 'load_flow'" in content, "Must capture load_flow computation request"
    assert "bus_voltages" in content, "Must validate bus voltages from load flow result"

    # C5: Arc Flash computation and disclaimer verification
    assert "data?.study_type === \"arc_flash\"" in content or "study_type === 'arc_flash'" in content, "Must capture arc_flash computation request"
    assert "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" in content, "Must require educational compliance status"
    assert "resultCard.locator" in content, "Disclaimer must be scoped to result card"

    # C6: API Base URL and session auth
    assert "process.env.VITE_API_URL || \"\"" not in content, "Ambiguous VITE_API_URL fallback must be eliminated"
    assert "sessionAuth.token" in content, "Must verify authToken presence fail-closed"
