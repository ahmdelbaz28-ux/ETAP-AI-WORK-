# Operations Runbook — Vercel Webhook, SonarQube, AHJ Engagement

**Document ID:** OPS-RUNBOOK-2026-07-08
**Author:** AI Assistant (V143 hardening)
**Status:** ACTIVE — Requires human action for completion
**Scope:** Three operational tasks that cannot be fully automated by an AI agent
and require human/dashboard access.

---

## Task 1: Re-link Vercel GitHub Integration Webhook

### Problem

The GitHub → Vercel auto-deploy webhook was returning 404 (the Vercel deploy
hook ID `kHEPjW3IYR` is no longer valid). As a workaround, the
`.github/workflows/trigger-vercel.yml` workflow triggers Vercel deploys via
the Vercel REST API. This works but has limitations:

- Burns the Vercel free plan quota (100 deploys/day)
- Requires maintaining `VERCEL_DEPLOY_TOKEN` secret in GitHub
- Adds ~30-60s latency vs. native webhook
- No automatic PR preview deployments

### Solution

Re-link the Vercel GitHub integration via the Vercel dashboard. Once the
webhook is working, downgrade the `trigger-vercel.yml` workflow to
`workflow_dispatch` only (manual trigger as a fallback).

### Step-by-Step Procedure

> ⚠️ **Prerequisites**: You need admin access to both the GitHub repository
> (`ahmdelbaz28-ux/ETAP-AI-WORK-`) and the Vercel project (`etap-ai`).

#### Step 1: Disconnect the broken integration

1. Go to https://vercel.com/dashboard
2. Select the **`ahmdelbaz28-ux/ETAP-AI-WORK-`** project
3. Click **Settings** → **Git**
4. Find the **GitHub** integration section
5. Click **Disconnect** (or **Remove** if already disconnected)
6. Confirm the disconnection

#### Step 2: Reconnect GitHub

1. In the same **Settings → Git** page, click **Connect Git Repository**
2. Select **GitHub** as the provider
3. Authorize Vercel to access your GitHub account (if not already done)
4. Select the **`ahmdelbaz28-ux/ETAP-AI-WORK-`** repository
5. Configure the integration:
   - **Production Branch**: `main`
   - **Preview Branches**: `feat/*`, `fix/*`, `hotfix/*`
   - **Production Deployments**: Enabled on push to `main`
   - **Preview Deployments**: Enabled on PR
   - **Cancel Previous Deployments**: Enabled (saves quota)

#### Step 3: Verify the webhook

1. Go to https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/settings/hooks
2. You should see a Vercel webhook (URL like `https://api.vercel.com/v1/integrations/...`)
3. Click **Recent Deliveries** — should show no errors
4. Make a trivial commit to `main` (e.g., update a comment)
5. Check https://vercel.com/dashboard — a new deployment should appear
   within 30 seconds
6. Check GitHub → Actions → `Trigger Vercel Deploy` workflow — it should
   also run (this is expected; we'll disable it in Step 4)

#### Step 4: Downgrade the fallback workflow

Once the webhook is confirmed working, downgrade
`.github/workflows/trigger-vercel.yml` to manual-trigger only:

```yaml
# Change this:
on:
  push:
    branches:
      - main
    paths:
      - 'frontend/**'
      - 'vercel.json'
      - '.vercelignore'
      - 'public/**'
  workflow_dispatch:

# To this:
on:
  workflow_dispatch:  # Manual trigger only — webhook is the primary trigger now
```

This can be done via a PR or directly on `main`. After this change, the
workflow only runs when manually triggered from the Actions tab.

#### Step 5: Verify quota recovery

1. Monitor https://vercel.com/dashboard/usage for 24 hours
2. Confirm that deploy count is driven by webhook (not by the workflow)
3. If the webhook is stable, the `VERCEL_DEPLOY_TOKEN` GitHub secret can
   eventually be removed (but keep it for at least 1 week as a safety net)

### Troubleshooting

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| Webhook still 404 after reconnect | Vercel project ID mismatch | Verify `prj_Y6Qr828DXS83tWF1LntFakyofMrf` matches the project in Vercel dashboard |
| No webhook appears in GitHub hooks | Vercel app not authorized for the org | Go to GitHub → Settings → Applications → Vercel → Configure → grant access to `ahmdelbaz28-ux/ETAP-AI-WORK-` |
| Webhook delivers but no deploy | Branch filter mismatch | Confirm Production Branch is `main` (not `master`) |
| Deploys fail with "no framework detected" | `vercel.json` missing or framework misconfigured | Verify `vercel.json` has `"framework": "vite"` |

---

## Task 2: Run SonarQube Scanner After NOSONAR Removal

### Problem

The V143 hardening removed 430 file-level `# NOSONAR` suppressions across
the codebase. SonarQube will now analyze lines that were previously
silenced. This may surface **new warnings** that were hidden by the
file-level suppression.

### Solution

Run `sonar-scanner` against the SonarCloud project
(`ahmdelbaz28-ux_ETAP-AI-WORK-`) and triage any new findings.

### Prerequisites

1. **SonarCloud token**: Generate at
   https://sonarcloud.io/account/security/ (generate a token with
   "Execute Analysis" scope)
2. **sonar-scanner CLI**: Install via one of:
   - **Linux/macOS**: `brew install sonar-scanner` (macOS) or download from
     https://docs.sonarsource.com/sonarqube/latest/analyzing-source-code/scanners/sonarscanner/
   - **Docker**: `docker run --rm -v "$PWD:/usr/src" sonarsource/sonar-scanner-cli`
3. **Project key**: `ahmdelbaz28-ux_ETAP-AI-WORK-` (from `sonar-project.properties`)
4. **Organization**: `ahmdelbaz28-ux` (from `sonar-project.properties`)

### Step-by-Step Procedure

#### Step 1: Set up the token

```bash
export SONAR_TOKEN="your_sonarcloud_token_here"
```

> ⚠️ **Never commit the token.** Add it to `.env` (gitignored) or use a
> CI secret. The token has analyze-scope only, but still shouldn't be
> leaked.

#### Step 2: Run the scanner

```bash
cd /home/z/my-project/work/ETAP-AI-WORK-

# Option A: Local sonar-scanner CLI
sonar-scanner \
  -Dsonar.projectKey=ahmdelbaz28-ux_ETAP-AI-WORK- \
  -Dsonar.organization=ahmdelbaz28-ux \
  -Dsonar.sources=. \
  -Dsonar.host.url=https://sonarcloud.io \
  -Dsonar.login=$SONAR_TOKEN

# Option B: Docker (no local install needed)
docker run --rm \
  -v "$PWD:/usr/src" \
  -e SONAR_SCANNER_OPTS="-Dsonar.projectKey=ahmdelbaz28-ux_ETAP-AI-WORK-" \
  sonarsource/sonar-scanner-cli \
  -Dsonar.organization=ahmdelbaz28-ux \
  -Dsonar.sources=. \
  -Dsonar.host.url=https://sonarcloud.io \
  -Dsonar.login=$SONAR_TOKEN
```

#### Step 3: Wait for analysis

The scan takes 5-15 minutes depending on codebase size and SonarCloud
queue. Progress is visible at:
https://sonarcloud.io/project/activity?id=ahmdelbaz28-ux_ETAP-AI-WORK-

#### Step 4: Review findings

1. Go to https://sonarcloud.io/project/issues?id=ahmdelbaz28-ux_ETAP-AI-WORK-
2. Filter by:
   - **Status**: Open
   - **Severity**: Blocker, Critical, Major (skip Minor/Info for first pass)
   - **Since**: Previous 7 days (to see only new findings from NOSONAR removal)
3. For each finding, classify as:
   - **FALSE POSITIVE**: Mark as "Won't Fix" with reason "False positive"
   - **ACCEPTED RISK**: Mark as "Won't Fix" with reason and a per-line
     `# NOSONAR — <rule>: <justification>` suppression
   - **REAL BUG**: Create a GitHub issue and fix it

#### Step 5: Compare before/after metrics

1. Go to https://sonarcloud.io/project/metrics?id=ahmdelbaz28-ux_ETAP-AI-WORK-
2. Compare these metrics before and after the NOSONAR removal:
   - **Bugs**: should NOT increase (if it does, we uncovered real bugs)
   - **Vulnerabilities**: should NOT increase
   - **Code Smells**: MAY increase (previously suppressed findings now visible)
   - **Coverage**: should stay the same (we added 189 tests)
   - **Duplications**: should stay the same or decrease

#### Step 6: Document results

Append the scan results to `NOSONAR_AUDIT.md` Section "Phase 2 Verification":
- Total new findings: ___
- False positives: ___
- Accepted risks (with justification): ___
- Real bugs found and fixed: ___

### Expected Outcome

Based on the audit in `NOSONAR_AUDIT.md`:
- **Bugs**: Expected to increase slightly (some file-level suppressions were
  hiding real issues). Each must be triaged.
- **Code Smells**: Expected to increase significantly (S3776 cognitive
  complexity, S1192 duplicated literals were previously file-level suppressed).
  These are pre-existing; they were just hidden.
- **Security Hotspots**: Should NOT increase (no security-relevant code was
  unsuppressed in a way that would change analysis).

### CI Integration (Optional)

To run SonarQube on every PR, add to `.github/workflows/`:

```yaml
name: SonarCloud Analysis
on:
  push:
    branches: [main]
  pull_request:
    types: [opened, synchronize, reopened]
jobs:
  sonarcloud:
    name: SonarCloud
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0  # Shallow clones should be disabled for better analysis
      - name: SonarCloud Scan
        uses: SonarSource/sonarcloud-github-action@master
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          SONAR_TOKEN: ${{ secrets.SONAR_TOKEN }}
```

Add `SONAR_TOKEN` as a GitHub secret first.

---

## Task 3: AHJ Engagement for ProofCertificate Acceptance

### Problem

The `ProofCertificate` (in `etap/core/spatial_engine/proof_certificate.py`)
generates a mathematical proof that every point in a room is within NFPA 72
coverage radius R of a detector, using the δ-conservative grid method. This
proof is generated automatically by the platform.

However, the **Authority Having Jurisdiction (AHJ)** — typically the local
fire marshal or building department — must formally accept this proof method
before any design using it can be permitted. Without AHJ acceptance, the
ProofCertificate is mathematically valid but legally meaningless.

### Solution

Engage the AHJ in writing to obtain formal acceptance of the
δ-conservative grid verification method. This is a human-to-human process
that cannot be automated.

### Who is the AHJ?

The AHJ varies by jurisdiction:

| Location | Typical AHJ |
|----------|-------------|
| USA — most states | State Fire Marshal's Office + local Building Official |
| USA — large cities | City Fire Department, Fire Prevention Bureau |
| USA — federal (GSA, military) | Authority specific to the agency (e.g., DoD UFC 3-600-01) |
| Egypt (project context) | Civil Defense Authority (المدفوعة المدنية) + local municipality |
| GCC | Civil Defense + municipality |

> **Always confirm the AHJ with the local building department BEFORE
> starting a project.** Different jurisdictions have different acceptance
> criteria for computational proofs.

### Step-by-Step Procedure

#### Step 1: Prepare the technical package

Compile the following for the AHJ:

1. **Proof method documentation** (from `ENGINEERING_REVIEW_REQUIRED.md`):
   - The δ-conservative grid method description
   - The triangle-inequality mathematical proof
   - The grid resolution (δ = 0.20 m) justification
   - NFPA 72 §17.7.4.2.3.1 reference (R = 0.7 × S)

2. **Sample ProofCertificate** (generate one for a test room):
   ```bash
   cd /home/z/my-project/work/ETAP-AI-WORK-
   python -c "
   from etap.core.spatial_engine.proof_certificate import ProofCertificateGenerator
   # Generate a sample certificate for a 10×10 m room
   # (see tests/test_proof_certificate.py for usage example)
   "
   ```

3. **PE/FPE sign-off** (from `ENGINEERING_REVIEW_REQUIRED.md`):
   - The signed per-change blocks for the ProofCertificate method
   - The Master Approval Block (if obtained)

4. **Validation evidence**:
   - Hand calculations for the same room (independent verification)
   - CFD/FDS simulation results if available (strongest evidence)
   - Full-scale test data if available (strongest evidence)

5. **Standards references**:
   - NFPA 72-2022 §17.7.4.2.3.1 (coverage radius)
   - NFPA 72-2022 Annex B.2 (engineering guide)
   - ISO 10303-21 (STEP format, used for certificate serialization)

#### Step 2: Schedule a pre-application meeting

Contact the AHJ and request a **pre-application meeting** (also called
"concept review" or "preliminary design review"). This is a standard
practice for non-standard design methods.

- **Purpose**: Present the ProofCertificate method and obtain informal
  feedback before formal submission
- **Duration**: 30-60 minutes
- **Attendees**: AHJ fire protection engineer, project PE/FPE, software
  architect (if the AHJ has technical questions)
- **Outcome**: Either "looks acceptable, proceed with formal submission"
  or "we need X, Y, Z before we can review"

#### Step 3: Formal submission

Submit the technical package (Step 1) as part of the building permit
application. The AHJ will:

1. Review the proof method
2. May request additional documentation (e.g., third-party review)
3. May request modifications (e.g., finer grid resolution, additional
   safety factors)
4. Issue an **acceptance letter** or **approval stamp**

#### Step 4: Document the acceptance

Once accepted, document in the project file:

1. **AHJ acceptance letter** (scan, store in project records)
2. **AHJ reference number** (add to `ENGINEERING_REVIEW_REQUIRED.md`
   Master Approval Block, "AHJ Reference" field)
3. **Acceptance date**
4. **Accepted scope** (which occupancy types, building heights, detector
   types are covered)
5. **Any conditions** (e.g., "accepted only for smoke detectors, not heat
   detectors" or "accepted only up to 10m ceiling height")

#### Step 5: Update the ProofCertificate generator

If the AHJ imposed conditions (Step 4.5), update
`etap/core/spatial_engine/proof_certificate.py` to enforce them:

- If "smoke detectors only" → add a `detector_type` parameter and reject
  heat detector certificates
- If "up to 10m ceiling" → add a ceiling height check
- If "finer grid" → update `grid_step_m` default

Each change must go through the PE/FPE sign-off process again per
`ENGINEERING_REVIEW_REQUIRED.md`.

### AHJ Engagement Letter Template

```
[Project Letterhead]

Date: _______________

To: [AHJ Name and Title]
    [AHJ Organization]
    [Address]

Subject: Request for Acceptance of Computational Coverage Verification Method
         Project: [Project Name]
         Project Address: [Address]

Dear [AHJ Name],

We are submitting for your review a computational method for verifying
fire alarm detector coverage per NFPA 72-2022 §17.7.4.2.3.1. The method
uses a δ-conservative grid verification with the following parameters:

  - Grid resolution (δ): 0.20 m
  - Coverage radius (R): 0.7 × S (per NFPA 72 §17.7.4.2.3.1)
  - Effective radius (R_eff): R − δ√2/2
  - Verification: every grid point must be within R_eff of a detector

The method has been reviewed and signed by:
  Engineer: [Name], PE/FPE License #[Number], [State]
  Review Date: [Date]

We request your formal acceptance of this method for the above-referenced
project. We are available for a pre-application meeting at your
convenience.

Enclosed:
  1. Proof method documentation (including mathematical proof)
  2. Sample ProofCertificate for a test room
  3. PE/FPE sign-off documentation
  4. Validation evidence (hand calculations + CFD results)
  5. NFPA 72 standards references

Sincerely,

[Project Engineer Name], PE/FPE
[Title]
[Contact Information]
```

### Timeline Expectation

| Step | Typical Duration |
|------|-----------------|
| Prepare technical package | 1-2 weeks |
| Schedule pre-application meeting | 1-3 weeks (AHJ-dependent) |
| Pre-application meeting | 1 day |
| Formal submission review | 2-8 weeks (AHJ-dependent) |
| AHJ acceptance letter | 1-2 weeks after review |
| **Total** | **4-15 weeks** |

> ⚠️ **Start this process EARLY** — ideally during schematic design, not
> during construction documents. AHJ rejection at the CD stage can delay
> a project by months.

### Fallback if AHJ Rejects

If the AHJ does NOT accept the computational proof method:

1. **Manual verification**: Hand-calculate coverage for every room and
   include the calculations in the permit drawings
2. **Third-party review**: Hire an independent FPE to review and stamp
   the coverage calculations
3. **Physical testing**: For high-profile projects, conduct a full-scale
   smoke test (expensive but definitive)
4. **Conservative over-design**: Add 10-20% more detectors than the
   minimum required, so even if the proof has a small error, the design
   still meets code

In all cases, the platform's ProofCertificate can still be used
internally as a design aid, but the permit submission must use the
AHJ-accepted method.

---

## Task 4: In-Memory Token Store & Multi-Replica Operations (P2-1)

### Problem & Architecture

AhmedETAP Platform uses JWT authentication with token revocation support (`POST /api/v1/auth/logout`). The revocation blacklist is backed by Redis when `REDIS_URL` is set, with an automated fallback to process-local in-memory storage (`_token_blacklist_memory` in `api/auth.py`) with TTL cleanup:

1. **Single-Replica Environment (Hugging Face Spaces)**:
   - Default Hugging Face Spaces operate with a single container replica (`app_port: 7860`).
   - In-memory token blacklist operates safely and accurately within the instance lifecycle.
   - Upon Space restart or redeployment, the in-memory blacklist is cleared. Access tokens are short-lived (15 minutes), so revoked sessions naturally expire within 15 minutes regardless of restart.
2. **Multi-Replica Limitations**:
   - If deployed across multiple replicas (e.g. Kubernetes cluster, Docker Swarm, or multi-replica cloud runners) without `REDIS_URL`, token revocation on Replica A only blacklists the `jti` in Replica A's memory.
   - Requests routed to Replica B using the revoked token will still be accepted until the token expires naturally.

### Operational Procedures & Checklist

1. **Single-Replica Verification**:
   - Confirm Space operates with 1 container instance.
   - Ensure `JWT_SECRET_KEY` is explicitly set and constant across restarts (prevents session invalidation on restart).
2. **Multi-Replica Scaling Checklist**:
   - Provision a managed Redis cluster (e.g., Upstash, AWS ElastiCache, or Redis Cloud).
   - Configure `REDIS_URL=rediss://default:<password>@<host>:<port>` as an environment secret across all replicas.
   - Restart all replicas to establish distributed Redis connections.
   - Verify cluster revocation: log out on one client and ensure requests immediately return `HTTP 401: Token has been revoked` across all replicas.

---

## Task 5: Initial Administrator Bootstrap (F5)

### Problem & Architecture

In production environments where registration is restricted or in open beta where new users default to the `viewer` role, a secure mechanism is required to provision the very first administrator account without manual SQL injection or hardcoded database seeds.

AhmedETAP implements an atomic **Initial Admin Bootstrap Gateway** in `api/auth.py`:
1. The server reads `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_TOKEN` from its environment secrets.
2. When a registration request arrives for the exact email matching `INITIAL_ADMIN_EMAIL` carrying the header `X-Initial-Admin-Token: <token>`, the backend verifies the token using timing-attack resistant `hmac.compare_digest`.
3. If an administrator already exists in the database, the request fails closed with `HTTP 403 Forbidden: Initial admin bootstrap is disabled: an administrator already exists.`
4. If no administrator exists, the user is created with `role: "admin"` and assigned an administration tenant.

### Operational Step-by-Step Procedure

1. **Configure Space Secrets**:
   - In Space Settings (or `.env`), set:
     ```env
     INITIAL_ADMIN_EMAIL=admin@yourdomain.com
     INITIAL_ADMIN_TOKEN=<generate-with-openssl-rand-hex-32>
     ```
2. **Execute Bootstrap Tool**:
   - **Dry Run Verification**:
     ```bash
     python scripts/bootstrap_initial_admin.py --dry-run --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space --email admin@yourdomain.com
     ```
   - **Live Bootstrap Execution**:
     ```bash
     python scripts/bootstrap_initial_admin.py --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space \
         --email admin@yourdomain.com --username admin --token <SECRET_TOKEN>
     ```
3. **Verify Admin Rights**:
   - Log in to the UI with `admin@yourdomain.com`.
   - Verify that `/admin` and privileged settings endpoints are accessible with HTTP 200.

---

## Task 6: Resend API Key Rotation & Domain Verification (BLOCKER-A / F8)

### Problem & Architecture

Transactional emails (One-Time Passwords, password reset tokens, security notifications) are delivered via the Resend API provider. If the API key is revoked, expired, or rejected, transactional email fails with HTTP 502, halting user registration flows. Furthermore, without a verified custom domain, Resend testing keys deliver strictly to the account owner's registered email (`7our278@gmail.com`).

### Operational Step-by-Step Procedure

1. **Obtain / Rotate Resend API Key**:
   - Log in to [Resend Dashboard](https://resend.com/api-keys).
   - Generate a new API key with Full Access (or Sending Access) named `AhmedETAP Production`.
2. **Execute Safe Key Rotation Script**:
   - **On Windows (PowerShell)**:
     ```powershell
     .\scripts\rotate_resend_key.ps1
     ```
   - **On Linux / macOS (Bash)**:
     ```bash
     ./scripts/rotate_resend_key.sh
     ```
   - The script validates the key against `https://api.resend.com/api-keys` with HTTP 200 before recommending deployment.
3. **Update Deployment Environment Secrets**:
   - **Staging Space**: Update secret `RESEND_API_KEY` on `https://huggingface.co/spaces/bazahmedux/AHMEDETAP/settings`.
   - **Production Space**: Update secret `RESEND_API_KEY` on `https://huggingface.co/spaces/ahmdelbaz28/AhmedETAP-Platform/settings`.
4. **Custom Domain Verification (For General Public Delivery)**:
   - Navigate to [Resend Domains](https://resend.com/domains) and add your custom domain (e.g. `ahmedetap.com`).
   - Add the required DNS records (DKIM, SPF, MX) at your DNS registrar.
   - Once verified, update the Space secret:
     ```env
     RESEND_FROM_EMAIL=notifications@ahmedetap.com
     RESEND_FROM_NAME="AhmedETAP Platform"
     ```
5. **Verify Provider Health**:
   - Run verification probe against `/api/v1/settings/health`:
     ```bash
     python scripts/verify_production_acceptance.py
     ```
   - If using `onboarding@resend.dev` (unverified sandbox), status reports `"sandbox_restricted"`, allowing delivery strictly to the account owner.
   - Once domain verification (O-1) is complete, status transitions to `"ok"`, allowing delivery to arbitrary recipients.

---

## Task 7: Database Backup & Restore Drill (G-E)

### Problem & Architecture

The AhmedETAP platform uses PostgreSQL (via Neon / Supabase / standard RDS) in production and staging environments, with fallback to SQLite for local ephemeral runs. Data loss prevention requires automated periodic snapshots, cryptographic integrity verification, and documented restore drill procedures.

### Scheduled Backup Command

#### PostgreSQL (Production / Staging):
```bash
# Set credentials securely from environment
export PGPASSWORD="${DB_PASSWORD}"
TIMESTAMP=$(date -u +"%Y%m%d_%H%M%SZ")
BACKUP_FILE="backup_ahmedetap_${ENVIRONMENT}_${TIMESTAMP}.sql.gz"

# Perform compressed streaming dump
pg_dump -h "${DB_HOST}" -p "${DB_PORT:-5432}" -U "${DB_USER}" -d "${DB_NAME}" \
    --no-owner --no-acl --clean --if-exists | gzip -9 > "${BACKUP_FILE}"

# Generate cryptographic checksum
sha256sum "${BACKUP_FILE}" > "${BACKUP_FILE}.sha256"
echo "Backup completed: ${BACKUP_FILE} (SHA-256: $(cat ${BACKUP_FILE}.sha256))"
```

#### SQLite (Local / Ephemeral):
```bash
# Using SQLite safe backup API
python -c "
import sqlite3, sys
src = sqlite3.connect('etap_desktop.db')
dst = sqlite3.connect('backup_etap_desktop.db')
src.backup(dst)
dst.close()
src.close()
print('SQLite backup created successfully')
"
```

### Restore Drill: Step-by-Step Procedure

1. **Pre-flight Check & Checksum Verification**:
   ```bash
   sha256sum -c "${BACKUP_FILE}.sha256"
   # Must return OK before proceeding
   ```
2. **Stop Ingest / Isolate Target Instance**:
   - Ensure application traffic is halted or diverted (maintenance mode).
3. **Database Restore**:
   ```bash
   export PGPASSWORD="${RESTORE_DB_PASSWORD}"
   gunzip -c "${BACKUP_FILE}" | psql -h "${RESTORE_DB_HOST}" -p "${RESTORE_DB_PORT:-5432}" \
       -U "${RESTORE_DB_USER}" -d "${RESTORE_DB_NAME}"
   ```
4. **Schema & Migration Verification**:
   ```bash
   alembic current
   python -c "from api.database import engine; print('Connection verified successfully')"
   ```
5. **Data Sanity Check**:
   ```bash
   psql -h "${RESTORE_DB_HOST}" -U "${RESTORE_DB_USER}" -d "${RESTORE_DB_NAME}" -c \
       "SELECT count(*) AS user_count FROM users; SELECT count(*) AS study_count FROM studies;"
   ```
6. **Restart Service & Verify Health**:
   ```bash
   curl -f https://<target-host>/healthz
   ```

---

## Task 8: Synthetic Monitoring & Health Probes (UptimeRobot Specs)

### Objective

Continuous external uptime and latency monitoring to detect cold-boot degradation, container restarts, or unhandled exceptions across Staging and Production spaces.

### Specification & Configuration

- **Monitor Type**: HTTP(s) Monitor
- **Target URL**:
  - Production: `https://ahmdelbaz28-ahmedetap-platform.hf.space/healthz`
  - Staging: `https://bazahmedux-ahmedetap.hf.space/healthz`
- **Monitoring Interval**: 5 minutes (300 seconds)
- **HTTP Method**: GET
- **Expected HTTP Status**: 200 OK
- **Response Validation**: Response body must contain `"status":"ok"`
- **Timeout**: 15 seconds (accommodates cold start wakeups on free/serverless containers)
- **Alerting & Escalation**:
  - Threshold: Trigger alert after 2 consecutive failed probes (10 minutes downtime).
  - Channels: Platform Engineering webhook / Email alert to `ahmdelbaz28@gmail.com`.

---

## Task 9: GitHub Actions CI Gate Chain, Runner Standards & Deploy Governance (G-B, F4, F6)

### Standard Runner Specification

- **Approved Runner Image**: `ubuntu-latest` (resolves to standard GitHub-hosted Linux environment across 47 updated workflows).
- **Forbidden Image**: `ubuntu-24.04` (strictly forbidden; causes unassigned runner queue stalls and runner_id=0 failures in private repositories).
- **Approved `ubuntu-22.04` Exceptions (5 Workflows)**:
  1. `.github/workflows/etap-infra-integration.yml`: pinned to `ubuntu-22.04` for legacy cloud-provider CLI tooling compatibility.
  2. `.github/workflows/etap-infra-validate.yml`: pinned to `ubuntu-22.04` for Terraform binary and provider glibc compatibility.
  3. `.github/workflows/etap-agent-evaluation.yml`: pinned to `ubuntu-22.04` for Python 3.10 legacy evaluation harness support.
  4. `.github/workflows/etap-infra-release.yml`: pinned to `ubuntu-22.04` for stable immutable release packaging toolchain.
  5. `.github/workflows/etap-boundary-tests.yml`: pinned to `ubuntu-22.04` for legacy electrical simulation sandbox libraries.

### IaC Deterministic Vendored Chart Policy (F6)

- In `.github/workflows/iac-validation.yml`, Helm dependency resolution strictly executes `helm dependency build` with `continue-on-error: false`.
- All subchart archives are vendored directly in `helm/etap-ai/charts/` (e.g. `redis-19.0.2.tgz`, SHA-256 digest `e2ffc36e24efc399cb65764bf3d903a541cee14dbcc480279f1b6eff16ba2e9f` matching `Chart.lock`).
- Offline builds run deterministically without pulling unverified remote charts during CI/CD.

### Release & Deployment Parity Policy (F4, F5, F9, Gate 7-C)

1. **Tag-Only Provenance Deployment via `git archive`**: Production and staging deployments must only be executed from immutable release tags. `scripts/deploy_to_hf_space.py` directly executes `git archive --format=tar {deploy_ref}` to extract only version-controlled files, eliminating accidental inclusion of untracked local developer files. Release audit documentation and changelogs must be committed to `main` *prior* to tagging.
2. **Universal LF Line-Ending Normalization (Gate 7-C)**: To prevent line ending divergence between Windows and Linux environments, the deploy script explicitly normalizes all text files to LF (`\n`) prior to committing to Space git repositories. This ensures that both Staging and Production Spaces produce identical tree hashes (`git rev-parse HEAD^{tree}`).
3. **Synchronized DEPLOY_SHA Record**: Deploy scripts (`scripts/deploy_to_hf_space.py`) write `DEPLOY_SHA` into both the staged build and the repository root (`repo_root / "DEPLOY_SHA"`). The deployed SHA is committed back to `origin/main` (`chore(release): record deployed sha {sha}`), guaranteeing that `origin/main` always records what is live on production and staging spaces.
4. **Runtime Artifact Exclusion (F9)**: Runtime and test artifacts (`data/results/`, `data/etap_exports/`, `data/skills/`, and SQLite `*.db*` files) are strictly excluded from Space deployments. The deploy script provisions a pristine `data/` directory containing only `.gitkeep` to satisfy Dockerfile build constraints without polluting Space git history.
5. **Dynamic Deployment Commit Labeling (F5)**: Deploy scripts extract the release version dynamically from `VERSION` and detect the environment target from `SPACE_REPO`, generating standard conventional commits (`deploy(prod): release {sha} (v{VERSION})` or `deploy(staging): release {sha} (v{VERSION})`).
6. **Space README Synchronization**: `README.hf.md` (containing YAML frontmatter metadata for Hugging Face Spaces) is extracted and copied to `README.md` in the Space repository root, ensuring Space metadata and badges reflect the canonical release version.

### Canonical Gate Chain Pipeline

| Stage | Gate | Tools / Commands | Failure Policy |
|---|---|---|---|
| 1 | **Lint** | `pnpm run lint` (`tsc --noEmit`, ESLint) | Fail-closed (Blocks PR) |
| 2 | **TypeCheck** | `pnpm exec tsc --noEmit` | Fail-closed (Blocks PR) |
| 3 | **Unit Tests** | `vitest`, `pytest` | Fail-closed (Blocks PR) |
| 4 | **IaC Validation** | `helm lint`, `helm dependency build`, `helm template`, `kubeconform`, `terraform fmt`, `terraform validate`, `tflint`, `tfsec` | Fail-closed (Blocks PR) |
| 5 | **Security Scans** | Secret detection, Dependabot, Trivy container audit | Non-blocking advisory / Security Gate |
| 6 | **Release Gate** | Byte-identical verification, live smoke acceptance | Mandatory before tag deployment |

---

## Task 10: Operational Hygiene & Platform Resiliency Backlog (F-R10-7, Gate 11-F)

### 1. SPA Unknown Asset 404 Routing
- **Problem**: When a client requests an outdated or non-existent static bundle file (e.g. `GET /assets/index-old.js`), the FastAPI static/SPA fallback serves the SPA `index.html` shell with HTTP 200 instead of a clean HTTP 404 Not Found. This can cause client-side script execution syntax errors (`Uncaught SyntaxError: Unexpected token '<'`).
- **Remediation**: Configure `StaticFiles` route handlers in `hf-space/app.py` and `engineering_service.py` to intercept requests under `/assets/` and explicitly return HTTP 404 for missing asset filenames, preserving HTML5 history routing only for non-asset browser navigation.

### 2. Rate-Limiting Header Standardization (Retry-After)
- **Problem**: In automated testing against direct endpoints, rate-limiting handlers emit `Retry-After: 300` headers on HTTP 429 Too Many Requests responses. Edge proxies and reverse-proxy layers may omit or normalize custom rate-limit headers.
- **Remediation**: Standardize rate-limiting middleware to emit RFC 6585 compliant `Retry-After` and `X-RateLimit-*` headers universally across direct, edge, and staging deployments.

### 3. Production Database Hygiene & QA Account Retention
- **Problem**: Repeated post-deployment smoke tests and acceptance suites create test accounts (e.g. `qa_ga_*`, `user_*`, `smoke_*`) in the database.
- **Remediation**: Establish an automated retention policy and periodic maintenance script (`scripts/maintenance/cleanup_qa_accounts.py`) to purge unverified test accounts older than 7 days that possess no saved engineering projects, maintaining production database cleanliness and performance.

---

## Revision History

| Rev | Date | Author | Change |
|-----|------|--------|--------|
| 1.0 | 2026-07-08 | AI Assistant (V143) | Initial runbook — 3 operational tasks documented with step-by-step procedures, troubleshooting, and templates. |
| 1.1 | 2026-11-22 | AI Assistant (Launch Closure Round 3) | Added Task 4: In-Memory Token Store & Multi-Replica Operations Runbook (P2-1). |
| 1.2 | 2026-11-22 | AI Assistant (Launch Closure Round 4) | Added Task 5: Initial Administrator Bootstrap (F5) and Task 6: Resend Key Rotation & Domain Verification (F8). |
| 1.3 | 2026-11-22 | AI Assistant (Launch Closure Round 5) | Added Task 7: Database Backup & Restore Drill, Task 8: UptimeRobot Specs, Task 9: CI Gate Chain & Runner Standards (G-B, G-E). |
| 1.4 | 2026-11-24 | AI Assistant (Launch Closure Round 6) | Updated Task 9: Documented 5 approved ubuntu-22.04 runner exceptions, deterministic vendored Helm chart policy (F6), DEPLOY_SHA parity policy (F4), dynamic deploy messages (F5), and data/ artifact exclusion (F9). |
| 1.5 | 2026-11-24 | AI Assistant (Pre-Launch Round 7) | Updated Task 9: Added git archive release provenance deployment, universal LF line-ending normalization for Space tree hash parity, and Space README synchronization (Gate 7-C). |
| 1.6 | 2026-11-24 | Platform Release Engineer (Round 11) | Added Task 10: Operational Hygiene & Platform Resiliency Backlog (assets 404, Retry-After header, QA accounts hygiene per Gate 11-F / F-R10-7). |
