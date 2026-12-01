import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement } from "react";
/**
 * @vitest-environment jsdom
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../../hooks/useAuth";

// ── Mocks ──────────────────────────────────────────────────────────────────────

const mockFetch = vi.fn();
vi.stubGlobal("fetch", mockFetch);

// ── Helpers ────────────────────────────────────────────────────────────────────

// Convert a thrown unknown value to an Error instance.
// Extracted to avoid nested ternary (S3358) and Object default
// stringification (S6551) in the catch block.
function toError(e: unknown): Error {
  if (e instanceof Error) return e;
  if (typeof e === "object" && e !== null) return new Error(JSON.stringify(e));
  if (typeof e === "string" || typeof e === "number" || typeof e === "boolean")
    return new Error(String(e));
  return new Error(`Unknown error (${typeof e})`);
}

function mockResponse({
  ok,
  status = 200,
  data = {},
}: {
  ok: boolean;
  status?: number;
  data?: unknown;
}) {
  const bodyText = typeof data === "string" ? data : JSON.stringify(data);
  return {
    ok,
    status,
    json: () => Promise.resolve(data),
    text: () => Promise.resolve(bodyText),
  };
}

function createWrapper() {
  return ({ children }: { children: React.ReactNode }) =>
    createElement(AuthProvider, null, children);
}

// ── Tests ──────────────────────────────────────────────────────────────────────

describe("useAuth", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    localStorage.clear();
    // Default CSRF token present in storage so tests don't consume mock queue on CSRF prefetch
    sessionStorage.setItem("csrfToken", "test-csrf-token");
    // Default: no token, so no validate call needed
    mockFetch.mockResolvedValue(
      mockResponse({
        ok: false,
        status: 401,
        data: { detail: "Not authenticated" },
      }),
    );
  });

  it("throws error when useAuth is used outside AuthProvider", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() => {
      renderHook(() => useAuth());
    }).toThrow("useAuth must be used within an AuthProvider");
    spy.mockRestore();
  });

  it("starts with no user and not authenticated after loading", async () => {
    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
  });

  it("performs login and sets user with tokens", async () => {
    const mockUser = { id: "1", email: "engineer@etap.com", name: "Engineer", role: "admin" };
    // First call: POST /login returns tokens
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: {
          access_token: "test-access-token",
          refresh_token: "test-refresh-token",
        },
      }),
    );
    // Second call: GET /me returns the user profile
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: mockUser,
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await act(async () => {
      await result.current.login("engineer@etap.com", "test-password-123"); // NOSONAR — S2068: test credentials, not a real password
    });

    // api-config resolveApiBaseUrl() returns "" (same-origin) in jsdom
    // because window.location.hostname === "localhost".
    expect(mockFetch).toHaveBeenCalledWith(
      "/api/v1/auth/login",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ username: "engineer@etap.com", password: "test-password-123" }), // NOSONAR — S2068: test-only credential
      }),
    );

    expect(sessionStorage.getItem("authToken")).toBe("test-access-token");
    expect(sessionStorage.getItem("refreshToken")).toBe("test-refresh-token");
    expect(result.current.user).toEqual(mockUser);
    expect(result.current.isAuthenticated).toBe(true);
  });

  it("throws error on failed login", async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: false,
        status: 400,
        data: { detail: "Invalid credentials" },
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await expect(
      act(async () => {
        await result.current.login("bad@example.com", "wrong");
      }),
    ).rejects.toThrow("Invalid credentials");

    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
  });

  it("throws service-unavailable message instead of Invalid credentials on HTTP 502 with empty body", async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: false,
        status: 502,
        data: "",
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await expect(
      act(async () => {
        await result.current.login("engineer@etap.com", "test-password-123"); // NOSONAR — test credentials
      }),
    ).rejects.toThrow("Backend service unavailable (HTTP 502)");
  });

  it("throws error and clears tokens when /me fails after login", async () => {
    // First call: POST /login succeeds and returns tokens
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: {
          access_token: "test-access-token",
          refresh_token: "test-refresh-token",
        },
      }),
    );
    // Second call: GET /me fails (e.g. 500)
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: false,
        status: 500,
        data: { detail: "Internal Server Error" },
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await expect(
      act(async () => {
        await result.current.login("engineer@etap.com", "test-password-123"); // NOSONAR — test credentials
      }),
    ).rejects.toThrow("Could not load user profile after login");

    expect(sessionStorage.getItem("authToken")).toBeNull();
    expect(sessionStorage.getItem("refreshToken")).toBeNull();
    expect(sessionStorage.getItem("csrfToken")).toBeNull();
    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
  });

  it("clears user and tokens on logout", async () => {
    const mockUser = { id: "1", email: "engineer@etap.com", name: "Engineer", role: "admin" };
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: {
          access_token: "test-access-token",
          refresh_token: "test-refresh-token",
        },
      }),
    );
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: mockUser,
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await act(async () => {
      await result.current.login("engineer@etap.com", "password123");
    });

    expect(result.current.isAuthenticated).toBe(true);

    act(() => {
      result.current.logout();
    });

    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(sessionStorage.getItem("authToken")).toBeNull();
    expect(sessionStorage.getItem("refreshToken")).toBeNull();
  });

  it("validates existing token on mount and sets user", async () => {
    sessionStorage.setItem("authToken", "existing-token");
    const mockUser = { id: "2", email: "existing@etap.com", name: "Existing User", role: "user" };
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: mockUser,
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    // api-config resolveApiBaseUrl() returns "" (same-origin) in jsdom
    // because window.location.hostname === "localhost".
    expect(mockFetch).toHaveBeenCalledWith(
      "/api/v1/auth/me",
      expect.objectContaining({
        headers: expect.objectContaining({
          Authorization: "Bearer existing-token",
        }),
      }),
    );

    expect(result.current.user).toEqual(mockUser);
    expect(result.current.isAuthenticated).toBe(true);
  });

  it("removes invalid token on mount", async () => {
    sessionStorage.setItem("authToken", "invalid-token");
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: false,
        status: 401,
        data: { detail: "Token expired" },
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(sessionStorage.getItem("authToken")).toBeNull();
    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
  });

  it("refreshes token successfully", async () => {
    sessionStorage.setItem("refreshToken", "old-refresh-token");
    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: { access_token: "new-access-token" },
      }),
    );

    await act(async () => {
      await result.current.refreshToken();
    });

    // api-config resolveApiBaseUrl() returns "" (same-origin) in jsdom
    // because window.location.hostname === "localhost".
    expect(mockFetch).toHaveBeenCalledWith(
      "/api/v1/auth/refresh",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          Authorization: "Bearer old-refresh-token",
        }),
      }),
    );

    expect(sessionStorage.getItem("authToken")).toBe("new-access-token");
  });

  it("logs out when refresh token fails", async () => {
    sessionStorage.setItem("authToken", "old-token");
    sessionStorage.setItem("refreshToken", "expired-refresh-token");

    // Mount validation succeeds
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: { id: "1", email: "user@etap.com", name: "User", role: "user" },
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isAuthenticated).toBe(true);
    });

    // Refresh fails - mock non-ok response
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: false,
        status: 401,
        data: {},
      }),
    );

    // Call refreshToken and catch the error
    let refreshError: Error | undefined;
    await act(async () => {
      try {
        await result.current.refreshToken();
        refreshError = undefined;
      } catch (e: unknown) {
        refreshError = toError(e);
      }
    });

    expect(refreshError?.message).toBe("Refresh token failed");

    // After refresh failure, logout is called which clears user
    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
  });

  it("fetches fresh CSRF token when missing in storage", async () => {
    sessionStorage.removeItem("csrfToken");
    mockFetch.mockResolvedValueOnce(
      mockResponse({
        ok: true,
        data: { token: "fresh-csrf-token" },
      }),
    );

    const { result } = renderHook(() => useAuth(), { wrapper: createWrapper() });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await waitFor(() => {
      expect(sessionStorage.getItem("csrfToken")).toBe("fresh-csrf-token");
    });
  });
});
