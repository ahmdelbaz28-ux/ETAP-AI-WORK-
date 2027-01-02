# =============================================================================
# ETAP AI — Hugging Face Spaces Production Dockerfile (lightweight)
# =============================================================================
# Uses hf-space/app.py as the single entry point — NOT engineering_service.py.
# engineering_service.py requires Redis, Celery, opentelemetry, etc. which
# are too heavy for HF Spaces cpu-basic hardware.
#
# HF Spaces requirements:
#   - Port 7860 exposed
#   - Non-root user (UID 1000)
#   - /tmp is the only writable directory
#   - HEAD / must return 200
# =============================================================================

FROM python:3.13-slim

LABEL maintainer="Eng. Ahmed Elbaz <ahmdelbaz28@gmail.com>"
LABEL description="AhmedETAP — Enterprise Engineering Intelligence Platform (HF Space)"
LABEL version="2.4.2"
LABEL build.rebuild="full"

WORKDIR /app

# System dependencies + create non-root user in a single RUN
# SonarCloud docker:S7031: merged consecutive RUN instructions to reduce layers
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl g++ gcc \
    libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 \
    libcairo2 libcups2 libdrm2 libgbm1 libnspr4 libnss3 \
    libpango-1.0-0 libxcomposite1 libxdamage1 libxfixes3 \
    libxkbcommon0 libxrandr2 \
    tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 user \
    && mkdir -p /app /tmp/cache /tmp/logs /tmp/data /tmp/cua_audit \
    && chown -R user:user /app /tmp

# Python dependencies — lightweight subset (no ML, no Celery, no Redis).
# requirements.hf.txt is version-locked (~=) so this install can stay
# binary-only (SonarCloud docker:S8544).
# NOTE: pre-commit hooks are NOT installed in the Docker image.
COPY hf-space/requirements.hf.txt /tmp/requirements.hf.txt
RUN pip install --no-cache-dir --only-binary :all: --upgrade pip==25.0.1 && \
    pip install --no-cache-dir --only-binary :all: \
        --default-timeout 100 --retries 5 \
        --requirement /tmp/requirements.hf.txt

# Install Chromium for Playwright (BrowserCUAExecutor — headless CUA on HF Space).
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN playwright install chromium && \
    chmod -R 755 /ms-playwright && \
    chown -R user:user /ms-playwright

# Application code — copy only what hf-space/app.py needs
# Source files owned by root (read-only) for security.
COPY --chown=root:root --chmod=go-w hf-space/app.py /app/app.py
COPY --chown=root:root --chmod=go-w compat.py /app/compat.py
COPY --chown=root:root --chmod=go-w agents/ /app/agents/
# NOTE: skills/ is NOT copied to the HF Space Docker image.
COPY --chown=user:user prompts/ /app/prompts/
COPY --chown=user:user prompts.json /app/prompts.json
COPY --chown=user:user core_model/ /app/core_model/
COPY --chown=user:user core/ /app/core/
COPY --chown=user:user engine/ /app/engine/
COPY --chown=user:user load_flow/ /app/load_flow/
COPY --chown=user:user fault_analysis/ /app/fault_analysis/
COPY --chown=user:user third_party/arcflash/ /app/third_party/arcflash/
COPY --chown=user:user coordination/ /app/coordination/
COPY --chown=user:user contingency/ /app/contingency/
COPY --chown=user:user motor_starting/ /app/motor_starting/
COPY --chown=user:user curves/ /app/curves/
COPY --chown=user:user relays/ /app/relays/
COPY --chown=user:user network_solver/ /app/network_solver/
COPY --chown=user:user contracts/ /app/contracts/
COPY --chown=user:user etap_integration/ /app/etap_integration/
COPY --chown=user:user scripts/ /app/scripts/
COPY --chown=user:user scada_model/ /app/scada_model/
COPY --chown=user:user scada_protocols/ /app/scada_protocols/
COPY --chown=user:user services/ /app/services/
COPY --chown=user:user api/ /app/api/
COPY --chown=user:user utils/ /app/utils/
COPY --chown=user:user ai_context_engine/ /app/ai_context_engine/
COPY --chown=user:user integrations/ /app/integrations/
COPY --chown=user:user visualization/ /app/visualization/
COPY --chown=user:user reporting/ /app/reporting/
COPY --chown=user:user digital_twin/ /app/digital_twin/
COPY --chown=user:user cad_bim/ /app/cad_bim/
COPY --chown=user:user scada/ /app/scada/
COPY --chown=user:user security/ /app/security/
COPY --chown=user:user gis_integration/ /app/gis_integration/
COPY --chown=user:user adms_control/ /app/adms_control/
COPY --chown=user:user ml/ /app/ml/
# Email templates (templates/emails/*.html) — required by services/email_service.py
# at /app/templates/emails/. Without them every signup attempt logs
# email_template_missing and the welcome email fails closed.
COPY --chown=user:user templates/ /app/templates/
# autodesk_connector — lightweight assertion-layer package (pydantic/requests only).
# EngineeringAssertionLayer degrades with a warning when it is missing.
COPY --chown=user:user autodesk_connector/ /app/autodesk_connector/
# context_fabric/ is imported lazily by api/context_engine.py
# (context_fabric.fabric / context_fabric.providers). Without it the
# context-retrieval endpoints fail at request time inside the image.
COPY --chown=user:user context_fabric/ /app/context_fabric/
COPY --chown=user:user copilot/ /app/copilot/
COPY --chown=user:user data/ /app/data/
COPY --chown=user:user VERSION UI_BUILD_FINGERPRINT DEPLOY_SHA* /app/
COPY --chown=user:user config/ /app/config/
COPY --chown=user:user alembic.ini /app/alembic.ini
COPY --chown=user:user migrations/ /app/migrations/

# ETAP User Guide corpus (H6 — authoritative retrieval with chapter/page citations).
# Only the CODE ships from the repository: the proprietary guide text is fetched at
# build time from a PRIVATE HF dataset through the HF_CORPUS_TOKEN build secret
# (etap_user_guide/fetch_corpus.py; every shard is SHA-256 verified). Without the
# secret (local / CI builds) the corpus is not deployed and the platform reports
# corpus_not_deployed honestly. ETAP_GUIDE_CORPUS_REPO is a Space variable (build-arg).
ARG ETAP_GUIDE_CORPUS_REPO="ahmdelbaz28/etap-user-guide-corpus"
COPY --chown=user:user etap_user_guide/ /app/etap_user_guide/
RUN --mount=type=secret,id=HF_CORPUS_TOKEN,required=false \
    python /app/etap_user_guide/fetch_corpus.py --dest /app/etap_user_guide/index \
        --repo "$ETAP_GUIDE_CORPUS_REPO" --token-file /run/secrets/HF_CORPUS_TOKEN \
    && chown -R user:user /app/etap_user_guide

# UI static files (Vite-built React app, served at root / by app.py)
# Build the UI first: cd ui && npm run build && cp -r dist ../ui-dist/
# If ui-dist/ is not available, create empty placeholder (UI served from HF Space URL instead)
RUN mkdir -p /app/ui-dist
COPY --chown=user:user ui-dist/ /app/ui-dist/

# Environment — runtime configuration (NOT secrets).
ENV PORT=7860
ENV HOST=0.0.0.0
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app
ENV MPLCONFIGDIR=/tmp/cache
ENV XDG_CACHE_HOME=/tmp/cache
ENV HF_HOME=/tmp/cache
ENV NUMBA_CACHE_DIR=/tmp/cache

# Database configuration — in production, DATABASE_URL must be provided via environment secrets (PostgreSQL)
# Note: DATABASE_URL is not set here to avoid masking missing Space secrets at startup.

# Environment mode (not a secret)
ENV ENVIRONMENT=staging

# Deployment topology: Redis is optional in single_replica and required in cluster/multi_replica
ENV DEPLOYMENT_TOPOLOGY=single_replica

# Redis URL — optional in single_replica topology; required for cluster/multi_replica.
ENV REDIS_URL=

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["curl", "-f", "http://localhost:7860/healthz"]

EXPOSE 7860

# Use numeric UID (1000) per HF Spaces recommendation
USER 1000

# Single-worker default for single_replica topology prevents in-memory rate-limiter bucket drift
CMD ["gunicorn", "-w", "1", "-k", "uvicorn.workers.UvicornWorker", "--bind", "0.0.0.0:7860", "--timeout", "120", "--keep-alive", "5", "--max-requests", "1000", "--max-requests-jitter", "100", "app:app"]
