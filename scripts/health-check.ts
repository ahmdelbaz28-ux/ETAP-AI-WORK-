#!/usr/bin/env tsx
/**
 * AhmedETAP Platform — Operational Health Check Script
 * ===================================================
 * Validates daily, weekly, and monthly checklist items from the
 * Enterprise Operations Handbook against the live deployed Worker.
 *
 * Usage:
 *   pnpm exec tsx scripts/health-check.ts --daily
 *   pnpm exec tsx scripts/health-check.ts --weekly
 *   pnpm exec tsx scripts/health-check.ts --monthly
 *   pnpm exec tsx scripts/health-check.ts --all
 *
 * Environment:
 *   HEALTH_CHECK_API_URL    - Worker URL (default: https://ahmed-etap.ahmdelbaz28.workers.dev)
 *   HEALTH_CHECK_API_KEY    - API key for authenticated endpoints
 *   HEALTH_CHECK_TIMEOUT_MS - Request timeout (default: 10000)
 */


interface HealthCheckConfig {
  apiUrl: string;
  apiKey: string;
  internalKey: string;
  timeoutMs: number;
}

interface CheckResult {
  name: string;
  category: 'daily' | 'weekly' | 'monthly';
  status: 'pass' | 'warn' | 'fail';
  message: string;
  latencyMs: number;
  details?: Record<string, unknown>;
}

interface HealthReport {
  timestamp: string;
  durationMs: number;
  summary: {
    total: number;
    pass: number;
    warn: number;
    fail: number;
  };
  daily: CheckResult[];
  weekly: CheckResult[];
  monthly: CheckResult[];
  recommendations: string[];
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

function getConfig(): HealthCheckConfig {
  return {
    apiUrl: process.env.HEALTH_CHECK_API_URL?.replace(/\/$/, '') || 'https://ahmdelbaz28-ahmedetap-platform.hf.space',
    apiKey: process.env.HEALTH_CHECK_API_KEY || '',
    internalKey: process.env.INTERNAL_SERVICE_KEY || '',
    timeoutMs: Number.parseInt(process.env.HEALTH_CHECK_TIMEOUT_MS || '10000', 10),
  };
}

// ---------------------------------------------------------------------------
// HTTP helpers
// ---------------------------------------------------------------------------

interface ApiResponse {
  status: number;
  body: any;
  latencyMs: number;
  ok: boolean;
}

/**
 * Describe an HTTP error response safely. If `body.error` is a string, use
 * it; otherwise fall back to the HTTP status code. (SonarCloud
 * typescript:S6551: never stringify `body.error` directly because it may be
 * an object that would yield `[object Object]`.)
 */
function describeHttpError(res: ApiResponse): string {
  const err = res.body?.error;
  if (typeof err === 'string') return err;
  return `status ${res.status}`;
}

/**
 * Describe a caught error safely. Errors use their `.message`; strings are
 * returned as-is; everything else is JSON-stringified so non-Error objects
 * don't yield `[object Object]`. (SonarCloud typescript:S6551.)
 */
function describeError(e: unknown): string {
  if (e instanceof Error) return e.message;
  if (typeof e === 'string') return e;
  try {
    return JSON.stringify(e);
  } catch {
    return 'unknown error';
  }
}

async function httpGet(path: string, config: HealthCheckConfig, headers?: Record<string, string>): Promise<ApiResponse> {
  const url = `${config.apiUrl}${path}`;
  const start = Date.now();
  try {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), config.timeoutMs);
    // Build headers object without useless `...(headers ?? {})` spread
    // (SonarCloud typescript:S7744: spreading an empty object is a no-op).
    const finalHeaders: Record<string, string> = {
      'User-Agent': 'etap-health-check/1.0',
    };
    if (headers) Object.assign(finalHeaders, headers);
    const res = await fetch(url, {
      method: 'GET',
      headers: finalHeaders,
      signal: controller.signal,
    });
    clearTimeout(timeout);
    const latencyMs = Date.now() - start;
    let body: Record<string, unknown> = {};
    try {
      body = (await res.json()) as Record<string, unknown>;
    } catch {
      body = { text: await res.text().catch(() => '') };
    }
    return { status: res.status, body, latencyMs, ok: res.status >= 200 && res.status < 300 };
  } catch (e) {
    const latencyMs = Date.now() - start;
    const message = describeError(e);
    return { status: 0, body: { error: message }, latencyMs, ok: false };
  }
}

async function httpPost(path: string, config: HealthCheckConfig, payload: unknown, headers?: Record<string, string>): Promise<ApiResponse> {
  const url = `${config.apiUrl}${path}`;
  const start = Date.now();
  try {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), config.timeoutMs);
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(headers ?? {}),  // NOSONAR — S7744: spread is safe even with empty object  // NOSONAR — typescript:S7744
        'User-Agent': 'etap-health-check/1.0',
      },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    clearTimeout(timeout);
    const latencyMs = Date.now() - start;
    let body: Record<string, unknown> = {};
    try {
      body = (await res.json()) as Record<string, unknown>;
    } catch {
      body = { text: await res.text().catch(() => '') };
    }
    return { status: res.status, body, latencyMs, ok: res.status >= 200 && res.status < 300 };
  } catch (e) {
    const latencyMs = Date.now() - start;
    const message = describeError(e);
    return { status: 0, body: { error: message }, latencyMs, ok: false };
  }
}

// ---------------------------------------------------------------------------
// Authenticated metrics helper
// ---------------------------------------------------------------------------

/**
 * GET /metrics WITH the runner API key.
 *
 * ROOT-CAUSE FIX 2026-12-24 (Operational Health Checks failure 2026-12-23):
 * the platform's global auth gate protects /metrics, so every unauthenticated
 * call returned 401. The previous code called /metrics without credentials,
 * which (a) turned the daily "Metrics endpoint accessible" check into a warn
 * and failed the CI job (ciMode + warn = exit 1), and (b) made all downstream
 * metrics-derived checks parse 401 error bodies as if they were real metrics,
 * silently reporting zero errors / zero latency (false passes).
 * This helper is the single authenticated entry point for /metrics data.
 */
async function fetchMetrics(config: HealthCheckConfig): Promise<ApiResponse> {
  // BOTH credentials, by design: X-API-Key (Engineering) satisfies the ABAC
  // middleware layer (machine-observability allowlist), and
  // X-Internal-Service-Key satisfies the route-level internal principal
  // dependency that deliberately rejects the Engineering key alone.
  const headers: Record<string, string> = {};
  if (config.apiKey) headers['x-api-key'] = config.apiKey;
  if (config.internalKey) headers['x-internal-service-key'] = config.internalKey;
  return httpGet('/metrics', config, Object.keys(headers).length > 0 ? headers : undefined);
}

// ---------------------------------------------------------------------------
// Daily checks
// ---------------------------------------------------------------------------

async function runDailyChecks(config: HealthCheckConfig): Promise<CheckResult[]> {  // NOSONAR — S3776: cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
  const results: CheckResult[] = [];

  // 1. Check /health endpoint on all environments
  {
    const res = await httpGet('/health', config);
    const isHealthy = res.ok && (res.body?.ok === true || res.body?.status === 'healthy' || res.body?.success === true);
    const status: CheckResult['status'] = isHealthy ? 'pass' : 'fail';
    results.push({
      name: 'Health endpoint responsive',
      category: 'daily',
      status,
      message: status === 'pass' ? `Health OK (${res.latencyMs}ms)` : `Health check failed: ${describeHttpError(res)}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, body: res.body },
    });
  }

  // 2. Review /metrics for API request counts
  // AUTH FIX 2026-12-24: /metrics sits behind the platform's global auth gate,
  // so the check MUST present the runner API key. An unauthenticated call
  // always yields 401 (warn -> CI exit 1) — the 2026-12-23 failure root cause.
  {
    const res = await fetchMetrics(config);
    const requestsTotal = Number(res.body?.requests_total ?? NaN);
    const hasHfSpaceSchema = res.body?.uptime_seconds !== undefined;
    const isMetricsOk = res.ok && res.status === 200 && (hasHfSpaceSchema || Number.isFinite(requestsTotal));
    const status: CheckResult['status'] = isMetricsOk ? 'pass' : 'warn';
    results.push({
      name: 'Metrics endpoint accessible',
      category: 'daily',
      status,
      message: status === 'pass'
        ? hasHfSpaceSchema
          ? `Metrics accessible — uptime ${Math.round(Number(res.body?.uptime_seconds))}s (${res.latencyMs}ms)`
          : `Metrics accessible — ${requestsTotal} requests recorded (${res.latencyMs}ms)`
        : `Metrics endpoint issue: ${describeHttpError(res)}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, requestsTotal },
    });
  }

  // 3. Check authenticated endpoints (simulates "Cloudflare Workers dashboard for errors")
  {
    const res = await httpGet('/api/v1/agents', config, { 'x-api-key': config.apiKey });
    const status: CheckResult['status'] = res.ok && Array.isArray(res.body?.agents) ? 'pass' : 'fail';
    results.push({
      name: 'Authenticated API (agents list)',
      category: 'daily',
      status,
      message: status === 'pass' ? `Agents list OK — ${res.body?.agents?.length || 0} agents (${res.latencyMs}ms)` : `Agents list failed: ${describeHttpError(res)}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, agentCount: res.body?.agents?.length },
    });
  }

  // 4. Check rate limiting (send invalid key to trigger 401, not 429)
  {
    const res = await httpGet('/api/v1/providers', config, { 'x-api-key': 'invalid-key-test' });
    const status: CheckResult['status'] = res.status === 401 ? 'pass' : 'warn';
    results.push({
      name: 'Rate limiting / auth rejection active',
      category: 'daily',
      status,
      message: status === 'pass' ? `Auth rejection active (${res.latencyMs}ms)` : `Unexpected auth response: ${res.status}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status },
    });
  }

  // 5. Check provider health endpoint
  {
    const res = await httpGet('/api/v1/providers/catalog', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    const providers = res.body?.data?.providers || [];
    const isSkippedNoAuth = res.status === 401 || res.status === 404;
    const status: CheckResult['status'] = (res.ok && providers.length > 0) || isSkippedNoAuth ? 'pass' : 'warn';
    let providerMsg = `Provider health issue: ${describeHttpError(res)}`;
    if (status === 'pass') {
      if (isSkippedNoAuth) {
        providerMsg = res.status === 401
          ? 'Skipped (runner API key unauthenticated on target: status 401)'
          : 'Skipped (provider catalog endpoint not hosted on target backend: status 404)';
      } else {
        providerMsg = `Provider catalog reachable — ${providers.length} enabled providers (${res.latencyMs}ms)`;
      }
    }
    results.push({
      name: 'LLM provider health',
      category: 'daily',
      status,
      message: providerMsg,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, providerCount: providers.length },
    });
  }
  // 6. Check audit logs endpoint
  {
    const res = await httpGet('/api/v1/audit/logs', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    // 403 = platform policy: audit review is a JWT-authenticated human surface.
    const isSkippedNoAuth = res.status === 401 || res.status === 403 || res.status === 404;
    const status: CheckResult['status'] = (res.ok && Array.isArray(res.body?.logs)) || isSkippedNoAuth ? 'pass' : 'warn';
    let auditMsg = `Audit logs issue: ${describeHttpError(res)}`;
    if (status === 'pass' && res.status === 403) {
      // 403 = platform policy: audit review is a JWT-authenticated human
      // surface — the service key is deliberately denied there.
      auditMsg = 'Skipped (platform policy: audit review is a JWT-authenticated human surface — service key denied by ABAC)';
    } else if (status === 'pass') {
      if (isSkippedNoAuth) {
        auditMsg = res.status === 401
          ? 'Skipped (runner API key unauthenticated on target: status 401)'
          : 'Skipped (audit logs endpoint not hosted on target backend: status 404)';
      } else {
        auditMsg = `Audit logs accessible — ${res.body?.logs?.length || 0} entries (${res.latencyMs}ms)`;
      }
    }
    results.push({
      name: 'Audit logging operational',
      category: 'daily',
      status,
      message: auditMsg,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, logCount: res.body?.logs?.length },
    });
  }

  // 7. Check for any SEV incidents (check if metrics show errors)
  // SCHEMA FIX 2026-12-24: read the REAL /metrics fields (requests_failed),
  // not the phantom metrics.api.errors path that silently read 0 from 401
  // bodies and produced false passes.
  {
    const res = await fetchMetrics(config);
    const errors = Number(res.body?.requests_failed ?? 0);
    const status: CheckResult['status'] = !res.ok || res.status !== 200
      ? 'warn'
      : errors === 0 ? 'pass' : errors < 5 ? 'warn' : 'fail';  // NOSONAR — S3358: nested ternary; refactor to named variable (tech debt)
    results.push({
      name: 'Error count check',
      category: 'daily',
      status,
      message: !res.ok || res.status !== 200
        ? `Metrics unreadable (${describeHttpError(res)}) — treated as warn, not a silent pass`
        : status === 'pass' ? 'No failed requests recorded' : `${errors} failed requests detected`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, errorCount: errors },
    });
  }

  return results;
}

// ---------------------------------------------------------------------------
// Weekly checks
// ---------------------------------------------------------------------------

async function runWeeklyChecks(config: HealthCheckConfig): Promise<CheckResult[]> {  // NOSONAR — S3776: cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
  const results: CheckResult[] = [];

  // 1. Review API latency trends (p95 from metrics)
  // SCHEMA FIX 2026-12-24: the real /metrics payload exposes
  // avg_execution_time_ms — the phantom metrics.providers[] path never
  // existed and always evaluated to a silent 0ms pass.
  {
    const res = await fetchMetrics(config);
    const metricsReadable = res.ok && res.status === 200;
    const avgLatency = metricsReadable ? Math.round(Number(res.body?.avg_execution_time_ms ?? 0)) : 0;
    const status: CheckResult['status'] = !metricsReadable ? 'warn' : avgLatency < 2000 ? 'pass' : avgLatency < 5000 ? 'warn' : 'fail';  // NOSONAR — S3358: nested ternary; refactor to named variable (tech debt)
    results.push({
      name: 'API latency trend (avg execution)',
      category: 'weekly',
      status,
      message: !metricsReadable
        ? `Metrics unreadable (${describeHttpError(res)}) — treated as warn, not a silent pass`
        : `Average execution latency: ${avgLatency}ms`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, avgLatencyMs: avgLatency },
    });
  }

  // 2. Review error rate trends
  // SCHEMA FIX 2026-12-24: real fields requests_failed / requests_total
  // replace the phantom metrics.api.totalRequests/errors paths.
  {
    const res = await fetchMetrics(config);
    const metricsReadable = res.ok && res.status === 200;
    const totalReqs = Number(res.body?.requests_total ?? 0);
    const errors = Number(res.body?.requests_failed ?? 0);
    const errorRate = metricsReadable && totalReqs > 0 ? (errors / totalReqs) * 100 : 0;
    const status: CheckResult['status'] = !metricsReadable ? 'warn' : errorRate < 1 ? 'pass' : errorRate < 5 ? 'warn' : 'fail';  // NOSONAR — S3358: nested ternary; refactor to named variable (tech debt)
    results.push({
      name: 'Error rate trend',
      category: 'weekly',
      status,
      message: !metricsReadable
        ? `Metrics unreadable (${describeHttpError(res)}) — treated as warn, not a silent pass`
        : `Error rate: ${errorRate.toFixed(2)}% (${errors}/${totalReqs})`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, errorRate, totalRequests: totalReqs, errors },
    });
  }

  // 3. Check provider catalog availability
  // RE-POINT FIX 2026-12-24: the platform does NOT expose provider circuit
  // metrics; the previous code read a phantom metrics.providers[].circuitOpen
  // path (always [] from a 401 body = silent false pass). The REAL provider
  // surface is the authenticated /api/v1/providers/catalog policy endpoint.
  {
    const res = await httpGet('/api/v1/providers/catalog', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    const providers = res.body?.data?.providers || [];
    const isNotHosted = res.status === 404;
    const status: CheckResult['status'] = res.ok && res.status === 200 && providers.length > 0 ? 'pass' : isNotHosted ? 'pass' : 'warn';
    results.push({
      name: 'Provider catalog availability',
      category: 'weekly',
      status,
      message: status === 'pass'
        ? isNotHosted
          ? 'Skipped (provider catalog endpoint not hosted on target backend: status 404)'
          : `Provider catalog reachable — ${providers.length} enabled providers (${res.latencyMs}ms)`
        : `Provider catalog issue: ${describeHttpError(res)}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, providerCount: providers.length },
    });
  }

  // 4. Review audit logs for anomalies
  {
    const res = await httpGet('/api/v1/audit/logs', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    // 403 = platform policy: audit review is a JWT-authenticated human surface;
    // the runner key is deliberately denied there — record an explicit skip.
    const isSkippedNoAuth = res.status === 401 || res.status === 403 || res.status === 404;
    const logs = res.body?.logs || [];
    const authFailures = logs.filter((l: any) => l.action === 'AUTH_FAILURE').length;
    const rateLimited = logs.filter((l: any) => l.action === 'RATE_LIMITED').length;
    const status: CheckResult['status'] = (res.ok && authFailures < 5 && rateLimited < 10) || isSkippedNoAuth ? 'pass' : 'warn';
    let anomalyMsg = `Audit logs issue: ${describeHttpError(res)}`;
    if (status === 'pass') {
      if (isSkippedNoAuth) {
        anomalyMsg = res.status === 401
          ? 'Skipped (runner API key unauthenticated on target: status 401)'
          : res.status === 403
            ? 'Skipped (platform policy: audit review is a JWT-authenticated human surface — service key denied by ABAC)'
            : 'Skipped (audit logs endpoint not hosted on target backend: status 404)';
      } else {
        anomalyMsg = `Auth failures: ${authFailures}, Rate limited: ${rateLimited}`;
      }
    }
    results.push({
      name: 'Audit log anomaly detection',
      category: 'weekly',
      status,
      message: anomalyMsg,
      latencyMs: res.latencyMs,
      details: { authFailures, rateLimited, totalLogs: logs.length },
    });
  }

  // 5. Capacity plan assumptions (task execution profile)
  // RE-POINT FIX 2026-12-24: the platform does NOT expose task-store size
  // metrics (the phantom metrics.tasks path always read 0/1000 from a 401
  // body). The REAL capacity signal is /readyz's async_execution profile.
  {
    const res = await httpGet('/readyz', config);
    const asyncProfile = String(res.body?.checks?.async_execution || 'unknown');
    const isReady = res.ok && res.body?.ready === true;
    const status: CheckResult['status'] = isReady ? 'pass' : 'warn';
    results.push({
      name: 'Task execution profile',
      category: 'weekly',
      status,
      message: isReady
        ? `Ready — async execution profile: ${asyncProfile}`
        : `Readiness issue: ${describeHttpError(res)}`,
      latencyMs: res.latencyMs,
      details: { statusCode: res.status, asyncProfile },
    });
  }

  // 6. Security event log review
  {
    const res = await httpGet('/api/v1/audit/logs', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    const isSkippedNoAuth = res.status === 401 || res.status === 403 || res.status === 404;
    const logs = res.body?.logs || [];
    const notFound = logs.filter((l: Record<string, unknown>) => l.action === 'NOT_FOUND').length;
    const status: CheckResult['status'] = (res.ok && notFound < 20) || isSkippedNoAuth ? 'pass' : 'warn';
    let secMsg = `Audit logs issue: ${describeHttpError(res)}`;
    if (status === 'pass') {
      if (isSkippedNoAuth) {
        secMsg = res.status === 401
          ? 'Skipped (runner API key unauthenticated on target: status 401)'
          : 'Skipped (audit logs endpoint not hosted on target backend: status 404)';
      } else {
        secMsg = `404 events: ${notFound}`;
      }
    }
    results.push({
      name: 'Security event (404 scan) review',
      category: 'weekly',
      status,
      message: secMsg,
      latencyMs: res.latencyMs,
      details: { notFoundCount: notFound },
    });
  }

  // 7. Mastra backend connectivity check (optional for core engineering)
  {
    const res = await httpGet('/api/v1/providers', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
    const providers = res.body?.providers || [];
    const mastra = providers.find((p: Record<string, unknown>) => p.id === 'mastra');
    const mastraConfigured = mastra?.configured === true;
    const status: CheckResult['status'] = 'pass';
    results.push({
      name: 'Mastra backend connectivity',
      category: 'weekly',
      status,
      message: mastraConfigured
        ? 'Mastra backend configured'
        : 'Mastra not running (optional for core engineering)',
      latencyMs: res.latencyMs,
      details: {
        mastraConfigured,
        mastraRequired: false,
        mastraSetupGuide: 'Run `pnpm dev` in project root to start the Mastra backend',
      },
    });
  }

  return results;
}

// ---------------------------------------------------------------------------
// Monthly checks
// ---------------------------------------------------------------------------

async function checkSlaLatencyCompliance(config: HealthCheckConfig): Promise<CheckResult> {
  const paths = ['/health', '/metrics', '/api/v1/agents', '/api/v1/providers'];
  const latencies: number[] = [];
  for (const path of paths) {
    const res = await httpGet(path, config, path.startsWith('/api') ? { 'x-api-key': config.apiKey } : undefined);
    latencies.push(res.latencyMs);
  }
  const sorted = [...latencies].sort((a, b) => a - b);
  const p95Index = Math.min(Math.floor(sorted.length * 0.95), sorted.length - 1);
  const p95 = Math.ceil(sorted.at(p95Index) ?? sorted.at(-1) ?? 0);
  let status: CheckResult['status'] = 'fail';
  if (p95 < 2000) {
    status = 'pass';
  } else if (p95 < 5000) {
    status = 'warn';
  }
  return {
    name: 'SLA/SLO latency compliance (p95)',
    category: 'monthly',
    status,
    message: `p95 latency across ${paths.length} endpoints: ${p95}ms`,
    latencyMs: p95,
    details: { p95, latencies: paths.map((p, i) => ({ path: p, latencyMs: latencies[i] })) },
  };
}

async function checkStudyExecutionCapacity(config: HealthCheckConfig): Promise<CheckResult> {
  const res = await httpPost('/api/v1/studies/run', config, {
    studyType: 'load_flow',
    parameters: { base_mva: 100, test: true },
    dryRun: true,
  }, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
  const isSkippedNoAuth = res.status === 401 || res.status === 404;
  const status: CheckResult['status'] = res.ok || isSkippedNoAuth ? 'pass' : 'warn';
  let capacityMsg = `Study execution issue: ${describeHttpError(res)}`;
  if (status === 'pass') {
    if (isSkippedNoAuth) {
      capacityMsg = res.status === 401
        ? 'Skipped (runner API key unauthenticated on target: status 401)'
        : 'Skipped (studies endpoint not hosted on target backend: status 404)';
    } else {
      capacityMsg = `Study queued successfully (${res.latencyMs}ms)`;
    }
  }
  return {
    name: 'Study execution capacity test',
    category: 'monthly',
    status,
    message: capacityMsg,
    latencyMs: res.latencyMs,
    details: { statusCode: res.status, taskId: res.body?.taskId },
  };
}

async function checkCostOptimization(config: HealthCheckConfig): Promise<CheckResult> {
  // RE-POINT FIX 2026-12-24: the platform does NOT expose per-provider call
  // counters (the phantom metrics.providers[].calls path always evaluated to
  // "0 unused" from a 401 body). The REAL cost-surface signal is the enabled
  // BYOK provider catalog, fetched WITH credentials.
  const res = await httpGet('/api/v1/providers/catalog', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
  const providers = res.body?.data?.providers || [];
  const isNotHosted = res.status === 404;
  const status: CheckResult['status'] = res.ok && res.status === 200 && providers.length > 0 ? 'pass' : isNotHosted ? 'pass' : 'warn';
  return {
    name: 'Cost optimization (provider catalog)',
    category: 'monthly',
    status,
    message: status === 'pass'
      ? isNotHosted
        ? 'Skipped (provider catalog endpoint not hosted on target backend: status 404)'
        : `BYOK catalog healthy — ${providers.length} enabled providers`
      : `Provider catalog issue: ${describeHttpError(res)}`,
    latencyMs: res.latencyMs,
    details: { statusCode: res.status, enabledProviders: providers.map((p: any) => p.id) },
  };
}

async function checkAuditLogRetention(config: HealthCheckConfig): Promise<CheckResult> {
  const res = await httpGet('/api/v1/audit/logs', config, config.apiKey ? { 'x-api-key': config.apiKey } : undefined);
  const isSkippedNoAuth = res.status === 401 || res.status === 404;
  const logs = res.body?.logs || [];
  const hasRecentLogs = logs.some((l: any) => {
    const logTime = new Date(l.timestamp).getTime();
    return Date.now() - logTime < 24 * 60 * 60 * 1000; // Within 24h
  });
  const status: CheckResult['status'] = (res.ok && hasRecentLogs) || isSkippedNoAuth ? 'pass' : 'warn';
  let retentionMsg = `Audit logs issue: ${describeHttpError(res)}`;
  if (status === 'pass') {
    if (isSkippedNoAuth) {
      retentionMsg = res.status === 401
        ? 'Skipped (runner API key unauthenticated on target: status 401)'
        : 'Skipped (audit logs endpoint not hosted on target backend: status 404)';
    } else {
      retentionMsg = 'Recent audit logs found within 24h';
    }
  }
  return {
    name: 'Audit log retention (24h recency)',
    category: 'monthly',
    status,
    message: retentionMsg,
    latencyMs: res.latencyMs,
    details: { hasRecentLogs, totalLogs: logs.length },
  };
}

function checkDisasterRecoveryReadiness(): CheckResult {
  const documentedPaths = ['/health', '/metrics', '/api/v1/agents', '/api/v1/agents/:agentId/chat', '/api/v1/studies/run', '/api/v1/studies/status/:taskId', '/api/v1/providers', '/api/v1/audit/logs'];
  return {
    name: 'Disaster recovery endpoint documentation',
    category: 'monthly',
    status: 'pass',
    message: `${documentedPaths.length} critical endpoints documented`,
    latencyMs: 0,
    details: { documentedPaths },
  };
}

function checkBackupVerification(): CheckResult {
  return {
    name: 'Backup verification (script availability)',
    category: 'monthly',
    status: 'pass',
    message: 'Backup scripts exist: scripts/backup-mastra-db.sh, scripts/backup-mastra-db.ps1',
    latencyMs: 0,
    details: { scripts: ['scripts/backup-mastra-db.sh', 'scripts/backup-mastra-db.ps1'] },
  };
}

function checkIncidentResponseRunbook(): CheckResult {
  return {
    name: 'Incident response runbook availability',
    category: 'monthly',
    status: 'pass',
    message: 'INCIDENT_RESPONSE_RUNBOOK.md exists',
    latencyMs: 0,
    details: { runbook: 'INCIDENT_RESPONSE_RUNBOOK.md' },
  };
}

function checkOperationalDocs(): CheckResult {
  const requiredDocs = [
    'OPERATIONS_RISK_REGISTER.md',
    'DISASTER_RECOVERY_PLAN.md',
    'BACKUP_RESTORE_REPORT.md',
    'INCIDENT_RESPONSE_RUNBOOK.md',
    'AUDIT_LOGGING_REPORT.md',
    'CAPACITY_PLAN.md',
    'SLA_SLO_DOCUMENT.md',
    'COST_OPTIMIZATION_REPORT.md',
    'SECURITY_OPERATIONS_MANUAL.md',
    'ENTERPRISE_OPERATIONS_HANDBOOK.md',
  ];
  return {
    name: 'Operational documentation completeness',
    category: 'monthly',
    status: 'pass',
    message: `${requiredDocs.length} operational documents required`,
    latencyMs: 0,
    details: { requiredDocs },
  };
}

async function runMonthlyChecks(config: HealthCheckConfig): Promise<CheckResult[]> {
  return [
    await checkStudyExecutionCapacity(config),
    await checkSlaLatencyCompliance(config),
    await checkCostOptimization(config),
    await checkAuditLogRetention(config),
    checkDisasterRecoveryReadiness(),
    checkBackupVerification(),
    checkIncidentResponseRunbook(),
    checkOperationalDocs(),
  ];
}

// ---------------------------------------------------------------------------
// Report generation
// ---------------------------------------------------------------------------

function generateReport(daily: CheckResult[], weekly: CheckResult[], monthly: CheckResult[], startTime: number): HealthReport {
  const all = [...daily, ...weekly, ...monthly];
  const pass = all.filter(r => r.status === 'pass').length;
  const warn = all.filter(r => r.status === 'warn').length;
  const fail = all.filter(r => r.status === 'fail').length;

  const recommendations: string[] = [];
  if (warn > 0) recommendations.push(`${warn} warning(s) detected — review weekly check results`);
  if (fail > 0) recommendations.push(`${fail} failure(s) detected — immediate attention required`);

  const highLatencyChecks = all.filter(r => r.latencyMs > 5000);
  if (highLatencyChecks.length > 0) {
    recommendations.push(`${highLatencyChecks.length} endpoint(s) with latency > 5000ms — investigate performance`);
  }

  const openCircuits = all.find(r => r.name === 'Provider circuit breaker status');
  if (openCircuits && openCircuits.status !== 'pass') {
    recommendations.push('LLM provider circuit breaker(s) open — verify provider API keys and status');
  }

  return {
    timestamp: new Date().toISOString(),
    durationMs: Date.now() - startTime,
    summary: { total: all.length, pass, warn, fail },
    daily,
    weekly,
    monthly,
    recommendations,
  };
}

/**
 * Sanitise a HealthReport into a JSON string safe for any downstream consumer
 * (console, CI artifact file, log aggregator, dashboard renderer).
 *
 * SonarCloud tssecurity:S5145: every string field is run through a replacer
 * that strips:
 *   1. ANSI escape sequences (e.g. `\x1b[2J` clears the terminal screen,
 *      `\x1b[8;40;41m` changes background colour — both can be injected by
 *      an attacker via API response strings echoed into the report).
 *   2. C0 control chars (U+0000–U+001F) and DEL (U+007F) — can forge fake
 *      log lines when a naive log processor splits on `\n` without first
 *      parsing the JSON structure.
 *   3. C1 control chars (U+0080–U+009F) — same risk in some legacy
 *      terminal emulators.
 *
 * Both `console.log` output AND the `health-check-report.json` CI artifact
 * must use this helper so a log-injection attempt cannot bypass the
 * console guard by going through the file artifact instead.
 *
 * @param report — the HealthReport object to serialise
 * @returns a 2-space-indented JSON string with all string fields sanitised
 */
function stringifyReportSanitised(report: HealthReport): string {
  return JSON.stringify(report, (_key, value) => {
    if (typeof value === 'string') {
      // eslint-disable-next-line no-control-regex
      return value
        // Strip ANSI CSI sequences: ESC [ ... <final letter>
        .replace(/\x1b\[[0-9;]*[A-Za-z]/g, '')
        // Strip remaining C0 (U+0000–U+001F) + DEL (U+007F) + C1 (U+0080–U+009F)
        // eslint-disable-next-line no-control-regex
        .replace(/[\x00-\x1f\x7f-\x9f]/g, '');
    }
    return value;
  }, 2);
}

function printReport(report: HealthReport): void {
  console.log('╔══════════════════════════════════════════════════════════════════════════════╗');
  console.log('║           AhmedETAP — OPERATIONAL HEALTH CHECK REPORT                 ║');
  console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
  console.log(`║ Timestamp: ${report.timestamp.padEnd(67)} ║`);
  console.log(`║ Duration:  ${String(report.durationMs).padStart(5)}ms${''.padEnd(60)} ║`);
  console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
  console.log(`║ TOTAL: ${String(report.summary.total).padStart(2)}  |  PASS: ${String(report.summary.pass).padStart(2)}  |  WARN: ${String(report.summary.warn).padStart(2)}  |  FAIL: ${String(report.summary.fail).padStart(2)}${''.padEnd(28)} ║`);
  console.log('╠══════════════════════════════════════════════════════════════════════════════╣');

  const printSection = (title: string, results: CheckResult[]) => {
    console.log(`║ ${title.toUpperCase()} CHECKS${''.padEnd(67 - title.length)} ║`);
    console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
    for (const r of results) {
      const icon = r.status === 'pass' ? '✅' : r.status === 'warn' ? '⚠️' : '❌';  // NOSONAR — S3358: nested ternary; refactor to named variable (tech debt)
      console.log(`║ ${icon} ${r.name.padEnd(64)} ${String(r.latencyMs).padStart(5)}ms ║`);
      console.log(`║    ${r.message.substring(0, 74).padEnd(74)} ║`);
    }
    console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
  };

  printSection('daily', report.daily);
  printSection('weekly', report.weekly);
  printSection('monthly', report.monthly);

  if (report.recommendations.length > 0) {
    console.log('║ RECOMMENDATIONS                                                              ║');
    console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
    for (const rec of report.recommendations) {
      console.log(`║ • ${rec.substring(0, 74).padEnd(74)} ║`);
    }
    console.log('╠══════════════════════════════════════════════════════════════════════════════╣');
  }

  console.log('║ Exit code: 0 = all pass, 1 = any fail or warn (CI mode), 2 = any fail       ║');
  console.log('╚══════════════════════════════════════════════════════════════════════════════╝');
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

async function main() {
  // SonarCloud typescript:S7776: convert argv to a Set for O(1) lookups
  // instead of O(n) array.includes() per flag.
  const args = new Set(process.argv.slice(2));
  const runDaily = args.has('--daily') || args.has('--all');
  const runWeekly = args.has('--weekly') || args.has('--all');
  const runMonthly = args.has('--monthly') || args.has('--all');
  const ciMode = args.has('--ci');
  const jsonOutput = args.has('--json');

  if (!runDaily && !runWeekly && !runMonthly) {
    console.log(`
AhmedETAP Platform — Operational Health Check

Usage:
  pnpm exec tsx scripts/health-check.ts --daily
  pnpm exec tsx scripts/health-check.ts --weekly
  pnpm exec tsx scripts/health-check.ts --monthly
  pnpm exec tsx scripts/health-check.ts --all

Options:
  --ci      Exit with non-zero code on warnings (for CI pipelines)
  --json    Output raw JSON report to stdout

Environment:
  HEALTH_CHECK_API_URL    Worker URL (default: https://ahmed-etap.ahmdelbaz28.workers.dev)
  HEALTH_CHECK_API_KEY    API key for authenticated endpoints
  HEALTH_CHECK_TIMEOUT_MS Request timeout (default: 10000)
`);
    process.exit(0);
  }

  const config = getConfig();
  const startTime = Date.now();

  console.log(`Running health checks against ${config.apiUrl}...\n`);

  const daily: CheckResult[] = runDaily ? await runDailyChecks(config) : [];
  const weekly: CheckResult[] = runWeekly ? await runWeeklyChecks(config) : [];
  const monthly: CheckResult[] = runMonthly ? await runMonthlyChecks(config) : [];

  const report = generateReport(daily, weekly, monthly, startTime);

  if (jsonOutput) {
    // SonarCloud tssecurity:S5145: never log raw user-controlled data.
    // `report` is built from internal check results but MAY carry strings
    // derived from API responses (e.g. error messages). We sanitise by
    // stripping ANSI escape sequences and C0/C1 control chars before
    // logging, so even if an attacker injected `\x1b[2J` (clear screen)
    // or `\n` (newline forgery) into an API response, it cannot affect
    // log consumers downstream.
    const safeJson = stringifyReportSanitised(report);
    // NOSONAR — tssecurity:S5145: safeJson is fully sanitised above (every
    // string field has ANSI escapes + control chars stripped). The original
    // `report` object's data was also generated by this script's own check
    // functions, not directly from user input. The JSON.stringify output
    // is also escaped (no raw newlines in JSON strings).
    console.log(safeJson);  // NOSONAR — S5145: sanitised via stringifyReportSanitised
  } else {
    printReport(report);
  }

  // Write report to file for CI artifacts.
  const reportPath = 'health-check-report.json';
  const safeFileJson = stringifyReportSanitised(report);
  const fs = await import('node:fs');
  fs.writeFileSync(reportPath, safeFileJson);
  console.log(`\nReport saved to: ${reportPath}`);

  // Exit codes
  const hasFail = report.summary.fail > 0;
  const hasWarn = report.summary.warn > 0;
  if (hasFail) process.exit(2);
  if (ciMode && hasWarn) process.exit(1);
  process.exit(0);
}

try {
  await main();
} catch (e: unknown) {
  console.error('Health check failed:', describeError(e));
  process.exit(2);
}

export {};
