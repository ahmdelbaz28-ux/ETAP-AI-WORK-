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

const ALLOWED_UPSTREAM_HOSTS = new Set([
  "bazahmedux-ahmedetap.hf.space",
]);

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

  if (parsed.protocol !== "https:") {
    return { valid: false, error: `Invalid protocol '${parsed.protocol}' in ORIGIN_URL; HTTPS required` };
  }

  if (parsed.port && parsed.port !== "443") {
    return { valid: false, error: `Custom port '${parsed.port}' not permitted in ORIGIN_URL` };
  }

  if (parsed.username || parsed.password) {
    return { valid: false, error: "Embedded credentials not permitted in ORIGIN_URL" };
  }

  for (const denied of PRODUCTION_HOST_DENYLIST) {
    if (parsed.hostname.toLowerCase() === denied.toLowerCase()) {
      return {
        valid: false,
        error: `SECURITY VIOLATION: ORIGIN_URL points to production host '${denied}'`,
      };
    }
  }

  if (!ALLOWED_UPSTREAM_HOSTS.has(parsed.hostname.toLowerCase())) {
    return {
      valid: false,
      error: `SECURITY VIOLATION: ORIGIN_URL host '${parsed.hostname}' is not in ALLOWED_UPSTREAM_HOSTS`,
    };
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
        return new Response(null, { status: 204, headers: corsHeaders });
      }
      return new Response("Disallowed CORS origin", {
        status: 403,
        headers: { "Vary": "Origin" },
      });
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

    const workerBuildSha = env.WORKER_BUILD_SHA || "UNSET_WORKER_BUILD_SHA";
    const workerName = env.WORKER_NAME || "ahmedetap-staging-proxy";
    const workerEnv = env.ENVIRONMENT || "staging";

    // 0. Worker Identity & Health Endpoint (handled directly by Worker)
    if (normalizedPath === "/worker-version" || normalizedPath === "/api/v1/worker-version") {
      const workerInfo = {
        worker_name: workerName,
        worker_build_sha: workerBuildSha,
        environment: workerEnv,
        configured_origin: originCheck.cleanUrl,
        compatibility_date: "2024-09-01",
        status: "operational",
        websocket_proxy_supported: true,
      };
      const idHeaders = {
        "Content-Type": "application/json",
        "Cache-Control": "no-store, no-cache",
        "X-Worker-Name": workerName,
        "X-Worker-Build-Sha": workerBuildSha,
        "X-Worker-Environment": workerEnv,
      };
      if (isAllowedCors) {
        idHeaders["Access-Control-Allow-Origin"] = clientOrigin;
        idHeaders["Access-Control-Allow-Credentials"] = "true";
      }
      idHeaders["Vary"] = "Origin";
      return new Response(JSON.stringify(workerInfo, null, 2), {
        status: 200,
        headers: idHeaders,
      });
    }

    // 3. Assert that the final target origin equals the configured staging origin
    if (targetUrl.origin !== baseOriginUrl.origin || targetUrl.hostname !== baseOriginUrl.hostname) {
      return new Response(
        JSON.stringify({
          error: "ORIGIN_TAMPERING_DETECTED",
          message: "Request path altered target origin or hostname.",
        }),
        {
          status: 400,
          headers: {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
            "X-Worker-Name": workerName,
            "X-Worker-Build-Sha": workerBuildSha,
            "X-Worker-Environment": workerEnv,
          },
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
      // 2a. Origin Header Verification for WebSocket
      const wsClientOrigin = (request.headers.get("Origin") || "").trim().toLowerCase();
      const ALLOWED_WS_ORIGINS = new Set([
        "https://etap-ai-work-staging.vercel.app",
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
      ]);
      if (wsClientOrigin && !ALLOWED_WS_ORIGINS.has(wsClientOrigin)) {
        return new Response(
          JSON.stringify({
            error: "CROSS_ORIGIN_WEBSOCKET_FORBIDDEN",
            message: `WebSocket connection rejected from unauthorized Origin '${wsClientOrigin}'.`,
          }),
          {
            status: 403,
            headers: {
              "Content-Type": "application/json",
              "Cache-Control": "no-store",
              "X-Worker-Name": workerName,
              "X-Worker-Build-Sha": workerBuildSha,
              "X-Worker-Environment": workerEnv,
            },
          }
        );
      }

      // 2b. Strict Path Validation: Allow ONLY authorized WebSocket endpoints.
      // /ws/sessions/{id}  — per-session event stream (ticket/JWT auth upstream)
      // /ws/notifications  — real-time notifications (JWT via subprotocol/
      //                      Authorization header auth upstream). This path was
      //                      previously rejected, which permanently broke the
      //                      UI notification feed ("Real-time notifications
      //                      offline — retrying") for every staging user.
      //                      Authentication is still enforced by the backend
      //                      (_authenticate_notifications_ws) — the worker only
      //                      widens the path allowlist, never bypasses auth.
      const WS_ALLOWED_PATH_PREFIXES = ["/ws/sessions/", "/ws/notifications"];
      if (!WS_ALLOWED_PATH_PREFIXES.some((p) => normalizedPath.startsWith(p))) {
        return new Response(
          JSON.stringify({
            error: "FORBIDDEN_WS_PATH",
            message: "WebSocket connection is only permitted on authorized /ws/sessions/ and /ws/notifications endpoints.",
          }),
          {
            status: 403,
            headers: {
              "Content-Type": "application/json",
              "Cache-Control": "no-store",
              "X-Worker-Name": workerName,
              "X-Worker-Build-Sha": workerBuildSha,
              "X-Worker-Environment": workerEnv,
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
            headers: {
              "Content-Type": "application/json",
              "Cache-Control": "no-store",
              "X-Worker-Name": workerName,
              "X-Worker-Build-Sha": workerBuildSha,
              "X-Worker-Environment": workerEnv,
            },
          }
        );
      }

      // 2c. Cloudflare Worker WebSocket Pairing & Proxying
      try {
        const [client, server] = Object.values(new WebSocketPair());
        server.accept();

        const wsHeaders = new Headers(newHeaders);
        wsHeaders.set("Upgrade", "websocket");

        const upstreamResp = await fetch(targetUrl.toString(), {
          method: "GET",
          headers: wsHeaders,
        });

        const upstreamWs = upstreamResp.webSocket;
        if (!upstreamWs) {
          const upstreamStatus = (upstreamResp.status >= 400 && upstreamResp.status < 600)
            ? upstreamResp.status
            : 502;
          return new Response(
            JSON.stringify({
              error: "UPSTREAM_WEBSOCKET_HANDSHAKE_FAILED",
              message: "Upstream origin did not upgrade connection to WebSocket.",
              upstream_status: upstreamResp.status,
            }),
            {
              status: upstreamStatus,
              headers: {
                "Content-Type": "application/json",
                "Cache-Control": "no-store",
                "X-Worker-Name": workerName,
                "X-Worker-Build-Sha": workerBuildSha,
                "X-Worker-Environment": workerEnv,
              },
            }
          );
        }

        upstreamWs.accept();

        // Bidirectional message forwarding
        server.addEventListener("message", (event) => {
          try {
            upstreamWs.send(event.data);
          } catch (e) {
            server.close(1011, "Upstream send error");
          }
        });

        upstreamWs.addEventListener("message", (event) => {
          try {
            server.send(event.data);
          } catch (e) {
            upstreamWs.close(1011, "Downstream send error");
          }
        });

        // Close event forwarding
        server.addEventListener("close", (event) => {
          try {
            upstreamWs.close(event.code || 1000, event.reason || "Normal closure");
          } catch {}
        });

        upstreamWs.addEventListener("close", (event) => {
          try {
            server.close(event.code || 1000, event.reason || "Upstream closure");
          } catch {}
        });

        // Error event handling
        server.addEventListener("error", () => {
          try {
            upstreamWs.close(1011, "Client socket error");
          } catch {}
        });

        upstreamWs.addEventListener("error", () => {
          try {
            server.close(1011, "Upstream socket error");
          } catch {}
        });

        const wsRespHeaders = new Headers();
        if (isAllowedCors) {
          wsRespHeaders.set("Access-Control-Allow-Origin", clientOrigin);
          wsRespHeaders.set("Access-Control-Allow-Credentials", "true");
        }
        wsRespHeaders.set("X-Worker-Name", workerName);
        wsRespHeaders.set("X-Worker-Build-Sha", workerBuildSha);
        wsRespHeaders.set("X-Worker-Environment", workerEnv);

        return new Response(null, {
          status: 101,
          webSocket: client,
          headers: wsRespHeaders,
        });
      } catch (err) {
        return new Response(
          JSON.stringify({
            error: "STAGING_WS_UPSTREAM_UNREACHABLE",
            message: `Failed to establish WebSocket with staging upstream: ${err.message || String(err)}`,
          }),
          {
            status: 502,
            headers: {
              "Content-Type": "application/json",
              "Cache-Control": "no-store",
              "X-Worker-Name": workerName,
              "X-Worker-Build-Sha": workerBuildSha,
              "X-Worker-Environment": workerEnv,
            },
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
      respHeaders.set("X-Worker-Name", workerName);
      respHeaders.set("X-Worker-Build-Sha", workerBuildSha);
      respHeaders.set("X-Worker-Environment", workerEnv);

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
            "X-Worker-Name": workerName,
            "X-Worker-Build-Sha": workerBuildSha,
            "X-Worker-Environment": workerEnv,
          },
        }
      );
    }
  },
};
