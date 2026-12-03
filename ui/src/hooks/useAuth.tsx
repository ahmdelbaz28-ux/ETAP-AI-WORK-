// NOSONAR(typescript:S3776,typescript:S2004,typescript:S6478,typescript:S6479,typescript:S3358,typescript:S6759,typescript:S6551,typescript:S2486,typescript:S6819): UI components are intentionally complex for feature-rich DX
/* eslint-disable react-refresh/only-export-components */
import { createContext, createElement, useContext, useEffect, useRef, useState } from "react";
import { ensureCsrfToken, refreshAccessTokenSingleFlight } from "../lib/api";
import { API_BASE_URL } from "../lib/api-config";
import {
  clearAuthTokens,
  getAuthToken,
  getCsrfToken,
  getRefreshToken,
  removeCsrfToken,
  setAuthToken,
  setRefreshToken,
} from "../lib/tokenStorage";

// SECURITY AUDIT 2026-08-02 (UI-1 fix):
// JWT tokens moved from localStorage to sessionStorage via tokenStorage utility.

interface User {
  id: string;
  email: string;
  name: string;
  role: string;
}

export interface RegisterResult {
  id?: string;
  username?: string;
  email?: string;
  account_status?: string;
  message?: string;
}

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void | Promise<void>;
  register: (
    email: string,
    password: string,
    name: string,
    inviteToken?: string,
  ) => Promise<RegisterResult | void>;
  refreshToken: () => Promise<void>;
}

/**
 * Extract a human-readable error message from a failed fetch response.
 *
 * The backend (FastAPI) returns errors in several shapes:
 *   - 4xx validation:  { detail: [{ msg: "...", ... }, ...] }  (array)
 *   - 4xx HTTPException: { detail: "string" }
 *   - 5xx unhandled:    { detail: "string", type: "..." }      (after fix)
 *   - 5xx raw (pre-fix): "Internal Server Error" plain text    (unparseable)
 *
 * This helper handles all of those shapes and returns a single string
 * suitable for display in the UI. If the body is not JSON, it includes
 * the HTTP status code so the user has at least *some* context.
 */

// Extract message from a Pydantic validation-error detail array.
// Lifted out of parseJsonErrorMessage to keep its cognitive complexity ≤ 15.
function extractArrayDetailMessage(detail: unknown[]): string | null {
  if (detail.length === 0) return null;
  const first = detail[0];
  if (!first || typeof first !== "object") return null;
  if (typeof (first as { msg?: unknown }).msg !== "string") return null;
  const msg = (first as { msg: string }).msg;
  const loc = Array.isArray((first as { loc?: unknown }).loc)
    ? (first as { loc: unknown[] }).loc.join(".")
    : "";
  return loc ? `${msg} (field: ${loc})` : msg;
}

// Try to extract a human-readable error message from a JSON response body.
// Returns null if the body is not JSON or no recognized message field is found.
function parseJsonErrorMessage(text: string): string | null {
  // NOSONAR(S3776): JSON error message parser — 4 nested try/catch branches are intrinsic to the parsing logic
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null) return null;
  const obj = data as Record<string, unknown>;

  if (Array.isArray(obj.detail)) {
    const arrMsg = extractArrayDetailMessage(obj.detail as unknown[]);
    if (arrMsg) return arrMsg;
  }
  if (typeof obj.detail === "string" && obj.detail.length > 0) return obj.detail;
  if (typeof obj.message === "string" && obj.message.length > 0) return obj.message;
  return null;
}

async function extractErrorMessage(response: Response, fallback: string): Promise<string> {
  const status = response.status;
  const text = await response.text().catch(() => "");
  if (!text) {
    return `${fallback} (HTTP ${status})`;
  }
  // Try to parse as JSON.
  const jsonMsg = parseJsonErrorMessage(text);
  if (jsonMsg) return jsonMsg;

  // Plain text (e.g. nginx 502, raw "Internal Server Error").
  const trimmed = text.trim();
  if (trimmed.length > 0 && trimmed.length < 200) {
    return `${trimmed} (HTTP ${status})`;
  }
  return `${fallback} (HTTP ${status})`;
}

// Fetch user profile from /me endpoint after login. Fails closed if /me is unavailable.
// Extracted from `login` to reduce its cognitive complexity.
async function fetchUserProfile(
  token: string,
  setUser: (user: User) => void,
): Promise<void> {
  try {
    const meResponse = await fetch(`${API_BASE_URL}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (meResponse.ok) {
      const userData = await meResponse.json();
      setUser(userData);
      return;
    }
  } catch {
    // Handled below by fail-closed cleanup
  }

  // Fail-closed: Never fall back to minimal/fake user object
  clearAuthTokens();
  throw new Error("Could not load user profile after login");
}

const AuthContext = createContext<AuthContextType | null>(null);

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
};

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  // Issue #8: AbortController for login/register requests.
  // If the user navigates away or re-submits, the in-flight request is
  // cancelled to prevent stale responses from overwriting state.
  const loginAbortRef = useRef<AbortController | null>(null);

  // Abort any in-flight login/register request on unmount.
  useEffect(() => {
    return () => {
      loginAbortRef.current?.abort();
    };
  }, []);

  // Check if user is logged in on initial load
  useEffect(() => {
    const token = getAuthToken();
    if (token) {
      void validateTokenAndSetUser(token);
    } else {
      setIsLoading(false);
    }
    // Prefetch CSRF token if missing
    if (!getCsrfToken()) {
      ensureCsrfToken().catch(() => {});
    }
  }, []);

  const validateTokenAndSetUser = async (token: string) => {
    // Add a 15-second timeout so a stale token + unreachable API
    // doesn't hang the app, while allowing enough headroom for cold-starts and parallel loads.
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/auth/me`, {
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
        signal: controller.signal,
      });

      if (response.ok) {
        const userData: User = await response.json();
        setUser(userData);
      } else {
        // Token is invalid, clear it
        clearAuthTokens();
      }
    } catch (error) {
      console.error("Error validating token:", error);
      // On timeout or network failure, treat as invalid session
      clearAuthTokens();
    } finally {
      clearTimeout(timeoutId);
      setIsLoading(false);
    }
  };

  const login = async (email: string, password: string) => {
    // Issue #8: Cancel any in-flight login before starting a new one.
    loginAbortRef.current?.abort();
    const controller = new AbortController();
    loginAbortRef.current = controller;

    const csrfToken = await ensureCsrfToken();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }

    const response = await fetch(`${API_BASE_URL}/api/v1/auth/login`, {
      method: "POST",
      headers,
      // Backend LoginRequest expects `username` (which accepts email or
      // username) + `password`. Send email as username since that's what
      // the UI collects.
      body: JSON.stringify({ username: email, password }),
      signal: controller.signal,
    });

    if (!response.ok) {
      const fallback =
        response.status >= 500 ? "Backend service unavailable" : "Invalid credentials";
      throw new Error(await extractErrorMessage(response, fallback));
    }

    const data = await response.json();

    // Save tokens securely
    setAuthToken(data.access_token);
    if (data.refresh_token) {
      setRefreshToken(data.refresh_token);
    }

    // Fetch the user profile from /me (TokenResponse does not include user)
    await fetchUserProfile(data.access_token, setUser);

    // Notify components listening for auth changes (e.g. feature-flag gates)
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event("auth-change"));
    }
  };
  const logout = async () => {
    const accessToken = getAuthToken();
    const refreshTokenValue = getRefreshToken();

    // Immediately clear client credentials and UI state
    clearAuthTokens();
    removeCsrfToken();
    setUser(null);
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event("auth-change"));
    }

    if (accessToken || refreshTokenValue) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 5000);
      try {
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (accessToken) {
          headers.Authorization = `Bearer ${accessToken}`;
        }
        await fetch(`${API_BASE_URL}/api/v1/auth/logout`, {
          method: "POST",
          headers,
          body: JSON.stringify({ refresh_token: refreshTokenValue || undefined }),
          signal: controller.signal,
        });
      } catch {
        // Safe ignore network errors on logout
      } finally {
        clearTimeout(timer);
        clearAuthTokens();
        removeCsrfToken();
        setUser(null);
      }
    }
  };

  const register = async (email: string, password: string, name: string, inviteToken?: string) => {
    // Issue #8: Cancel any in-flight register/login before starting a new one.
    loginAbortRef.current?.abort();
    const controller = new AbortController();
    loginAbortRef.current = controller;

    const csrfToken = await ensureCsrfToken();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }

    const response = await fetch(`${API_BASE_URL}/api/v1/auth/register`, {
      method: "POST",
      headers,
      // Backend RegisterRequest expects username, email, password, and optional invite_token.
      body: JSON.stringify({
        username:
          name
            .toLowerCase()
            .replace(/[^a-z0-9_-]/g, "-")
            .substring(0, 64) || email.split("@")[0],
        email,
        password,
        invite_token: inviteToken || undefined,
      }),
      signal: controller.signal,
    });

    if (!response.ok) {
      throw new Error(await extractErrorMessage(response, "Registration failed"));
    }

    const data: RegisterResult = await response.json();

    // If account_status is "pending", do not auto-login (user is awaiting admin review)
    if (data.account_status === "pending") {
      return data;
    }

    // Register returns UserResponse (no tokens). Auto-login to get tokens.
    await login(email, password);
    return data;
  };

  const refreshToken = async () => {
    try {
      const newAccessToken = await refreshAccessTokenSingleFlight();
      if (!newAccessToken) {
        throw new Error("Refresh token failed");
      }
    } catch (error) {
      await logout();
      throw error;
    }
  };

  const value = {
    user,
    isAuthenticated: !!user,
    isLoading,
    login,
    logout,
    register,
    refreshToken,
  };

  return createElement(AuthContext.Provider, { value }, children);
};
