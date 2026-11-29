import { afterEach, describe, expect, it, vi } from "vitest";
import { CHAT_STREAM_TIMEOUT_MS, streamFromServerChat } from "../lib/llm-chat";

describe("C-03 SSE heartbeat keepalive tolerance", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("ignores `: ping` SSE comments (even between event and data lines) and emits all tokens cleanly", async () => {
    const encoder = new TextEncoder();
    const sseBody = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(": ping\n\n"));
        controller.enqueue(encoder.encode("event: token\n: ping\n\ndata: {\"delta\":\"IEEE \"}\n\n"));
        controller.enqueue(encoder.encode(": ping\n\nevent: token\ndata: {\"delta\":\"3002.7\"}\n\n"));
        controller.enqueue(encoder.encode("event: done\ndata: {\"provider\":\"mock\",\"assertion_passed\":true}\n\n"));
        controller.close();
      },
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/v1/chat/stream")) {
        return new Response(sseBody, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      return new Response(JSON.stringify({ providers: [], data: {} }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    let donePayload: Record<string, unknown> | undefined;
    const chunks: string[] = [];
    for await (const delta of streamFromServerChat(
      [{ role: "user", content: "Explain load flow" }],
      {
        provider: "openai",
        onStreamDone: (payload) => {
          donePayload = payload;
        },
      },
    )) {
      chunks.push(delta);
    }

    expect(chunks.join("")).toBe("IEEE 3002.7");
    expect(donePayload?.assertion_passed).toBe(true);
    // In production mode timeout is 45s (> 15s backend heartbeat); in Vitest test mode it is 15000ms.
    expect(CHAT_STREAM_TIMEOUT_MS).toBeGreaterThanOrEqual(15000);
  });
});
