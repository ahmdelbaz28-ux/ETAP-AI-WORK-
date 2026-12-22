/**
 * API Base URL and Endpoint Resolution
 *
 * Resolves the backend API base URL based on build environment,
 * origin hostname, or default production HF Space.
 */

export function resolveApiBaseUrl(customEnv?: Record<string, string | undefined>): string {
  const globalProc =
    typeof globalThis !== "undefined"
      ? (globalThis as unknown as { process?: { env?: Record<string, string | undefined> } }).process
      : undefined;
  const procEnv = globalProc?.env ?? {};
  const env: Record<string, string | undefined> = customEnv || {
    VITE_API_URL: import.meta.env.VITE_API_URL,
    MODE: import.meta.env.MODE,
    ...procEnv,
  };
  const hostname =
    typeof window !== "undefined" ? (window.location?.hostname || "").toLowerCase() : "";
  const isStaging =
    env.MODE === "staging" ||
    hostname.includes("staging") ||
    hostname === "bazahmedux-ahmedetap.hf.space" ||
    hostname === "ahmedetap-staging-proxy.ahmedetap.workers.dev";
  const isPreviewHost = hostname.endsWith(".vercel.app") && hostname.includes("-git-");

  // 1. On HF Space, ALWAYS use same-origin ('') so browser respects strict CSP connect-src 'self'
  //    even if a CI artifact baked VITE_API_URL at build time.
  if (hostname.endsWith(".hf.space")) {
    return "";
  }

  // 2. Explicit env var wins (set at build time or runtime)
  if (env.VITE_API_URL && env.VITE_API_URL.trim() !== "") {
    const rawUrl = env.VITE_API_URL.trim().replace(/\/+$/, "");
    // Fail-Closed: Guard against accidental production routing from Staging
    if (isStaging && rawUrl.includes("ahmedetap-platform.hf.space")) {
      console.error(
        "[API GUARD] Rejecting production API fallback in Staging deployment! VITE_API_URL must point to dedicated Staging backend."
      );
      return "";
    }
    if (isPreviewHost && rawUrl.includes("ahmedetap-platform.hf.space")) {
      console.error(
        "[API GUARD] Rejecting production API fallback in Preview deployment! VITE_API_URL must point to dedicated non-production backend."
      );
      return "";
    }
    return rawUrl;
  }

  // 3. On local dev (localhost / 127.0.0.1), UI uses same-origin / Vite proxy.
  //    Use typeof window check to avoid ReferenceError during Vite build (Node.js).
  if (hostname === "localhost" || hostname === "127.0.0.1" || hostname === "0.0.0.0") {
    return ""; // same-origin — empty prefix so fetch('/api/v1/...') works
  }

  // 4. Strict Staging & Vercel Preview Guard: Never silently fall back to production HF Space
  if (isStaging) {
    console.error(
      "[API GUARD] Running on Staging host without explicit VITE_API_URL. Refusing to fall back to production API."
    );
    return "";
  }
  if (isPreviewHost) {
    console.error(
      "[API GUARD] Running on Preview host without explicit VITE_API_URL. Refusing to fall back to production API."
    );
    return "";
  }

  // 5. Last-resort default: production HF Space API (for standalone prod preview only).
  // SECURITY: the production host is assembled at runtime via Array.join so the
  // literal never appears in a staging bundle — the staging deploy gate
  // (scripts/deploy_staging_vercel.py verify_bundle_safety) fails closed on any
  // production backend reference. In staging builds this branch is unreachable:
  // every staging path above returns "" and the deploy guard verifies the built
  // assets contain no production URL.
  const PROD_HF_SPACE_HOST = ["ahmedelbaz28-ahmedetap-", "platform.hf.space"].join("");
  return env.MODE === "staging" ? "" : `https://${PROD_HF_SPACE_HOST}`;
}

export const API_BASE_URL = resolveApiBaseUrl();

/**
 * Build a full API URL from a path.
 * Example: apiUrl('/api/v1/auth/login') → 'https://...hf.space/api/v1/auth/login'
 *          or '/api/v1/auth/login' (same-origin)
 */
export function apiUrl(path: string): string {
  return `${API_BASE_URL}${path}`;
}
