/**
 * @vitest-environment jsdom
 */
import { act, cleanup, render, screen } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TokenBudgetIndicator } from "../../components/chat/TokenBudgetIndicator";
import i18n from "../../i18n";
import { _resetWsStateForTesting, useChatStore } from "../../store/chatStore";

describe("UX-20: Live TokenBudget updates & 80%/95% threshold tiers", () => {
  beforeEach(async () => {
    _resetWsStateForTesting();
    useChatStore.getState().startNewSession();
    await i18n.changeLanguage("en");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("updates tokenBudget live when an SSE turn completes and surfaces 80% warning and 95% critical tiers", async () => {
    const sseBody = [
      `event: token\ndata: ${JSON.stringify({ delta: "Load flow analysis summary for Bus-1 and TX-1 completed with 0.98 p.u. minimum voltage." })}\n\n`,
      `event: done\ndata: ${JSON.stringify({ status: "COMPLETED", tokens_used: 320 })}\n\n`,
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(sseBody));
        controller.close();
      },
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/chat/stream")) {
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    render(
      <I18nextProvider i18n={i18n}>
        <TokenBudgetIndicator />
      </I18nextProvider>,
    );

    const pill = screen.getByTestId("token-budget-pill");
    expect(pill.getAttribute("data-budget-tier")).toBe("optimal");

    await act(async () => {
      await useChatStore.getState().sendMessage("Analyze 132kV substation load flow");
    });

    // Live token usage updated immediately from SSE turn without page reload
    expect(useChatStore.getState().tokenBudget.tokensUsed).toBeGreaterThan(0);

    // Push to 80% warning threshold (6400 / 8000)
    act(() => {
      useChatStore.getState().handleSessionEvent({
        seq: 10,
        type: "token_usage",
        session_id: useChatStore.getState().sessionId,
        ts: "2026-12-01T08:00:00Z",
        payload: { total_used: 6400, budget: 8000 },
      });
    });
    expect(pill.getAttribute("data-budget-tier")).toBe("warning");

    // Push to 95% critical threshold (7600 / 8000)
    act(() => {
      useChatStore.getState().handleSessionEvent({
        seq: 11,
        type: "token_usage",
        session_id: useChatStore.getState().sessionId,
        ts: "2026-12-01T08:00:05Z",
        payload: { total_used: 7600, budget: 8000 },
      });
    });
    expect(pill.getAttribute("data-budget-tier")).toBe("critical");
  });
});
