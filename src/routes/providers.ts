/*
 * Provider listing, catalog and connectivity testing.
 *
 * The provider catalog is derived from config/llm-provider-policy.json —
 * the single policy point shared with the Python service. The worker never
 * hard-codes a provider list.
 */
import type { Env, ExecutionContext } from '../core/types.js';
import { jsonResponse, errorResponse, corsHeaders, extractClientIp } from '../utils/response.js';
import { listConfiguredProviders, getProviderLatency, policyProviderCatalog, policyProviderEnvKey } from '../core/providers.js';
import { getAllCircuitHealth } from '../core/circuitBreaker.js';
import { recordAudit } from '../utils/audit.js';

export async function handleListProviders(
  request: Request, env: Env, ctx: ExecutionContext,
  apiKeyId: string, scope: string, traceId: string
): Promise<Response> {
  const origin = request.headers.get('origin') || '';
  const configured = listConfiguredProviders(env);
  const circuits = getAllCircuitHealth();
  const latency = getProviderLatency();

  // Display metadata comes from the policy catalog — never a hard-coded
  // `p.name === 'openai' ? 'OpenAI' : 'NVIDIA NIM'` chain.
  const catalogNames = new Map(policyProviderCatalog().map((p) => [p.id, p.name]));

  const providers = configured.map((p) => {
    const circuit = circuits[p.name];
    const lat = latency[p.name];
    return {
      id: p.name, name: catalogNames.get(p.name) ?? p.name,
      model: p.model, baseURL: p.baseURL, configured: true,
      healthy: circuit ? (circuit.state === 'closed' || circuit.state === 'half-open') : true,
      circuit: circuit ? circuit.state : 'closed',
      avgLatencyMs: lat?.avgMs ?? 0, failureRate: lat?.failureRate ?? 0,
    };
  });

  providers.push({
    id: 'mastra', name: 'Mastra Backend', model: 'proxy',
    baseURL: env.MASTRA_API_URL || '', configured: !!env.MASTRA_API_URL,
    healthy: !!env.MASTRA_API_URL, circuit: 'closed', avgLatencyMs: 0, failureRate: 0,
  });

  recordAudit({
    timestamp: new Date().toISOString(), traceId,
    clientIp: extractClientIp(request),
    method: 'GET', path: '/api/v1/providers', statusCode: 200,
    userAgent: request.headers.get('user-agent') || 'unknown',
    action: 'LIST_PROVIDERS', authenticated: true, rateLimited: false, apiKeyId, scope,
  });

  return jsonResponse(200, { providers, traceId }, corsHeaders(origin, env));
}

/**
 * GET /api/v1/providers/catalog
 *
 * The masked provider catalog (ids, names, endpoints, models, probe
 * strategy). No credential ever appears in the response.
 */
export async function handleProviderCatalog(
  request: Request, env: Env, ctx: ExecutionContext,
  apiKeyId: string, scope: string, traceId: string
): Promise<Response> {
  const origin = request.headers.get('origin') || '';

  recordAudit({
    timestamp: new Date().toISOString(), traceId,
    clientIp: extractClientIp(request),
    method: 'GET', path: '/api/v1/providers/catalog', statusCode: 200,
    userAgent: request.headers.get('user-agent') || 'unknown',
    action: 'LIST_PROVIDER_CATALOG', authenticated: true, rateLimited: false, apiKeyId, scope,
  });

  return jsonResponse(
    200,
    { success: true, data: { providers: policyProviderCatalog() }, traceId },
    corsHeaders(origin, env),
  );
}

/**
 * POST /api/v1/providers/test
 *
 * Tests the SERVER-SIDE credential of one provider against the provider's
 * model-listing endpoint (or its chat fallback). The provider id travels in
 * the JSON body; the credential never leaves the server.
 *
 * Restricted to the `full` scope — it exercises a privileged server-side
 * secret.
 */
export async function handleTestProvider(
  request: Request, env: Env, ctx: ExecutionContext,
  apiKeyId: string, scope: string, traceId: string
): Promise<Response> {
  const origin = request.headers.get('origin') || '';

  let body: { provider?: unknown };
  try {
    body = (await request.json()) as { provider?: unknown };
  } catch {
    body = {};
  }

  const providerId = typeof body.provider === 'string' ? body.provider.trim().toLowerCase() : '';
  const catalog = policyProviderCatalog();
  const entry = catalog.find((p) => p.id === providerId);

  const fail = (message: string, reason: string, status = 400) =>
    jsonResponse(
      status,
      {
        success: false,
        error: reason,
        message,
        data: { success: false, message, reason, provider: providerId },
        traceId,
      },
      corsHeaders(origin, env),
    );

  if (!providerId) {
    return fail("A 'provider' id is required in the request body.", 'invalid_request');
  }
  if (!entry) {
    return fail(
      `Provider '${providerId}' is not part of the deployed provider catalog. ` +
        `Supported providers: ${catalog.map((p) => p.id).join(', ')}.`,
      'unsupported',
    );
  }

  const apiKey = (env as unknown as Record<string, string | undefined>)[
    policyProviderEnvKey(providerId)
  ];
  if (!apiKey) {
    return fail(
      `Provider '${providerId}' has no server-side API key configured. ` +
        `Set its API key environment variable and retry.`,
      'invalid_key',
    );
  }

  const probe = entry.probe;
  const modelsPath = probe?.models_path ?? '/models';
  const authScheme = probe?.auth_scheme ?? 'bearer';
  const baseUrl = (entry.base_url || '').replace(/\/$/, '');

  const started = Date.now();
  let result: { success: boolean; message: string; reason: string; http_status: number | null };
  try {
    const url = new URL(`${baseUrl}${modelsPath}`);
    const headers: Record<string, string> = { Accept: 'application/json' };
    if (authScheme === 'x_api_key') {
      headers['x-api-key'] = apiKey;
      headers['anthropic-version'] = '2023-06-01';
    } else if (authScheme === 'query_key') {
      url.searchParams.set('key', apiKey);
    } else {
      headers.Authorization = `Bearer ${apiKey}`;
    }

    const resp = await fetch(url.toString(), {
      method: 'GET',
      headers,
      signal: AbortSignal.timeout(8_000),
    });
    const latencyMs = Date.now() - started;
    if (resp.ok) {
      result = {
        success: true,
        message: `${entry.name} API key is valid`,
        reason: 'ok',
        http_status: resp.status,
      };
    } else {
      const bodyText = (await resp.text().catch(() => '')).slice(0, 200);
      result = {
        success: false,
        message: `${entry.name} returned HTTP ${resp.status}: ${bodyText}`,
        reason: resp.status === 429 ? 'rate_limited'
          : resp.status === 401 || resp.status === 403 ? 'invalid_key'
          : resp.status >= 500 ? 'network' : 'unsupported',
        http_status: resp.status,
      };
    }
    void latencyMs;
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err);
    result = {
      success: false,
      message: `Could not reach ${entry.name} at ${baseUrl}: ${msg}`,
      reason: 'network',
      http_status: null,
    };
  }

  recordAudit({
    timestamp: new Date().toISOString(), traceId,
    clientIp: extractClientIp(request),
    method: 'POST', path: '/api/v1/providers/test', statusCode: 200,
    userAgent: request.headers.get('user-agent') || 'unknown',
    action: 'TEST_PROVIDER', authenticated: true, rateLimited: false, apiKeyId, scope,
  });

  return jsonResponse(
    200,
    {
      success: true,
      data: {
        ...result,
        provider: providerId,
        latency_ms: Date.now() - started,
      },
      traceId,
    },
    corsHeaders(origin, env),
  );
}

export async function handleRegisterProvider(
  request: Request, env: Env, ctx: ExecutionContext,
  apiKeyId: string, scope: string, traceId: string
): Promise<Response> {
  const origin = request.headers.get('origin') || '';
  recordAudit({
    timestamp: new Date().toISOString(), traceId,
    clientIp: extractClientIp(request),
    method: 'POST', path: '/api/v1/providers', statusCode: 410,
    userAgent: request.headers.get('user-agent') || 'unknown',
    action: 'PROVIDER_REGISTER_DISABLED', authenticated: true, rateLimited: false, apiKeyId, scope,
  });
  return errorResponse(410, 'Dynamic provider registration is disabled in this build. Use wrangler secrets to add a provider.', traceId, corsHeaders(origin, env));
}
