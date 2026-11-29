import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MessageList } from "../../components/chat/MessageList";
import { streamFromServerChat } from "../../lib/llm-chat";
import { useChatStore } from "../../store/chatStore";

describe("A-05 engineering assertion badge & SSE done payload", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("captures assertion_passed and assertion_summary from SSE done event via onStreamDone", async () => {
    const ssePayload = [
      "event: token\n",
      'data: {"delta":"Bus 1 result"}\n\n',
      "event: done\n",
      'data: {"session_id":"s-a05","assertion_passed":false,"assertion_summary":{"failed":1,"total_checks":2}}\n\n',
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(ssePayload));
        controller.close();
      },
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/v1/chat/stream")) {
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      return new Response(JSON.stringify({ data: {} }), { status: 200 });
    });

    let donePayload: Record<string, unknown> | null = null;
    const chunks: string[] = [];
    for await (const delta of streamFromServerChat(
      [{ role: "user", content: "check bus" }],
      {
        onStreamDone: (payload) => {
          donePayload = payload;
        },
      },
    )) {
      chunks.push(delta);
    }

    expect(chunks.join("")).toBe("Bus 1 result");
    expect(donePayload).not.toBeNull();
    expect(donePayload?.assertion_passed).toBe(false);
    expect((donePayload?.assertion_summary as { failed: number })?.failed).toBe(1);
  });

  it("renders engineering assertion verification badge on assistant messages", () => {
    useChatStore.setState({
      messages: [
        {
          id: "a-pass",
          role: "assistant",
          content: "Voltage profile nominal.",
          status: "complete",
          createdAt: Date.now(),
          assertionPassed: true,
          assertionSummary: { total_checks: 2, failed: 0 },
        },
        {
          id: "a-warn",
          role: "assistant",
          content: "Voltage collapsed below 0.5 pu.",
          status: "complete",
          createdAt: Date.now() + 1,
          assertionPassed: false,
          assertionSummary: { total_checks: 2, failed: 1 },
        },
      ],
      streamStatus: "completed",
    });

    render(<MessageList />);
    const badges = screen.getAllByTestId("engineering-assertion-badge");
    expect(badges).toHaveLength(2);
    expect(badges[0].textContent).toContain("verified");
    expect(badges[1].textContent).toContain("warning");
    expect(badges[1].textContent).toContain("(1)");
  });
});
