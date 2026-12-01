/**
 * P6 feature flag gateway for `chat_first_ui`.
 *
 * Uses existing project conventions only:
 *  - backend flag list   : GET /api/v1/feature-flags (api.fetchFeatureFlags)
 *  - build-time override : VITE_CHAT_FIRST_UI (Vite env convention, default OFF)
 *
 * Default is OFF (fail-closed): any error opening the flag list or a missing /
 * disabled `chat_first_ui` entry keeps the legacy UI. The backend remains the
 * authority for flags and rollout — the frontend only mirrors the effective
 * state it receives.
 */
import { useEffect, useState } from "react";
import { fetchFeatureFlags } from "./api";
import { getAuthToken } from "./tokenStorage";

export const CHAT_FIRST_UI_KEY = "chat_first_ui";

function isEnvOverride(): boolean {
  const env = (import.meta as unknown as { env?: Record<string, string | undefined> }).env;
  return env?.VITE_CHAT_FIRST_UI === "true";
}

function isTestEnvironment(): boolean {
  const proc = (globalThis as unknown as { process?: { env?: Record<string, string | undefined> } }).process;
  if (proc?.env?.NODE_ENV === "test" || proc?.env?.VITEST === "true") {
    return true;
  }
  const env = (import.meta as unknown as { env?: Record<string, string | undefined> }).env;
  return env?.MODE === "test";
}

/** Resolve the effective ChatWorkspace state. FAIL CLOSED → OFF by default. */
export async function isChatFirstUiEnabled(): Promise<boolean> {
  if (isEnvOverride()) return true;
  // If in browser and unauthenticated, fail closed without spamming 401 network requests
  if (typeof window !== "undefined" && !isTestEnvironment() && !getAuthToken()) {
    return false;
  }
  try {
    const res = await fetchFeatureFlags();
    const flag = (res?.data ?? []).find((f) => f.key === CHAT_FIRST_UI_KEY);
    return flag?.effective_enabled === true;
  } catch {
    // Offline, router not mounted, malformed payload — always keep legacy UI.
    return false;
  }
}

export function enterChatFirst(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("enter-chat-first"));
  }
}

export interface ChatFirstUiState {
  readonly ready: boolean;
  readonly enabled: boolean;
  /** Session-scoped exit that restores the legacy UI until the next load. */
  readonly exitToLegacy: () => void;
  /** Restore ChatWorkspace from legacy UI. */
  readonly enterChatFirst: () => void;
}

const SESSION_OPT_OUT_KEY = "etap_chat_first_opt_out";

function getInitialOptedOut(): boolean {
  if (typeof window !== "undefined") {
    try {
      return window.sessionStorage.getItem(SESSION_OPT_OUT_KEY) === "true";
    } catch {
      return false;
    }
  }
  return false;
}

function isLegacyOnlyPath(pathname: string): boolean {
  return (
    pathname === "/login" ||
    pathname === "/register" ||
    pathname === "/reset-password" ||
    pathname.startsWith("/advanced") ||
    pathname.startsWith("/admin")
  );
}

function getInitialResolved(optedOut: boolean): boolean | null {
  if (optedOut) return false;
  if (isEnvOverride()) return true;
  if (typeof window === "undefined") return null;
  if (isLegacyOnlyPath(window.location.pathname)) return false;
  if (!isTestEnvironment() && !getAuthToken()) return false;
  return null;
}

export function useChatFirstUi(): ChatFirstUiState {
  const [optedOut, setOptedOut] = useState<boolean>(getInitialOptedOut);
  const [resolved, setResolved] = useState<boolean | null>(() =>
    getInitialResolved(getInitialOptedOut()),
  );

  useEffect(() => {
    let alive = true;

    const evaluate = () => {
      if (
        typeof window !== "undefined" &&
        isLegacyOnlyPath(window.location.pathname)
      ) {
        if (alive) setResolved(false);
        return;
      }

      if (
        typeof window !== "undefined" &&
        window.sessionStorage.getItem(SESSION_OPT_OUT_KEY) === "true"
      ) {
        if (alive) {
          setOptedOut(true);
          setResolved(false);
        }
        return;
      }

      if (typeof window !== "undefined" && !isTestEnvironment() && !getAuthToken()) {
        if (alive) setResolved(false);
        return;
      }

      void isChatFirstUiEnabled().then((enabled) => {
        if (alive) setResolved(enabled);
      });
    };

    evaluate();

    const handleAuthOrLocationChange = () => {
      evaluate();
    };

    const handleEnterChatFirst = () => {
      if (typeof window !== "undefined") {
        try {
          window.sessionStorage.removeItem(SESSION_OPT_OUT_KEY);
        } catch {
          // ignore
        }
      }
      setOptedOut(false);
      evaluate();
    };

    let restoreHistory: (() => void) | undefined;

    if (typeof window !== "undefined") {
      window.addEventListener("auth-change", handleAuthOrLocationChange);
      window.addEventListener("storage", handleAuthOrLocationChange);
      window.addEventListener("popstate", handleAuthOrLocationChange);
      window.addEventListener("enter-chat-first", handleEnterChatFirst);

      const origPush = window.history.pushState;
      const origReplace = window.history.replaceState;
      window.history.pushState = function (...args) {
        const res = origPush.apply(this, args);
        evaluate();
        return res;
      };
      window.history.replaceState = function (...args) {
        const res = origReplace.apply(this, args);
        evaluate();
        return res;
      };
      restoreHistory = () => {
        window.history.pushState = origPush;
        window.history.replaceState = origReplace;
      };
    }

    return () => {
      alive = false;
      if (typeof window !== "undefined") {
        window.removeEventListener("auth-change", handleAuthOrLocationChange);
        window.removeEventListener("storage", handleAuthOrLocationChange);
        window.removeEventListener("popstate", handleAuthOrLocationChange);
        window.removeEventListener("enter-chat-first", handleEnterChatFirst);
        restoreHistory?.();
      }
    };
  }, []);

  return {
    ready: resolved !== null,
    enabled: resolved === true && !optedOut,
    exitToLegacy: () => {
      if (typeof window !== "undefined") {
        try {
          window.sessionStorage.setItem(SESSION_OPT_OUT_KEY, "true");
        } catch {
          // ignore
        }
      }
      setOptedOut(true);
    },
    enterChatFirst: () => {
      if (typeof window !== "undefined") {
        try {
          window.sessionStorage.removeItem(SESSION_OPT_OUT_KEY);
        } catch {
          // ignore
        }
      }
      setOptedOut(false);
      void isChatFirstUiEnabled().then((enabled) => setResolved(enabled));
    },
  };
}
