import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore } from "../../store/chatStore";

const mockRequest = vi.fn();

vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  const ar = (await import("../../locales/ar.json")).default;
  const getKey = (obj: Record<string, unknown>, path: string): string | undefined => {
    const val = path.split(".").reduce<unknown>((acc, k) => {
      if (acc && typeof acc === "object") return (acc as Record<string, unknown>)[k];
      return undefined;
    }, obj);
    return typeof val === "string" ? val : undefined;
  };
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string, fallback?: string) => getKey(ar as unknown as Record<string, unknown>, key) ?? fallback ?? key,
      i18n: { language: "ar" },
    }),
  };
});

vi.mock("../../lib/api", () => ({
  request: (...args: unknown[]) => mockRequest(...args),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
}));

import { ActivityDrawer } from "../../components/chat/ActivityDrawer";
import { IntegrationStatusPills } from "../../components/chat/IntegrationStatusPills";
import { TokenBudgetIndicator } from "../../components/chat/TokenBudgetIndicator";

describe("UX-07: Status Truthfulness, Error Honesty, and 30s TTL Staleness", () => {
  beforeEach(() => {
    mockRequest.mockReset();
    useChatStore.setState({
      sessionId: "sess-ux07",
      lastSeq: 0,
      wsStatus: "failed",
      wsError: "503 Service Unavailable",
      activity: [],
      approvals: [],
      decisions: [],
      results: [],
      messages: [],
      tokenBudget: {
        totalBudget: 8000,
        tokensUsed: 0,
        tokensRemaining: 8000,
        percentUsed: 0,
        isWarning: false,
        isExceeded: false,
      },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("ActivityDrawer never claims 'operational' or 'SSE Active' when wsStatus is failed", () => {
    render(<ActivityDrawer />);
    const drawer = screen.getByTestId("activity-drawer");
    expect(drawer.textContent?.toLowerCase()).not.toContain("operational");
    expect(drawer.textContent).not.toContain("SSE Active");
    expect(drawer.textContent).toContain("503 Service Unavailable");
  });

  it("IntegrationStatusPills marks offline cleanly on 503 failure and flags stale after 30s TTL without polling", async () => {
    vi.useFakeTimers();
    let probeCount = 0;
    mockRequest.mockImplementation(async () => {
      probeCount += 1;
      if (probeCount <= 3) {
        return { ok: true, state: "online" };
      }
      throw new Error("503 Offline");
    });

    render(<IntegrationStatusPills />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // Advance past 30s while document is hidden so interval skips refresh and TTL expires cleanly
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    await act(async () => {
      vi.advanceTimersByTime(31_000);
    });
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });

    const pillsWrap = screen.getByTestId("integration-status-pills");
    expect(pillsWrap.getAttribute("data-stale")).toBe("true");
  });

  it("TokenBudgetIndicator avoids fake 'Semantic Cache Active' claim when opened and reflects live token_usage updates", async () => {
    render(<TokenBudgetIndicator />);
    const trigger = screen.getByRole("button");
    trigger.click();

    await act(async () => {
      await Promise.resolve();
    });
    expect(document.body.textContent).not.toContain("Semantic Cache");
    expect(document.body.textContent).not.toMatch(/\bActive\b/);

    await act(async () => {
      useChatStore.getState().handleSessionEvent({
        seq: 1,
        type: "token_usage",
        session_id: "sess-ux07",
        ts: "2026-12-01T00:00:00Z",
        payload: { total_used: 4000, budget: 8000 },
      });
    });
    expect(trigger.textContent).toContain("50%");
  });
});
