/**
 * @vitest-environment jsdom
 *
 * The admin pages' fetch helpers attach the CSRF token to state-changing requests: without
 * it the API answers 403 "CSRF token missing or invalid" — the invitation, role, permission
 * and email administration writes failed from the interface in production (launch phase 1,
 * item 4 journey).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { adminFetch, withCsrfToken } from "../admin-fetch";

const mocks = vi.hoisted(() => ({
  csrf: vi.fn(),
  token: vi.fn(() => "jwt-admin"),
}));

vi.mock("../api", () => ({ ensureCsrfToken: mocks.csrf }));
vi.mock("../tokenStorage", () => ({ getAuthToken: mocks.token }));

const RESPONSE = {
  ok: true,
  status: 200,
  text: async () => '{"ok":true}',
  json: async () => ({ ok: true }),
};

describe("withCsrfToken", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.csrf.mockResolvedValue("csrf-token");
  });

  it("attaches the token to a state-changing request", async () => {
    await expect(withCsrfToken({ Authorization: "Bearer x" }, "POST")).resolves.toEqual({
      Authorization: "Bearer x",
      "X-CSRF-Token": "csrf-token",
    });
    await expect(withCsrfToken({}, "delete")).resolves.toEqual({ "X-CSRF-Token": "csrf-token" });
    expect(mocks.csrf).toHaveBeenCalledTimes(2);
  });

  it("leaves safe methods and an explicit header untouched", async () => {
    expect(await withCsrfToken({ a: "1" }, "GET")).toEqual({ a: "1" });
    expect(await withCsrfToken({ a: "1" }, undefined)).toEqual({ a: "1" });
    expect(await withCsrfToken({ "X-CSRF-Token": "given" }, "POST")).toEqual({
      "X-CSRF-Token": "given",
    });
    expect(mocks.csrf).not.toHaveBeenCalled();
  });

  it("sends the request without the header when no token could be obtained", async () => {
    mocks.csrf.mockResolvedValue(null);
    expect(await withCsrfToken({}, "POST")).toEqual({});
  });
});

describe("adminFetch", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.csrf.mockResolvedValue("csrf-token");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends X-CSRF-Token on POST and the bearer token, not on GET", async () => {
    const fetchMock = vi.fn(async () => RESPONSE);
    vi.stubGlobal("fetch", fetchMock);
    await adminFetch("/api/v1/email-digest/schedule/run", { method: "POST", body: "{}" });
    await adminFetch("/api/v1/email-digest/config");
    const postHeaders = fetchMock.mock.calls[0][1].headers as Record<string, string>;
    const getHeaders = fetchMock.mock.calls[1][1].headers as Record<string, string>;
    expect(postHeaders["X-CSRF-Token"]).toBe("csrf-token");
    expect(postHeaders.Authorization).toBe("Bearer jwt-admin");
    expect(getHeaders["X-CSRF-Token"]).toBeUndefined();
    expect(getHeaders.Authorization).toBe("Bearer jwt-admin");
  });
});
