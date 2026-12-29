import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// @ts-expect-error -- plain ESM Vercel serverless function (no type declarations)
import handler from "../../api/llm-proxy";

type MockRes = {
  statusCode: number;
  body: unknown;
  headers: Record<string, string>;
  status(code: number): MockRes;
  json(payload: unknown): MockRes;
  end(): MockRes;
  setHeader(name: string, value: string): void;
  write(chunk: string): boolean;
};

function mockRes(): MockRes {
  const res: MockRes = {
    statusCode: 0,
    body: undefined,
    headers: {},
    status(code) {
      res.statusCode = code;
      return res;
    },
    json(payload) {
      res.body = payload;
      return res;
    },
    end() {
      return res;
    },
    setHeader(name, value) {
      res.headers[name] = value;
    },
    write(chunk) {
      res.body = `${res.body ?? ""}${chunk}`;
      return true;
    },
  };
  return res;
}

function mockReq(body: unknown, method = "POST", authorization = "Bearer good", origin = "https://app.example") {
  return { method, headers: { origin, authorization }, body } as never;
}

function okAuth(id = "user-42") {
  return { status: 200, json: async () => ({ id }) } as unknown as Response;
}

describe("ui/api/llm-proxy — H9 session authentication and rate limiting", () => {
  const OLD_ENV = { ...process.env };

  beforeEach(() => {
    vi.stubEnv("VERCEL_ENV", "development");
    vi.stubEnv("PLATFORM_API_BASE_URL", "https://backend.example");
    vi.stubEnv("LLM_PROXY_ALLOWED_ORIGIN", "https://app.example");
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    process.env = { ...OLD_ENV };
  });

  it("answers OPTIONS without authenticating and rejects non-POST methods", async () => {
    const res = mockRes();
    await handler(mockReq({}, "OPTIONS"), res);
    expect(res.statusCode).toBe(200);

    const res405 = mockRes();
    await handler(mockReq({}, "GET"), res405);
    expect(res405.statusCode).toBe(405);
    expect((fetch as ReturnType<typeof vi.fn>).mock.calls.length).toBe(0);
  });

  it("refuses a request without a session (401) before touching the upstream", async () => {
    const res = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", ""), res);
    expect(res.statusCode).toBe(401);
    expect((fetch as ReturnType<typeof vi.fn>).mock.calls.length).toBe(0);
  });

  it("fails closed (503) when the backend base URL is not configured", async () => {
    vi.stubEnv("PLATFORM_API_BASE_URL", "");
    const res = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }), res);
    expect(res.statusCode).toBe(503);
    expect((fetch as ReturnType<typeof vi.fn>).mock.calls.length).toBe(0);
  });

  it("forwards the session to the backend and proxies the request once authenticated", async () => {
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/api/v1/auth/me")) return okAuth("user-42");
      return { status: 200, text: async () => JSON.stringify({ ok: true, echo: url }) } as unknown as Response;
    });
    const res = mockRes();
    await handler(
      mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "sk-upstream", body: { model: "gpt-5.5" } }),
      res,
    );
    expect(res.statusCode).toBe(200);
    expect(res.body).toEqual({ ok: true, echo: "https://api.openai.com/v1/chat/completions" });
    const [authUrl, authInit] = fetchMock.mock.calls[0];
    expect(authUrl).toBe("https://backend.example/api/v1/auth/me");
    expect((authInit as RequestInit).headers).toEqual({ Authorization: "Bearer good" });
    const [, upstreamInit] = fetchMock.mock.calls[1];
    expect((upstreamInit as RequestInit).headers).toMatchObject({ Authorization: "Bearer sk-upstream" });
    expect(res.headers["Access-Control-Allow-Origin"]).toBe("https://app.example");
  });

  it("rate-limits the 31st request of a subject in the window (429 + Retry-After)", async () => {
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) =>
      url.endsWith("/api/v1/auth/me") ? okAuth("user-rate") : { status: 200, text: async () => "{}" } as unknown as Response,
    );
    let last = mockRes();
    for (let i = 0; i < 31; i++) {
      last = mockRes();
      await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", "Bearer rate"), last);
    }
    expect(last.statusCode).toBe(429);
    expect(Number(last.headers["Retry-After"])).toBeGreaterThan(0);
  });

  it("rejects endpoints outside the allowlist (SSRF guard) and malformed payloads", async () => {
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) => (url.endsWith("/api/v1/auth/me") ? okAuth("user-ssrf") : { status: 500 } as unknown as Response));
    const blocked = mockRes();
    await handler(mockReq({ endpoint: "http://169.254.169.254/latest/meta-data", apiKey: "k", body: {} }, "POST", "Bearer ssrf"), blocked);
    expect(blocked.statusCode).toBe(403);

    const malformed = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions" }, "POST", "Bearer ssrf"), malformed);
    expect(malformed.statusCode).toBe(400);
  });

  it("returns 500 when the upstream fetch throws", async () => {
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/api/v1/auth/me")) return okAuth("user-err");
      throw new Error("ECONNREFUSED");
    });
    const res = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", "Bearer err"), res);
    expect(res.statusCode).toBe(500);
    expect((res.body as { message: string }).message).toBe("ECONNREFUSED");
  });

  it("enforces the production CORS policy (fail closed)", async () => {
    vi.stubEnv("VERCEL_ENV", "production");
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) =>
      url.endsWith("/api/v1/auth/me") ? okAuth("user-cors") : { status: 200, text: async () => "{}" } as unknown as Response,
    );
    const ok = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", "Bearer cors"), ok);
    expect([200, 429]).toContain(ok.statusCode); // passed the CORS gate and reached authentication

    const denied = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", "Bearer cors", "https://evil.example"), denied);
    expect(denied.statusCode).toBe(403);

    vi.stubEnv("LLM_PROXY_ALLOWED_ORIGIN", "");
    vi.stubEnv("ALLOWED_ORIGINS", "");
    const unconfigured = mockRes();
    await handler(mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: {} }, "POST", "Bearer cors"), unconfigured);
    expect(unconfigured.statusCode).toBe(403);
  });

  it("streams an upstream error as an SSE error frame in streaming mode", async () => {
    const fetchMock = fetch as ReturnType<typeof vi.fn>;
    fetchMock.mockImplementation(async (url: string) =>
      url.endsWith("/api/v1/auth/me")
        ? okAuth("user-stream")
        : ({ ok: false, status: 502, text: async () => "bad gateway" } as unknown as Response),
    );
    const res = mockRes();
    await handler(
      mockReq({ endpoint: "https://api.openai.com/v1/chat/completions", apiKey: "k", body: { stream: true }, stream: true }, "POST", "Bearer stream"),
      res,
    );
    expect(String(res.body)).toContain('"status":502');
    expect(res.headers["Content-Type"]).toBe("text/event-stream");
  });
});
