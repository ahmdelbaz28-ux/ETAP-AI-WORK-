/**
 * Engineering Service client
 * ==========================
 * Worker-side HTTP client for the Python Engineering Service.
 *
 * Features:
 * - Retry with exponential backoff
 * - Hard timeout via AbortController
 * - Structured error handling
 * - Trace ID propagation
 * - Circuit breaker integration (reuses existing circuit breaker)
 */

import type { Env } from './types.js';
import { CONFIG } from './config.js';
import { isCircuitOpen, recordProviderFailure, recordProviderSuccess } from './circuitBreaker.js';

export interface EngineeringServiceResult {
  success: boolean;
  data: Record<string, unknown>;
  warnings: string[];
  errors: string[];
  executionTimeSec: number;
  traceId: string;
  taskId: string | null;
  studyType: string;
  provider: string;
  /** P5 ResultStore id — present when the engineering service persisted the result. */
  resultId?: string | null;
}

export interface EngineeringServiceRequest {
  study_type: string;
  system?: Record<string, unknown>;
  parameters?: Record<string, unknown>;
  task_id?: string;
  use_etap?: boolean;
  etap_project_path?: string;
}

function _getServiceUrl(env: Env): string | null {
  const url = env.ENGINEERING_SERVICE_URL;
  if (!url) return null;
  return url.replace(/\/$/, '');
}

function _getApiKey(env: Env): string | null {
  return env.ENGINEERING_SERVICE_API_KEY || null;
}

function _getTimeoutMs(): number {
  return CONFIG.ENGINEERING_SERVICE_TIMEOUT_MS;
}

function _getMaxRetries(): number {
  return CONFIG.ENGINEERING_SERVICE_MAX_RETRIES;
}

function _delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** F-808d2a2171: marker for client-caused (4xx) failures — non-retryable and
 *  excluded from the shared provider circuit breaker (caller's fault, not a
 *  provider/transport fault). */
class EngineeringServiceClientError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'EngineeringServiceClientError';
  }
}

/**
 * Check if the Engineering Service is configured.
 */
export function isEngineeringServiceConfigured(env: Env): boolean {
  return !!env.ENGINEERING_SERVICE_URL;
}

/**
 * Call the Engineering Service to run a study.
 *
 * Returns the study result on success, or throws on failure.
 * Integrates with the circuit breaker for the 'engineering-service' provider.
 */
export async function callEngineeringService(
  // NOSONAR — S3776: cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
  env: Env,
  request: EngineeringServiceRequest,
  traceId: string,
  signal?: AbortSignal,
): Promise<EngineeringServiceResult> {
  const url = _getServiceUrl(env);
  if (!url) {
    throw new Error('Engineering Service is not configured (ENGINEERING_SERVICE_URL missing)');
  }

  if (isCircuitOpen('engineering-service')) {
    throw new Error('Engineering Service circuit breaker is OPEN');
  }

  const apiKey = _getApiKey(env);
  const endpoint = `${url}/api/v1/studies/run`;
  const timeoutMs = _getTimeoutMs();
  const maxRetries = _getMaxRetries();

  let lastError: Error | null = null;

  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const controller = new AbortController();
    const timeoutId = setTimeout(
      () => controller.abort(new Error('engineering-service-timeout')),
      timeoutMs,
    );

    if (signal) {
      if (signal.aborted) controller.abort(signal.reason);
      signal.addEventListener('abort', () => controller.abort(signal.reason), { once: true });
    }

    try {
      const headers: Record<string, string> = {
        'content-type': 'application/json',
        'x-trace-id': traceId,
      };
      if (apiKey) {
        headers['x-api-key'] = apiKey;
      }

      const res = await fetch(endpoint, {
        method: 'POST',
        headers,
        body: JSON.stringify(request),
        signal: controller.signal,
      });

      clearTimeout(timeoutId);

      if (!res.ok) {
        const text = await res.text().catch(() => '');
        const msg = `Engineering Service returned ${res.status}: ${text.slice(0, 200)}`;
        // F-808d2a2171: client errors (4xx) are the caller's fault — they must
        // NOT count toward the shared provider circuit breaker (one low-priv
        // key must not be able to open it platform-wide). Marked so the catch
        // below rethrows immediately instead of retrying.
        if (res.status >= 400 && res.status < 500) {
          throw new EngineeringServiceClientError(msg);
        }
        // 5xx = provider/transport fault — retry, then count toward breaker.
        throw new Error(msg);
      }

      const payload = (await res.json()) as EngineeringServiceResult;
      recordProviderSuccess('engineering-service', env);
      return payload;
    } catch (e) {
      clearTimeout(timeoutId);
      const err = e instanceof Error ? e : new Error(String(e));
      lastError = err;

      // F-808d2a2171: client-caused 4xx failures are non-retryable and have no
      // circuit-breaker impact (recorded only for 5xx/network faults below).
      if (err instanceof EngineeringServiceClientError) {
        throw err;
      }
      // Do not retry on timeouts or client disconnects — don't open circuit
      if (signal?.aborted || err.message.includes('engineering-service-timeout')) {
        throw err; // re-throw without circuit breaker impact
      }
      if (attempt < maxRetries) {
        await _delay(500 * 2 ** attempt); // 500ms, 1000ms, 2000ms
      }
    }
  }

  // All retries exhausted — open circuit
  recordProviderFailure('engineering-service', env);
  throw lastError || new Error('Engineering Service call failed after all retries');
}

/**
 * Health check the Engineering Service.
 *
 * F-0a22a6901c: the public /health endpoint calls this on every request; the
 * probe result is cached for a short TTL and concurrent probes are collapsed
 * into one in-flight fetch so a request flood cannot amplify into an upstream
 * fetch flood on an unauthenticated endpoint.
 */
const _HEALTH_CACHE_TTL_MS = 10_000;
interface HealthResult { healthy: boolean; latencyMs: number; error?: string }
let _healthCache: { result: HealthResult; expiresAt: number } | null = null;
let _healthProbeInFlight: Promise<HealthResult> | null = null;

async function _probeEngineeringServiceHealth(url: string): Promise<HealthResult> {
  const start = Date.now();
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);
    const res = await fetch(`${url}/health`, {
      method: 'GET',
      signal: controller.signal,
    });
    clearTimeout(timeoutId);
    return { healthy: res.ok, latencyMs: Date.now() - start };
  } catch (e) {
    return {
      healthy: false,
      latencyMs: Date.now() - start,
      error: e instanceof Error ? e.message : String(e),
    };
  }
}

export async function checkEngineeringServiceHealth(
  env: Env,
): Promise<{ healthy: boolean; latencyMs: number; error?: string }> {
  const url = _getServiceUrl(env);
  if (!url) {
    return { healthy: false, latencyMs: 0, error: 'Not configured' };
  }

  const now = Date.now();
  if (_healthCache && now < _healthCache.expiresAt) return _healthCache.result;
  if (_healthProbeInFlight) return _healthProbeInFlight;

  _healthProbeInFlight = _probeEngineeringServiceHealth(url)
    .then((result) => {
      _healthCache = { result, expiresAt: Date.now() + _HEALTH_CACHE_TTL_MS };
      return result;
    })
    .finally(() => { _healthProbeInFlight = null; });
  return _healthProbeInFlight;
}
