// tests/test_cloudflare_worker_staging.mjs
import assert from "node:assert";
import worker from "../cloudflare/worker.staging.js";

const STAGING_ORIGIN = "https://bazahmedux-ahmedetap.hf.space";
const env = { ORIGIN_URL: STAGING_ORIGIN };
const ctx = {};

// Save global fetch
const originalFetch = globalThis.fetch;

async function runTests() {
  console.log("=== Running Cloudflare Worker Staging Security Tests ===");

  // Test 1: Reject protocol-relative path //evil.example/steal
  {
    console.log("Test 1: Protocol-relative path //evil.example/steal");
    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev//evil.example/steal", {
      headers: { Authorization: "Bearer secret-token", "X-API-Key": "secret-key" },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 400, "Must reject protocol-relative path with 400");
    const body = await res.json();
    assert.strictEqual(body.error, "MALFORMED_OR_BYPASS_PATH_REJECTED");
    console.log("  [PASS] Successfully rejected with 400");
  }

  // Test 2: Reject encoded protocol-relative path /%2fevil.com
  {
    console.log("Test 2: Encoded protocol-relative path /%2fevil.com");
    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/%2fevil.com/data");
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 400, "Must reject encoded protocol-relative path with 400");
    const body = await res.json();
    assert.strictEqual(body.error, "MALFORMED_OR_BYPASS_PATH_REJECTED");
    console.log("  [PASS] Successfully rejected with 400");
  }

  // Test 3: Reject backslash bypass /\\evil.com
  {
    console.log("Test 3: Backslash bypass /\\\\evil.com");
    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/\\evil.com");
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 400, "Must reject backslash path with 400");
    console.log("  [PASS] Successfully rejected with 400");
  }

  // Test 4: Ordinary valid API path forwarding
  {
    console.log("Test 4: Ordinary valid API path forwarding to staging origin");
    let requestedUrl = null;
    let forwardedAuth = null;
    globalThis.fetch = async (url, opts) => {
      requestedUrl = url;
      forwardedAuth = opts.headers.get("Authorization");
      return new Response(JSON.stringify({ status: "healthy" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/api/v1/health?param=1", {
      headers: { Authorization: "Bearer staging-token", "X-API-Key": "my-api-key" },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 200);
    assert.strictEqual(requestedUrl, "https://bazahmedux-ahmedetap.hf.space/api/v1/health?param=1");
    assert.strictEqual(forwardedAuth, "Bearer staging-token");
    console.log("  [PASS] Correctly forwarded to staging origin:", requestedUrl);
  }

  // Test 5: Reject external redirect to evil.com and protect credentials
  {
    console.log("Test 5: Reject external redirect and prevent credential leakage");
    globalThis.fetch = async (url, opts) => {
      // Simulate upstream returning 302 redirect to external domain
      return new Response(null, {
        status: 302,
        headers: { Location: "https://evil.attacker.com/steal-credentials" },
      });
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/api/v1/login", {
      headers: { Authorization: "Bearer sensitive-jwt", "X-API-Key": "sensitive-api-key" },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 502, "Must reject cross-origin redirect with 502");
    const body = await res.json();
    assert.strictEqual(body.error, "CROSS_ORIGIN_REDIRECT_BLOCKED");
    assert.strictEqual(body.attempted_origin, "https://evil.attacker.com");
    console.log("  [PASS] External redirect safely blocked with 502");
  }

  // Test 6: Safe same-origin redirect followed
  {
    console.log("Test 6: Safe same-origin redirect followed within staging origin");
    let fetchCount = 0;
    globalThis.fetch = async (url, opts) => {
      fetchCount++;
      if (fetchCount === 1) {
        return new Response(null, {
          status: 307,
          headers: { Location: "/api/v1/final-endpoint" },
        });
      }
      return new Response(JSON.stringify({ redirected: true, url }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/api/v1/start");
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 200);
    const body = await res.json();
    assert.strictEqual(body.redirected, true);
    assert.strictEqual(body.url, "https://bazahmedux-ahmedetap.hf.space/api/v1/final-endpoint");
    console.log("  [PASS] Same-origin redirect followed properly");
  }

  // Test 7: Preservation of genuine SSE streaming responses
  {
    console.log("Test 7: Preservation of genuine SSE streaming response");
    const sseChunks = ["data: {\"chunk\": 1}\n\n", "data: {\"chunk\": 2}\n\n", "event: end\ndata: {}\n\n"];
    const stream = new ReadableStream({
      start(controller) {
        for (const chunk of sseChunks) {
          controller.enqueue(new TextEncoder().encode(chunk));
        }
        controller.close();
      },
    });

    globalThis.fetch = async (url, opts) => {
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream; charset=utf-8" },
      });
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/api/v1/chat/stream");
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 200);
    assert.strictEqual(res.headers.get("Content-Type"), "text/event-stream; charset=utf-8");
    assert.strictEqual(res.headers.get("X-Accel-Buffering"), "no");
    assert.strictEqual(res.headers.get("Cache-Control"), "no-cache, no-transform");

    const reader = res.body.getReader();
    const received = [];
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      received.push(decoder.decode(value));
    }
    const combined = received.join("");
    assert.ok(combined.includes("{\"chunk\": 1}"));
    assert.ok(combined.includes("{\"chunk\": 2}"));
    console.log("  [PASS] SSE streaming headers and payload stream verified");
  }

  // Test 8: WebSocket upgrade on authorized /ws/sessions/ endpoint (preserves 101)
  {
    console.log("Test 8: WebSocket upgrade on authorized /ws/sessions/ endpoint");
    let forwardedUrl = null;
    let forwardedUpgrade = null;
    const fakeWebSocket = { dummy: "ws" };

    globalThis.fetch = async (url, opts) => {
      forwardedUrl = url;
      forwardedUpgrade = opts.headers.get("Upgrade");
      const resp = {
        status: 101,
        statusText: "Switching Protocols",
        headers: new Headers({
          Upgrade: "websocket",
          Connection: "Upgrade",
          "Sec-WebSocket-Accept": "fake-accept",
        }),
        webSocket: fakeWebSocket,
      };
      return resp;
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/ws/sessions/sess-abc?ticket=tok-123", {
      headers: {
        Upgrade: "websocket",
        Connection: "Upgrade",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version": "13",
      },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 101, "Must return 101 Switching Protocols");
    assert.strictEqual(res.webSocket, fakeWebSocket, "Must preserve native webSocket object");
    assert.strictEqual(forwardedUrl, "https://bazahmedux-ahmedetap.hf.space/ws/sessions/sess-abc?ticket=tok-123");
    assert.strictEqual(forwardedUpgrade, "websocket");
    console.log("  [PASS] WebSocket upgrade successfully forwarded with 101 preserved");
  }

  // Test 9: Reject WebSocket upgrade on unauthorized path with 403
  {
    console.log("Test 9: Reject WebSocket upgrade on unauthorized path (/admin/ws)");
    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/admin/ws", {
      headers: {
        Upgrade: "websocket",
        Connection: "Upgrade",
      },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 403, "Must reject unauthorized WS path with 403");
    const body = await res.json();
    assert.strictEqual(body.error, "FORBIDDEN_WS_PATH");
    console.log("  [PASS] Unauthorized WebSocket path rejected with 403");
  }

  // Test 10: Reject upstream redirect on WebSocket upgrade with 502
  {
    console.log("Test 10: Reject upstream redirect on WebSocket upgrade");
    globalThis.fetch = async (url, opts) => {
      return new Response(null, {
        status: 302,
        headers: { Location: "/ws/sessions/other" },
      });
    };

    const req = new Request("https://ahmedetap-staging-proxy.ahmedetap.workers.dev/ws/sessions/sess-redirect?ticket=t1", {
      headers: {
        Upgrade: "websocket",
        Connection: "Upgrade",
      },
    });
    const res = await worker.fetch(req, env, ctx);
    assert.strictEqual(res.status, 502, "Must reject redirect on WS upgrade with 502");
    const body = await res.json();
    assert.strictEqual(body.error, "WS_REDIRECT_FORBIDDEN");
    console.log("  [PASS] Upstream redirect on WebSocket upgrade strictly rejected with 502");
  }

  // Restore global fetch
  globalThis.fetch = originalFetch;
  console.log("\nALL CLOUDFLARE WORKER STAGING SECURITY TESTS PASSED!\n");
}

runTests().catch((err) => {
  globalThis.fetch = originalFetch;
  console.error("Test failed:", err);
  process.exit(1);
});
