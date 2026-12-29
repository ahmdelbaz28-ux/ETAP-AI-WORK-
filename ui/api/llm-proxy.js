/**
 * Vercel Serverless Function — LLM API Proxy (with streaming support)
 *
 * Two modes:
 *   1. Non-streaming: POST /api/llm-proxy → JSON response
 *   2. Streaming: POST /api/llm-proxy?stream=true → SSE stream
 *
 * Solves CORS: browsers can't directly call LLM APIs because they don't
 * send CORS headers. This proxy forwards server-to-server.
 *
 * SECURITY AUDIT 2026-08-02 (CRITICAL SSRF fix):
 * The previous version accepted ANY `endpoint` URL from the client,
 * including http://169.254.169.254/ (AWS metadata), http://localhost:6379/
 * (internal Redis), etc. This allowed:
 *   - Cloud metadata exfiltration (IMDS)
 *   - Internal network scanning
 *   - API key forwarding to attacker-controlled servers
 *
 * Fix: strict URL allowlist — only known LLM API domains are permitted.
 * All internal/private IPs are blocked.
 */

// ---------------------------------------------------------------------------
// SECURITY: URL allowlist — only these LLM API domains are permitted
// ---------------------------------------------------------------------------
const ALLOWED_LLM_DOMAINS = [
  // OpenAI
  "api.openai.com",
  // Anthropic
  "api.anthropic.com",
  // Google Gemini / Vertex AI
  "generativelanguage.googleapis.com",
  "aiplatform.googleapis.com",
  // Azure OpenAI
  "*.openai.azure.com",
  // Groq
  "api.groq.com",
  // Mistral
  "api.mistral.ai",
  // Cohere
  "api.cohere.ai",
  "api.cohere.com",
  // Together AI
  "api.together.xyz",
  // Fireworks AI
  "api.fireworks.ai",
  // DeepSeek
  "api.deepseek.com",
  // Perplexity
  "api.perplexity.ai",
  // Local development (only in non-production)
  "localhost",
  "127.0.0.1",
];

// Private IP ranges that are ALWAYS blocked (even if allowlisted somehow)
const PRIVATE_IP_PATTERNS = [
  /^10\./, // 10.0.0.0/8
  /^172\.(1[6-9]|2\d|3[0-1])\./, // 172.16.0.0/12
  /^192\.168\./, // 192.168.0.0/16
  /^127\./, // 127.0.0.0/8 (loopback)
  /^169\.254\./, // 169.254.0.0/16 (link-local / AWS IMDS)
  /^0\./, // 0.0.0.0/8
  /^::1$/, // IPv6 loopback
  /^fc/, // IPv6 unique-local
  /^fe80:/, // IPv6 link-local
  /^fd/, // IPv6 unique-local
];

const VALID_ENVIRONMENTS = new Set([
  "production", "prod", "prd",
  "staging", "stage", "stg",
  "development", "dev", "test"
]);

function isProductionEnv() {
  const rawEnv = (process.env.VERCEL_ENV || process.env.ENVIRONMENT || process.env.ENV || process.env.NODE_ENV || "").toLowerCase().trim();
  if (!rawEnv) {
    // Fail-closed: missing environment variable must be treated as production
    return true;
  }
  if (!VALID_ENVIRONMENTS.has(rawEnv)) {
    // Fail-closed: unrecognized environment variable must be treated as production
    return true;
  }
  return rawEnv !== "development" && rawEnv !== "dev" && rawEnv !== "test";
}

// ---------------------------------------------------------------------------
// SECURITY (H9, 2026-12): authentication + rate limiting
// CORS is NOT authorization. Every proxied call must carry a platform session
// (Authorization: Bearer <platform JWT>) that is verified against the platform
// backend (PLATFORM_API_BASE_URL → GET /api/v1/auth/me). Fail closed: a missing
// base URL or an unreachable backend refuses the call instead of forwarding it.
// ---------------------------------------------------------------------------
const AUTH_CACHE_TTL_MS = 60_000;
const AUTH_CACHE_MAX_ENTRIES = 4096;
const RATE_LIMIT_REQUESTS = 30;      // per subject …
const RATE_LIMIT_WINDOW_MS = 60_000; // … per minute
const RATE_LIMIT_MAX_SUBJECTS = 4096;
const __authCache = new Map();        // token -> { at, subject } (per function instance)
const __rateBuckets = new Map();      // subject -> { windowStart, count }

function platformApiBaseUrl() {
  return (process.env.PLATFORM_API_BASE_URL || "").trim().replace(/\/+$/, "");
}

async function authenticateRequest(req) {
  const header = String(req.headers.authorization || "");
  const match = /^Bearer\s+(.+)$/i.exec(header);
  if (!match) {
    return { ok: false, status: 401, error: "Authentication required: sign in to the platform." };
  }
  const base = platformApiBaseUrl();
  if (!base) {
    return { ok: false, status: 503, error: "LLM proxy is not configured (PLATFORM_API_BASE_URL missing)." };
  }
  const token = match[1].trim();
  const cached = __authCache.get(token);
  if (cached && Date.now() - cached.at < AUTH_CACHE_TTL_MS) {
    return { ok: true, subject: cached.subject };
  }
  let resp;
  try {
    resp = await fetch(`${base}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: AbortSignal.timeout(8000),
    });
  } catch {
    return { ok: false, status: 503, error: "Could not reach the platform to verify the session." };
  }
  if (resp.status !== 200) {
    return { ok: false, status: 401, error: "Invalid or expired session." };
  }
  let subject = "unknown";
  try {
    const data = await resp.json();
    subject = String(data?.id ?? data?.user_id ?? data?.data?.id ?? data?.data?.user_id ?? "unknown");
  } catch {
    /* keep "unknown" — the token itself was still verified by the backend */
  }
  if (__authCache.size >= AUTH_CACHE_MAX_ENTRIES) {
    __authCache.delete(__authCache.keys().next().value);
  }
  __authCache.set(token, { at: Date.now(), subject });
  return { ok: true, subject };
}

function rateLimit(subject) {
  const now = Date.now();
  let bucket = __rateBuckets.get(subject);
  if (!bucket || now - bucket.windowStart >= RATE_LIMIT_WINDOW_MS) {
    if (!bucket && __rateBuckets.size >= RATE_LIMIT_MAX_SUBJECTS) {
      __rateBuckets.delete(__rateBuckets.keys().next().value);
    }
    bucket = { windowStart: now, count: 0 };
    __rateBuckets.set(subject, bucket);
  }
  bucket.count += 1;
  return { ok: bucket.count <= RATE_LIMIT_REQUESTS, retryAfterSec: Math.ceil((bucket.windowStart + RATE_LIMIT_WINDOW_MS - now) / 1000) };
}

/**
 * Validate the endpoint URL against the allowlist and block private IPs.
 * Returns { valid: true } or { valid: false, reason: string }.
 *
 * SECURITY: This is the core SSRF mitigation. Without it, the proxy
 * accepts ANY URL — including cloud metadata endpoints and internal services.
 */
function validateEndpoint(endpoint) {
  let url;
  try {
    url = new URL(endpoint);
  } catch {
    return { valid: false, reason: "Invalid URL format" };
  }

  // Only HTTPS allowed (HTTP only in non-production for localhost)
  const isProd = isProductionEnv();
  if (url.protocol !== "https:") {
    if (
      url.protocol === "http:" &&
      !isProd &&
      (url.hostname === "localhost" || url.hostname === "127.0.0.1")
    ) {
      // Allow http://localhost in development only
    } else {
      return { valid: false, reason: `Only HTTPS is allowed (got ${url.protocol})` };
    }
  }

  // Block private IPs
  const hostname = url.hostname;
  for (const pattern of PRIVATE_IP_PATTERNS) {
    if (pattern.test(hostname)) {
      // Allow localhost/127.0.0.1 in non-production
      if ((hostname === "localhost" || hostname === "127.0.0.1") && !isProd) {
        continue;
      }
      return { valid: false, reason: `Private/internal IP addresses are blocked: ${hostname}` };
    }
  }

  // Check against allowlist with strict DNS label boundaries
  const isAllowed = ALLOWED_LLM_DOMAINS.some((domain) => {
    if (domain.startsWith("*.")) {
      const suffix = domain.slice(2);
      return hostname === suffix || hostname.endsWith("." + suffix);
    }
    return hostname === domain;
  });

  if (!isAllowed) {
    return {
      valid: false,
      reason: `Domain '${hostname}' is not in the allowed LLM API domains list. Allowed: ${ALLOWED_LLM_DOMAINS.join(", ")}`,
    };
  }

  return { valid: true };
}

/**
 * Validate the request body and return a normalized request descriptor,
 * or send an error response and return null if the request is invalid.
 *
 * Extracted from `handler` to keep the main function's cognitive
 * complexity under 15 (SonarCloud S3776).
 */
function parseProxyRequest(req, res) {
  const { endpoint, apiKey, body, headers: customHeaders, stream } = req.body || {};

  if (!endpoint || !apiKey || !body) {
    res.status(400).json({
      error: "Missing required fields: endpoint, apiKey, body",
    });
    return null;
  }

  // SECURITY: Validate endpoint URL against allowlist (SSRF protection)
  const validation = validateEndpoint(endpoint);
  if (!validation.valid) {
    res.status(403).json({
      error: "Endpoint not allowed",
      reason: validation.reason,
    });
    return null;
  }

  const headers = {
    "Content-Type": "application/json",
    ...customHeaders,
  };

  if (!headers.Authorization && !headers.authorization) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  // Add stream: true to the body if streaming is requested
  const requestBody =
    typeof body === "string"
      ? body
      : JSON.stringify({ ...body, stream: stream ? true : undefined });

  return { endpoint, apiKey, headers, requestBody, stream: !!stream };
}

/**
 * Streaming mode: pipe the upstream SSE response to the client.
 * Extracted from `handler` to reduce cognitive complexity (SonarCloud S3776).
 */
async function handleStreamingMode(res, endpoint, headers, requestBody) {
  res.setHeader("Content-Type", "text/event-stream");
  res.setHeader("Cache-Control", "no-cache");
  res.setHeader("Connection", "keep-alive");
  res.setHeader("X-Accel-Buffering", "no"); // Disable Nginx buffering

  const response = await fetch(endpoint, {
    method: "POST",
    headers,
    body: requestBody,
    redirect: "manual",
  });

  if (!response.ok) {
    const errorText = await response.text();
    res.write(
      `data: ${JSON.stringify({ error: true, status: response.status, message: errorText.slice(0, 500) })}\n\n`,
    );
    res.end();
    return;
  }

  // Pipe the stream through
  const reader = response.body.getReader();
  const decoder = new TextDecoder();

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      // Forward each SSE chunk
      res.write(chunk);
    }
  } catch (_streamErr) {
    console.warn(
      "SSE stream error (client may have disconnected):",
      _streamErr instanceof Error ? _streamErr.message : String(_streamErr),
    );
  }

  res.write("data: [DONE]\n\n");
  res.end();
}

/**
 * Non-streaming mode: forward the upstream JSON/text response to the client.
 * Extracted from `handler` to reduce cognitive complexity (SonarCloud S3776).
 */
async function handleNonStreamingMode(res, endpoint, headers, requestBody) {
  const response = await fetch(endpoint, {
    method: "POST",
    headers,
    body: requestBody,
    redirect: "manual",
  });

  const responseText = await response.text();

  let responseData;
  try {
    responseData = JSON.parse(responseText);
  } catch {
    responseData = { raw: responseText };
  }

  res.status(response.status).json(responseData);
}

export default async function handler(req, res) {
  // SECURITY: Restrict CORS to authorized origins (fail closed in production)
  const allowedOriginsStr = process.env.LLM_PROXY_ALLOWED_ORIGIN || process.env.ALLOWED_ORIGINS || "";
  const allowedOrigins = allowedOriginsStr.split(",").map(o => o.trim()).filter(Boolean);
  const requestOrigin = (req.headers.origin || "").trim();
  const isProd = isProductionEnv();

  let matchedOrigin = "";
  if (!isProd) {
    matchedOrigin = requestOrigin || "*";
  } else if (allowedOrigins.length > 0) {
    if (requestOrigin && allowedOrigins.includes(requestOrigin)) {
      matchedOrigin = requestOrigin;
    } else {
      return res.status(403).json({ error: "Origin not allowed by CORS policy" });
    }
  } else {
    return res.status(403).json({ error: "CORS policy not configured for production" });
  }

  if (matchedOrigin) {
    res.setHeader("Access-Control-Allow-Origin", matchedOrigin);
    res.setHeader("Vary", "Origin");
  }
  res.setHeader("Access-Control-Allow-Methods", "POST, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, Authorization");

  if (req.method === "OPTIONS") {
    return res.status(200).end();
  }
  if (req.method !== "POST") {
    return res.status(405).json({ error: "Method not allowed" });
  }

  // H9: authenticate the session, then apply a per-subject rate limit.
  const authz = await authenticateRequest(req);
  if (!authz.ok) {
    return res.status(authz.status).json({ error: authz.error });
  }
  const limit = rateLimit(authz.subject);
  if (!limit.ok) {
    res.setHeader("Retry-After", String(limit.retryAfterSec));
    return res.status(429).json({ error: "Rate limit exceeded. Please retry shortly." });
  }

  try {
    const parsed = parseProxyRequest(req, res);
    if (!parsed) return; // parseProxyRequest already sent the error response

    const { endpoint, headers, requestBody, stream } = parsed;

    if (stream) {
      await handleStreamingMode(res, endpoint, headers, requestBody);
      return;
    }

    await handleNonStreamingMode(res, endpoint, headers, requestBody);
  } catch (err) {
    console.error("LLM Proxy error:", err);
    return res.status(500).json({
      error: "Proxy request failed",
      message: err.message,
    });
  }
}
