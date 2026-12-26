# AhmedETAP - Deployment Guide

## Overview

This guide provides step-by-step instructions for deploying the AhmedETAP in production environments.

## Prerequisites

### System Requirements

**Minimum:**
- OS: Windows 10/11 (for ETAP integration) or Linux/macOS (calculations only)
- CPU: 4 cores
- RAM: 8 GB
- Storage: 20 GB
- Python: 3.12+ (tested on Python 3.12 & 3.13)
- Node.js: 20+

**Recommended:**
- OS: Windows Server 2019/2022 or Ubuntu 24.04 LTS
- CPU: 8+ cores
- RAM: 32 GB
- Storage: 100 GB SSD
- Python: 3.13
- Node.js: 22+

### Software Dependencies

1. **ETAP Software** (optional, for ETAP automation)
   - ETAP v12.0 or later
   - Valid ETAP license
   - COM automation enabled

2. **Python Packages**
   ```bash
   pip install -r requirements.txt
   ```

3. **Node.js Packages**
   ```bash
   pnpm install
   ```

## Installation Steps

### Step 1: Clone Repository

```bash
git clone https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-.git
cd ETAP-AI-WORK-
```

### Step 2: Configure Environment

2.1. Copy environment template:
    ```bash
    cp .env.example .env
    ```

2.2. Generate secure JWT key:
    ```python
    python -c "import secrets; print(secrets.token_hex(32))"
    ```

2.3. Edit `.env` file with your configuration:
   ```env
   # API Keys
   OPENAI_API_KEY=sk-your-openai-key
   LANGWATCH_API_KEY=sk-lw-your-key
   SMITHERY_API_KEY=your-smithery-api-key-here

   # JWT Authentication
   JWT_SECRET_KEY=generate-a-secure-random-key-here

   # Database
   DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/etap_db

   # ETAP Configuration (Windows only)
   ETAP_INSTALL_PATH=C:\ETAP 210
   ETAP_VERSION=21.0

   # Security Settings
   ENGINEERING_SERVICE_API_KEY=your-secure-service-key
   MAX_REQUESTS_PER_MINUTE=100
   TOKEN_EXPIRY_HOURS=8
   ```

#### Production Database Requirement (HF Space & Cloud Deployments)

> [!IMPORTANT]
> **Production Database Requirement:**
> In production environments (including Hugging Face Spaces with `ENVIRONMENT=production`), `DATABASE_URL` must point to a persistent PostgreSQL instance (e.g., `postgresql+asyncpg://user:password@host:5432/dbname`).
>
> Running production on ephemeral SQLite is strictly prohibited by the fail-closed security guard (`api/config_prod.py`) and will abort startup unless the explicit operational escape hatch `ALLOW_SQLITE_IN_PROD=true` is set.
>
> **OWNER ACTION:** In the Hugging Face Space settings, set `DATABASE_URL` as a Space secret pointing to a managed PostgreSQL database (e.g., Supabase, Neon, AWS RDS). Note that running on ephemeral SQLite wipes all users, projects, and study versions on every container restart or rebuild.

#### Deployment Topology & Redis Configuration

> [!NOTE]
> **Deployment Topology & Redis Requirements:**
> - `DEPLOYMENT_TOPOLOGY=single_replica` (Default for single-instance environments like Hugging Face Spaces):
>   Redis (`REDIS_URL`) is **optional**. Rate limiting and execution state fallback to robust in-memory stores safely bounded to the single container instance.
> - `DEPLOYMENT_TOPOLOGY=cluster` or `multi_replica` (Multi-pod Kubernetes / clustered deployments):
>   Redis (`REDIS_URL`) is **mandatory (fail-closed)**. Distributed state management, cross-pod rate limiters, and idempotency locks strictly require an active Redis instance. Startup will abort if `REDIS_URL` is omitted.


### Step 3: Install Python Dependencies

```bash
# Create virtual environment (recommended)
python -m venv venv

# Activate virtual environment
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### Step 4: Install Node.js Dependencies

```bash
# Install pnpm if not already installed
npm install -g pnpm

# Install dependencies
pnpm install
```

### Step 5: Build TypeScript Components

```bash
# Build Mastra agents
pnpm build
```

### Step 6: Run Validation Tests

```bash
# Run Python validation suite
python validation_suite.py

# Run unit tests
pytest tests/unit_tests.py -v --cov=.

# Run TypeScript tests
pnpm test
```

### Step 7: Start Services

#### Option A: Development Mode

```bash
# Terminal 1: Start Python backend
python main.py

# Terminal 2: Start Mastra dev server
pnpm dev
```

#### Option B: Production Mode

```bash
# Start with PM2 process manager
npm install -g pm2

# Start Python service
pm2 start main.py --name etap-backend --interpreter python

# Start Node.js service
pm2 start npm --name etap-frontend -- start

# Monitor services
pm2 monit
```

### Step 8: Configure Firewall

Open required ports:
- **Port 3000**: Mastra API server
- **Port 8000**: Python calculation engine (if exposed)
- **Port 5432**: PostgreSQL (if using external database)

```bash
# Example for UFW (Linux)
sudo ufw allow 3000/tcp
sudo ufw allow 8000/tcp
sudo ufw enable
```

### Step 9: Setup SSL/TLS (Production)

For HTTPS, configure reverse proxy with SSL:

**Nginx Configuration:**
```nginx
server {
    listen 443 ssl http2;
    server_name etap.yourdomain.com;

    ssl_certificate /etc/letsencrypt/live/etap.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/etap.yourdomain.com/privkey.pem;

    location / {
        proxy_pass http://localhost:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### Step 10: Initialize Database

```bash
# If using persistent storage
python scripts/init_database.py

# Create admin user
python scripts/create_admin.py --username admin --email admin@company.com
```

## Docker Deployment

### Dockerfile

Create `Dockerfile`:

```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

# Install pnpm
RUN npm install -g pnpm

# Copy Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Install Node.js dependencies
RUN pnpm install && pnpm build

# Expose port
EXPOSE 3000

# Start application
CMD ["pnpm", "start"]
```

### Docker Compose

The repo ships a `docker-compose.yml` with the following services:

| Service                | Image / Build                        | Port  | Profile(s)              | Purpose                                  |
|------------------------|--------------------------------------|-------|-------------------------|------------------------------------------|
| `etap-platform`        | `Dockerfile`                         | 3000  | always on               | Main Mastra/Worker platform              |
| `engineering-service`  | `Dockerfile.engineering-service`     | 8000  | `engineering`, `full`   | Python FastAPI for real engineering studies |
| `etap-worker`          | `Dockerfile.windows-worker`          | 8081  | `full`, `windows`       | Windows ETAP COM automation              |
| `redis`                | `redis:7-alpine`                     | 6379  | always on               | Cache + sessions                         |
| `nginx`                | `nginx:alpine`                       | 80/443| `production`            | Reverse proxy + TLS                      |
| `prometheus`           | `prom/prometheus:v2.51.0`            | 9090  | `full`, `monitoring`    | Metrics collection                       |
| `grafana`              | `grafana/grafana:latest`             | 3001  | `monitoring`            | Dashboards                               |
| `rabbitmq`             | `rabbitmq:3-management`              | 5672/15672 | `full`             | Optional async queue                     |
| `postgres`             | `postgres:15-alpine`                 | 5432  | `full`                  | Optional persistent storage              |

#### Engineering Service

The Engineering Service is a **Linux Python 3.11+ container** built from
`Dockerfile.engineering-service` and serving FastAPI on port 8000. The Worker
(or any HTTP client) calls it to run real engineering studies — load flow,
short circuit, arc flash, harmonic analysis, OPF, protection coordination,
and motor starting — via the `/api/v1/studies/run` endpoint.

**Start it explicitly** (it's off by default):

```bash
docker compose --profile engineering up -d
```

**Or start the entire stack including it:**

```bash
docker compose --profile full up -d
```

**Configuration** (`.env.engineering-service` or environment):

| Variable                              | Default         | Notes                                       |
|---------------------------------------|-----------------|---------------------------------------------|
| `ENGINEERING_SERVICE_PORT`            | `8000`          | Host port mapped to container 8000         |
| `ENGINEERING_SERVICE_CORS_ORIGINS`    | `*`             | Comma-separated; tighten in production      |
| `ENGINEERING_SERVICE_MAX_BODY_SIZE`   | `1048576`       | 1 MiB body cap                              |
| `ENGINEERING_SERVICE_API_KEY`         | *(empty)*       | If set, clients must send `x-api-key`      |
| `ENGINEERING_CPU_LIMIT`               | `2.0`           | Compose CPU limit                           |
| `ENGINEERING_MEMORY_LIMIT`            | `4G`            | Compose memory limit                        |

**Health check:** `curl http://localhost:8000/health` → 200.

**Wiring the Worker to it:** after starting the service, set
`ENGINEERING_SERVICE_URL` as a wrangler secret:

```bash
./scripts/set-engineering-service-url.sh http://etap-engineering-service:8000
```

(The service is reachable from the Worker at the compose-internal hostname
`http://etap-engineering-service:8000` when both containers are on the same
`etap-network`. For external / production traffic, use the public URL of the
host or a tunnel.)

#### Standard profiles

Deploy with Docker Compose:

```bash
# Minimal (just the platform + redis)
docker compose up -d

# Include the engineering service
docker compose --profile engineering up -d

# Everything (engineering + ETAP Windows worker + prometheus + rabbitmq + postgres)
docker compose --profile full up -d

# Stop everything
docker compose --profile full down
```

## One-Click Public Deployment

The Engineering Service can be deployed to a public URL on **Fly.io**, **Render**,
or **Railway** without a local tunnel. The repo ships a pre-built, multi-arch
image on GHCR and a one-command wrapper script.

### 0. Push the multi-arch image to GHCR

```bash
export GITHUB_TOKEN=<token-with-write:packages>
export GITHUB_ACTOR=<github-username>

# linux/amd64,linux/arm64, tagged :latest and :sha-<short>
./scripts/docker_build.sh \
    --service engineering-service \
    --multiarch \
    --push
```

Image name format: `ghcr.io/<owner>/<repo>/etap-engineering-service:<tag>`,
auto-derived from `GHCR_REPOSITORY` / `GITHUB_REPOSITORY` / `git remote`.

For QEMU-backed multi-arch builds, set up a `docker-container` buildx builder
once (the script will warn if it's not the active builder):

```bash
docker buildx create --name etap-multiarch --driver docker-container --use
```

### 1. Fly.io (one command, real CLI)

```bash
# Install flyctl: https://fly.io/docs/hands-on/install-flyctl/
./scripts/deploy-engineering-service.sh fly etap-eng-prod --region iad
```

The script creates the app in your org, sets `ENGINEERING_SERVICE_API_KEY`
as a Fly secret if `$ENGINEERING_SERVICE_API_KEY` is set, configures
`fly.toml` to point at your GHCR image, and runs `fly deploy`.
You'll get a public URL like `https://etap-eng-prod.fly.dev`.

### 2. Render (one-click button)

The repo supports Render Blueprints (`render.yaml`). Click:

```
https://render.com/deploy?repo=https://github.com/ahmdelbaz28/my-awesome-agent
```

…or run:

```bash
./scripts/deploy-engineering-service.sh render
```

…and follow the prompt. The first build hits GHCR for the pre-built image;
`autoDeploy: false` keeps Render from rebuilding on every push.

### 3. Railway (one command)

```bash
# Install: https://docs.railway.com/guides/cli
./scripts/deploy-engineering-service.sh railway
```

The wrapper initializes the project (if needed), sets
`ENGINEERING_SERVICE_API_KEY` as a variable, deploys from the GHCR image,
and generates a public domain.

### 4. All three at once

```bash
./scripts/deploy-engineering-service.sh all --tag v1.2.3
```

…deploys (or attempts) Fly, Render, and Railway in sequence and prints the
public URL of each.

### 5. Wire the Worker to the new public URL

Whichever platform you used, set the resulting URL on the Worker:

```bash
# Example for Fly
./scripts/set-engineering-service-url.sh https://etap-eng-prod.fly.dev

# Then verify the Worker sees it as healthy
curl -s https://ahmed-etap.ahmdelbaz28.workers.dev/health | jq .engineeringService
# → { "healthy": true, "url": "https://etap-eng-prod.fly.dev", ... }
```

### Cost / sizing

| Platform | Cheapest tier that fits | RAM   | Notes |
|----------|--------------------------|-------|-------|
| Fly.io   | `shared-cpu-1x`, 1 GB    | 1 GB  | Auto-rollback on failed deploys; health checks on `/health` |
| Render   | `starter`                | 512 MB| Cold starts on free/starter; autoDeploy off so you control releases |
| Railway  | default                  | 512 MB| Pay-per-second; perfect for dev / occasional compute |

## Kubernetes Deployment

### Create Kubernetes Manifests

**deployment.yaml:**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: etap-platform
spec:
  replicas: 3
  selector:
    matchLabels:
      app: etap-platform
  template:
    metadata:
      labels:
        app: etap-platform
    spec:
      containers:
      - name: etap-platform
        image: your-registry/etap-platform:latest
        ports:
        - containerPort: 3000
        env:
        - name: OPENAI_API_KEY
          valueFrom:
            secretKeyRef:
              name: etap-secrets
              key: openai-api-key
        resources:
          requests:
            memory: "2Gi"
            cpu: "1000m"
          limits:
            memory: "4Gi"
            cpu: "2000m"
---
apiVersion: v1
kind: Service
metadata:
  name: etap-platform-service
spec:
  selector:
    app: etap-platform
  ports:
  - port: 80
    targetPort: 3000
  type: LoadBalancer
```

Apply manifests:

```bash
kubectl apply -f deployment.yaml
kubectl get pods
kubectl get services
```

## Monitoring & Observability

### Setup Logging

Configure structured logging in `.env`:

```env
LOG_LEVEL=INFO
LOG_FORMAT=json
LOG_FILE=/var/log/etap-platform/app.log
```

### Metrics Collection

Install Prometheus and Grafana:

```bash
# Add Prometheus Helm repo
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts

# Install Prometheus
helm install prometheus prometheus-community/kube-prometheus-stack
```

### Health Checks

The platform exposes health check endpoints:

- `GET /health`: Basic health check
- `GET /health/detailed`: Detailed system status
- `GET /metrics`: Prometheus metrics

## Backup & Disaster Recovery

### Automated Backups

Create backup script `scripts/backup.sh`:

```bash
#!/bin/bash
BACKUP_DIR="/backups/etap-platform"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

# Backup database
cp data/mastra.db "$BACKUP_DIR/mastra_$TIMESTAMP.db"

# Backup projects
tar -czf "$BACKUP_DIR/projects_$TIMESTAMP.tar.gz" projects/

# Backup configurations
tar -czf "$BACKUP_DIR/config_$TIMESTAMP.tar.gz" .env prompts/

# Keep only last 30 days of backups
find $BACKUP_DIR -type f -mtime +30 -delete

echo "Backup completed: $TIMESTAMP"
```

Schedule with cron:

```cron
0 2 * * * /path/to/scripts/backup.sh
```

### Restore from Backup

```bash
# Stop services
pm2 stop all

# Restore database
cp /backups/etap-platform/mastra_20260604_020000.db data/mastra.db

# Restore projects
tar -xzf /backups/etap-platform/projects_20260604_020000.tar.gz

# Start services
pm2 start all
```

## Security Hardening

### 1. Enable Authentication

Ensure JWT authentication is enabled:

```env
JWT_SECRET_KEY=<strong-random-key>
TOKEN_EXPIRY_HOURS=8
```

### 2. Configure CORS

In `src/mastra/index.ts`:

```typescript
cors: {
  origin: ['https://yourdomain.com'],
  credentials: true
}
```

### 3. Rate Limiting

Configure rate limits in security framework:

```python
rate_limiter = RateLimiter(max_requests=100, window_seconds=60)
```

### 4. Input Validation

All inputs are validated by `InputValidator` class. Never disable validation.

### 5. Secrets Management

Use HashiCorp Vault or AWS Secrets Manager for production:

```bash
# Store secrets in Vault
vault kv put secret/etap-platform openai_api_key=sk-...
vault kv put secret/etap-platform jwt_secret_key=...
```

#### Required HMAC keys (audit 2026-12 — mandatory in staging & production)

| Secret | Purpose | Failure mode when missing |
| --- | --- | --- |
| `AUDIT_HMAC_KEY` | Keyed HMAC over the security-audit hash chain (`core/security_logging.py`) | Chain degrades to keyless SHA-256 — tamper-evidence becomes forgeable; runtime logs a loud warning |
| `PE_STAMP_HMAC_KEY` | Keyed HMAC over "PE REGULATORY CERTIFICATION" seals (`api/pe_stamp.py`) | **Signing fails closed** (ValueError) — regulatory stamps cannot be issued; verification returns False |
| `JWT_SECRET_KEY` | Access/refresh token signing | Startup refuses (fail-closed guard in `api/dependencies.py`) |

```bash
# Generate strong keys
python -c "import secrets; print(secrets.token_hex(32))"
```

Set them as HF Space secrets (Settings → Variables and secrets) or Kubernetes
Secrets. Never commit them to the repository; rotate immediately if a value
ever appears in chat logs, CI fixtures or issue trackers.

## Performance Tuning

### Python Optimization

1. **Enable NumPy MKL:**
   ```bash
   pip uninstall numpy
   pip install intel-numpy
   ```

2. **Use multiprocessing for parallel calculations:**
   ```python
   from multiprocessing import Pool


   def parallel_load_flow(systems):
       with Pool(processes=4) as pool:
           results = pool.map(run_load_flow, systems)
       return results
   ```

### Node.js Optimization

1. **Cluster mode:**
   ```javascript
   const cluster = require('cluster');
   const numCPUs = require('os').cpus().length;

   if (cluster.isMaster) {
     for (let i = 0; i < numCPUs; i++) {
       cluster.fork();
     }
   }
   ```

2. **Enable compression:**
   ```typescript
   import compression from 'compression';
   app.use(compression());
   ```

## Troubleshooting

### Common Issues

**Issue 1: ETAP COM automation fails**
- Ensure ETAP is installed and licensed
- Check that pywin32 is installed: `pip install pywin32`
- Verify ETAP version compatibility (v12.0+)
- Run as administrator on Windows

**Issue 2: Memory errors with large systems**
- Increase Python memory limit
- Use sparse matrices for Ybus
- Enable garbage collection: `gc.collect()`

**Issue 3: Slow load flow convergence**
- Check for ill-conditioned systems
- Adjust tolerance: `tol=1e-8`
- Increase max iterations: `max_iter=200`

**Issue 4: Authentication failures**
- Verify JWT_SECRET_KEY is set
- Check token expiry
- Review user permissions

### Logs Location

- Python logs: `/var/log/etap-platform/python.log`
- Node.js logs: `/var/log/etap-platform/node.log`
- Audit logs: `security_audit.log`
- Mastra logs: `.mastra/logs/`

### Support Contacts

- Technical Support: support@yourcompany.com
- Emergency: +1-XXX-XXX-XXXX
- Documentation: https://docs.yourcompany.com/etap-platform

## Maintenance Procedures

### Regular Maintenance Tasks

**Daily:**
- Check system health: `curl http://localhost:3000/health`
- Review error logs
- Monitor disk space

**Weekly:**
- Run validation suite: `python validation_suite.py`
- Update dependency audit: `pnpm audit`
- Review security logs

**Monthly:**
- Apply security patches
- Rotate API keys
- Test backup restoration
- Performance benchmarking

### Upgrade Procedure

1. **Backup current installation:**
   ```bash
   ./scripts/backup.sh
   ```

2. **Pull latest code:**
   ```bash
   git pull origin main
   ```

3. **Update dependencies:**
   ```bash
   pip install -r requirements.txt --upgrade
   pnpm install
   ```

4. **Run migrations:**
   ```bash
   python scripts/migrate.py
   ```

5. **Restart services:**
   ```bash
   pm2 restart all
   ```

6. **Verify functionality:**
   ```bash
   python validation_suite.py
   pytest tests/
   ```

## GIS & ETAP COM SDK Configuration

### 1. Remote ETAP Windows Worker
Since the ETAP COM automation API requires a Windows host with a licensed installation of ETAP, remote Linux servers (such as Docker, Fly.io, or Hugging Face Spaces) route study computations to a remote Windows worker host running the FastAPI service `etap_worker_service.py`.

#### Setup Windows Worker:
1. Ensure ETAP is installed and licensed on the Windows machine.
2. Set environment variables:
   ```cmd
   set ETAP_INSTALL_PATH=C:\Program Files\ETAP
   set ETAP_VERSION=19.0
   set ETAP_WORKER_PORT=8081
   set ETAP_WORKER_API_KEY=your-secure-shared-key
   ```
3. Run the Windows Worker:
   ```bash
   python etap_integration/etap_worker_service.py
   ```

#### Connect Linux Platform to Windows Worker:
Configure the following env vars in the main Linux service (Docker / Hugging Face):
```env
USE_ETAP=true
ETAP_WORKER_URL=http://<windows-host-ip>:8081
ETAP_WORKER_API_KEY=your-secure-shared-key
```

#### Worker Authentication (Bearer JWT-only):
The worker accepts a single header shape on all endpoints:
`Authorization: Bearer <JWT-token>`. The transitional static key was removed
per security audit run-4. Callers are strictly validated against the RBAC
authorization manager; permissions are mapped from the requested study type.


---

### 2. GIS Integration & QGIS Setup
The GIS Integration module supports loading QGIS project files (`.qgs`) and ArcGIS layers using native Python bindings.

#### Production Linux Setup (Native QGIS Python SDK):
To use the real QGIS Provider inside a Linux production container:
```bash
sudo apt-get update
sudo apt-get install -y qgis python3-qgis xvfb
```

#### Cross-Platform Sandbox Fallback (Mock GIS):
If running in a Docker container or HF Space without local QGIS binaries installed, configure the system to fall back to the simulated high-fidelity provider:
```env
USE_MOCK_GIS=true
GIS_PROVIDER=mock
```
This enables `MockGISProvider` to generate high-fidelity simulated power grids, feeders, and GIS layers located in Cairo, Egypt, without throwing execution errors.

---

## Compliance & Certification

### Industry Standards

The platform complies with:
- IEEE 519-2022: Harmonic Control
- IEEE 1584-2018: Arc Flash Hazard Calculations
- IEC 60909: Short-Circuit Currents
- IEC 60255: Protection Relays
- NFPA 70E: Electrical Safety

### Audit Trail

All actions are logged to `security_audit.log` with:
- Timestamp
- User ID
- Action performed
- Success/failure status
- IP address

### Data Privacy

- No personal data stored without consent
- GDPR-compliant data handling
- Encryption at rest and in transit
- Right to deletion supported

---

**Last Updated:** 2026-06-04  
**Version:** 1.0.0  
**Maintained By:** Engineering Team
