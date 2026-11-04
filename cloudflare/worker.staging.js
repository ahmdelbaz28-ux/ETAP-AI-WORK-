/**
 * Cloudflare Worker — Dedicated Staging Reverse Proxy for AhmedETAP Platform
 *
 * Dedicated staging proxy isolating the staging environment on workers.dev.
 * Upstream origin is strictly dynamically configured and validated.
 *
 * Invariants:
 * 1. ZERO production fallback: The production Hugging Face origin is explicitly forbidden.
 * 2. Fail-closed: An unset or invalid ORIGIN_URL returns HTTP 503.
 * 3. Transparent streaming: SSE text/event-stream responses are passed unbuffered.
 * 4. Staging CORS: Handles preflight and attaches CORS for staging Vercel frontend.
 * 5. No caching: All engineering calculations and chat streams are strictly no-store.
 */

// ─── Security Configuration & Origin Validation ─────────────────────────────

const PRODUCTION_HOST_DENYLIST = [
  "ahmdelbaz28-ahmedetap-platform.hf.space",
  "etap-ai-work.vercel.app",
  "ahmdelbaz28.com",
];

const ALLOWED_CORS_ORIGINS = new Set([
  "https://etap-ai-work-staging.vercel.app",
  "http://localhost:5173",
  "http://localhost:3000",
  "http://127.0.0.1:5173",
  "http://127.0.0.1:3000",
]);

function validateOrigin(originUrl) {
  if (!originUrl || typeof originUrl !== "string") {
    return { valid: false, error: "ORIGIN_URL environment variable is missing or empty" };
  }
  const trimmed = originUrl.trim().replace(/\/+$/, "");
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { valid: false, error: `ORIGIN_URL '${originUrl}' is not a valid URL` };
  }

  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return { valid: false, error: `Invalid protocol '${parsed.protocol}' in ORIGIN_URL` };
  }

  for (const denied of PRODUCTION_HOST_DENYLIST) {
    if (parsed.hostname.toLowerCase() === denied.toLowerCase()) {
      return {
        valid: false,
        error: `SECURITY VIOLATION: ORIGIN_URL points to production host '${denied}'`,
      };
    }
  }

  return { valid: true, cleanUrl: trimmed, hostname: parsed.hostname };
}

// ─── Main Worker Export ─────────────────────────────────────────────────────

export default {
  async fetch(request, env, ctx) {
    const originCheck = validateOrigin(env.ORIGIN_URL);
    if (!originCheck.valid) {
      return new Response(
        JSON.stringify({
          error: "STAGING_ORIGIN_NOT_CONFIGURED",
          message: originCheck.error,
          environment: "staging",
        }),
        {
          status: 503,
          headers: {
            "Content-Type": "application/json",
            "Cache-Control": "no-store, no-cache",
          },
        }
      );
    }

    const clientOrigin = request.headers.get("Origin") || "";
    const isAllowedCors = ALLOWED_CORS_ORIGINS.has(clientOrigin);

    // Handle OPTIONS Preflight
    if (request.method === "OPTIONS") {
      const corsHeaders = {
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, PATCH, OPTIONS",
        "Access-Control-Allow-Headers":
          "Authorization, Content-Type, X-User-LLM-Key, X-User-LLM-Provider, X-CSRF-Token, X-API-Key, Accept",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
      };
      if (isAllowedCors) {
        corsHeaders["Access-Control-Allow-Origin"] = clientOrigin;
        corsHeaders["Access-Control-Allow-Credentials"] = "true";
      } else {
        corsHeaders["Access-Control-Allow-Origin"] = "https://etap-ai-work-staging.vercel.app";
      }
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    // 1. Build and sanitize target upstream URL
    const baseOriginUrl = new URL(originCheck.cleanUrl);
    const reqUrl = new URL(request.url);

    // 4. Reject malformed or origin-changing paths (protocol-relative, backslash, null bytes, double slash)
    const rawPath = reqUrl.pathname;
    let decodedPath = rawPath;
    try {
      decodedPath = decodeURIComponent(rawPath);
    } catch {
      return new Response(
        JSON.stringify({
          error: "MALFORMED_PATH_ENCODING",
          message: "Malformed URL path encoding.",
        }),
        {
          status: 400,
          headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
        }
      );
    }

    if (
      rawPath.startsWith("//") ||
      rawPath.startsWith("/\\") ||
      rawPath.startsWith("\\") ||
      rawPath.includes("\\") ||
      rawPath.includes("\0") ||
      decodedPath.startsWith("//") ||
      decodedPath.startsWith("/\\") ||
      decodedPath.startsWith("\\") ||
      decodedPath.includes("\\") ||
      decodedPath.includes("\0")
    ) {
      return new Response(
        JSON.stringify({
          error: "MALFORMED_OR_BYPASS_PATH_REJECTED",
          message: "Protocol-relative or malformed request paths are strictly rejected.",
        }),
        {
          status: 400,
          headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
        }
      );
    }

    // Construct target URL directly on the fixed base origin URL
    const targetUrl = new URL(baseOriginUrl.toString());
    const normalizedPath = rawPath.startsWith("/") ? rawPath : `/${rawPath}`;
    targetUrl.pathname = normalizedPath;
    targetUrl.search = reqUrl.search;

    // 3. Assert that the final target origin equals the configured staging origin
    if (targetUrl.origin !== baseOriginUrl.origin || targetUrl.hostname !== baseOriginUrl.hostname) {
      return new Response(
        JSON.stringify({
          error: "ORIGIN_TAMPERING_DETECTED",
          message: "Request path altered target origin or hostname.",
        }),
        {
          status: 400,
          headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
        }
      );
    }

    // Forward headers
    const newHeaders = new Headers(request.headers);
    newHeaders.set("Host", originCheck.hostname);
    newHeaders.set("X-Forwarded-Host", reqUrl.host);
    newHeaders.set("X-Forwarded-Proto", reqUrl.protocol.replace(":", ""));
    newHeaders.set("X-Staging-Proxy", "ahmedetap-staging-proxy");

    // 2. WebSocket Upgrade Proxy Handling
    const isWebSocket = (request.headers.get("Upgrade") || "").toLowerCase() === "websocket";
    if (isWebSocket) {
      // 2a. Strict Path Validation: Allow ONLY authorized /ws/sessions/ endpoints
      if (!normalizedPath.startsWith("/ws/sessions/")) {
        return new Response(
          JSON.stringify({
            error: "FORBIDDEN_WS_PATH",
            message: "WebSocket connection is only permitted on authorized /ws/sessions/ endpoints.",
          }),
          {
            status: 403,
            headers: {
              "Content-Type": "application/json",
              "Cache-Control": "no-store",
            },
          }
        );
      }

      // 2b. Same-Origin & Target Assertions
      if (targetUrl.origin !== baseOriginUrl.origin || targetUrl.hostname !== baseOriginUrl.hostname) {
        return new Response(
          JSON.stringify({
            error: "CROSS_ORIGIN_REQUEST_BLOCKED",
            message: "WebSocket upgrade target does not match configured staging origin.",
          }),
          {
            status: 502,
            headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
          }
        );
      }

      // 2c. Forward WebSocket upgrade to upstream origin with redirect: manual
      try {
        const wsUpstreamResp = await fetch(targetUrl.toString(), {
          method: "GET",
          headers: newHeaders,
          redirect: "manual",
        });

        // 2d. Strictly reject any redirects during WebSocket handshake
        if ([301, 302, 303, 307, 308].includes(wsUpstreamResp.status)) {
          return new Response(
            JSON.stringify({
              error: "WS_REDIRECT_FORBIDDEN",
              message: "Upstream redirected a WebSocket upgrade request, which is strictly prohibited.",
            }),
            {
              status: 502,
              headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
            }
          );
        }

        // Return upstream response directly to preserve 101 Switching Protocols & webSocket tunnel
        return wsUpstreamResp;
      } catch (err) {
        return new Response(
          JSON.stringify({
            error: "STAGING_WS_UPSTREAM_UNREACHABLE",
            message: `Failed to establish WebSocket with staging upstream: ${err.message || String(err)}`,
          }),
          {
            status: 502,
            headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
          }
        );
      }
    }

    // Pass request through to upstream with safe redirect enforcement
    try {
      let currentTarget = targetUrl;
      let currentMethod = request.method;
      let currentBody = ["GET", "HEAD"].includes(currentMethod) ? undefined : request.body;
      let currentHeaders = newHeaders;
      let upstreamResp;
      let redirectHops = 0;
      const MAX_REDIRECTS = 3;

      while (true) {
        // Assert origin before fetch
        if (currentTarget.origin !== baseOriginUrl.origin || currentTarget.hostname !== baseOriginUrl.hostname) {
          return new Response(
            JSON.stringify({
              error: "CROSS_ORIGIN_REQUEST_BLOCKED",
              message: "Target or redirect destination does not match configured staging origin.",
            }),
            {
              status: 502,
              headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
            }
          );
        }

        upstreamResp = await fetch(currentTarget.toString(), {
          method: currentMethod,
          headers: currentHeaders,
          body: currentBody,
          redirect: "manual",
        });

        if ([301, 302, 303, 307, 308].includes(upstreamResp.status)) {
          redirectHops++;
          if (redirectHops > MAX_REDIRECTS) {
            return new Response(
              JSON.stringify({
                error: "TOO_MANY_REDIRECTS",
                message: "Staging upstream exceeded redirect hop limit.",
              }),
              {
                status: 502,
                headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
              }
            );
          }

          const location = upstreamResp.headers.get("Location");
          if (!location) {
            break;
          }

          let nextUrl;
          try {
            nextUrl = new URL(location, currentTarget);
          } catch {
            return new Response(
              JSON.stringify({
                error: "INVALID_REDIRECT_URL",
                message: "Upstream returned invalid Location header.",
              }),
              {
                status: 502,
                headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
              }
            );
          }

          // 6. Disable redirects or reject redirects to any origin other than the configured staging origin
          // 5. Credentials are never forwarded outside configured staging origin
          if (nextUrl.origin !== baseOriginUrl.origin || nextUrl.hostname !== baseOriginUrl.hostname) {
            return new Response(
              JSON.stringify({
                error: "CROSS_ORIGIN_REDIRECT_BLOCKED",
                message: "Redirects outside the configured staging origin are strictly forbidden.",
                attempted_origin: nextUrl.origin,
              }),
              {
                status: 502,
                headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
              }
            );
          }

          currentTarget = nextUrl;
          if ([301, 302, 303].includes(upstreamResp.status)) {
            currentMethod = "GET";
            currentBody = undefined;
          }
          continue;
        }
        break;
      }

      // Assemble downstream response
      const respHeaders = new Headers(upstreamResp.headers);

      // Enforce CORS headers on response
      if (isAllowedCors) {
        respHeaders.set("Access-Control-Allow-Origin", clientOrigin);
        respHeaders.set("Access-Control-Allow-Credentials", "true");
      }
      respHeaders.set("Vary", "Origin");

      // SSE Streaming: Disable proxy buffering
      const contentType = (respHeaders.get("Content-Type") || "").toLowerCase();
      if (contentType.includes("text/event-stream")) {
        respHeaders.set("X-Accel-Buffering", "no");
        respHeaders.set("Cache-Control", "no-cache, no-transform");
        respHeaders.set("Connection", "keep-alive");
      } else {
        respHeaders.set("Cache-Control", "no-store");
      }

      // Security headers
      respHeaders.set("X-Content-Type-Options", "nosniff");
      respHeaders.set("X-Frame-Options", "SAMEORIGIN");
      respHeaders.set("Referrer-Policy", "strict-origin-when-cross-origin");

      return new Response(upstreamResp.body, {
        status: upstreamResp.status,
        statusText: upstreamResp.statusText,
        headers: respHeaders,
      });
    } catch (err) {
      return new Response(
        JSON.stringify({
          error: "STAGING_UPSTREAM_UNREACHABLE",
          message: `Failed to reach staging upstream: ${err.message || String(err)}`,
          upstream: originCheck.cleanUrl,
        }),
        {
          status: 502,
          headers: {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
          },
        }
      );
    }
  },
};
