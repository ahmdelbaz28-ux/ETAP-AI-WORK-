/**
 * AI-layer remediation, review round 3 — the shared streaming client must hand the server's
 * `done` payload (numeric release, warnings, provenance) to its callers. The legacy assistant
 * page streams through `chatWithLLMStream`, which used to forward only the abort signal to the
 * server branch: verified values stayed as raw ⟦n1⟧ markers and the warnings were lost.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatWithLLMStream, finalizeServerStream, isServerChatStreamEnabled } from "../llm-chat";

type Frame = [event: string, data: Record<string, unknown>];

function sse(frames: Frame[]): Response {
  const text = frames.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("");
  return new Response(text, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const DONE: Frame = [
  "done",
  {
    answer_unvalidated: true,
    unvalidated_reason: "1 numeric value(s) had no traceable source and were withheld",
    numeric_release: { "1": { text: "8.3 cal/cm²", masked: false }, "2": { text: "▒▒▒ mm", masked: true } },
    notice: "The reply was cut short by the model's output limit.",
    model: "gpt-5.5",
  },
];

describe("llm-chat — server stream options reach the caller (review round 3)", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (url: string) => {
      if (url.includes("/feature-flags/")) {
        return { ok: true, status: 200, json: async () => ({ data: { effective_enabled: true } }) } as Response;
      }
      if (url.includes("/chat/stream")) {
        return sse([["token", { delta: "Energy is ⟦n1⟧ at ⟦n2⟧." }], DONE]);
      }
      return { ok: false, status: 404, json: async () => ({}), text: async () => "" } as unknown as Response;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("delivers the done payload through the optional options argument", async () => {
    expect(await isServerChatStreamEnabled()).toBe(true);
    const seen: Record<string, unknown>[] = [];
    const chunks: string[] = [];
    for await (const chunk of chatWithLLMStream([{ role: "user", content: "energy?" }], undefined, undefined, {
      onStreamDone: (payload) => seen.push(payload),
    })) {
      chunks.push(chunk);
    }
    expect(chunks.join("")).toBe("Energy is ⟦n1⟧ at ⟦n2⟧.");
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ answer_unvalidated: true, model: "gpt-5.5" });
    expect((seen[0].numeric_release as Record<string, { text: string }>)["1"].text).toBe("8.3 cal/cm²");

    const streamCall = fetchMock.mock.calls.find(([url]) => String(url).includes("/chat/stream"));
    expect(streamCall).toBeDefined();
  });

  it("keeps working when called with a bare abort signal (no options)", async () => {
    const chunks: string[] = [];
    for await (const chunk of chatWithLLMStream([{ role: "user", content: "energy?" }], undefined, undefined)) {
      chunks.push(chunk);
    }
    expect(chunks.join("")).toContain("⟦n1⟧");
  });
});

describe("finalizeServerStream — verified values replace their markers, the reader is warned", () => {
  it("replaces released markers, keeps withheld ones masked and appends the server's notice", () => {
    const out = finalizeServerStream("Energy is ⟦n1⟧ at ⟦n2⟧.", {
      numeric_release: { "1": { text: "8.3 cal/cm²", masked: false }, "2": { text: "▒▒▒ mm", masked: true } },
      notice: "The reply was cut short by the model's output limit.",
    });
    expect(out).toBe("Energy is 8.3 cal/cm² at ▒▒▒ mm.\n\n> ⚠️ The reply was cut short by the model's output limit.");
  });

  it("states that values were withheld when the server flagged the answer and gave no notice", () => {
    const out = finalizeServerStream("Value ⟦n1⟧.", { answer_unvalidated: true, numeric_release: { "1": { text: "▒▒▒", masked: true } } });
    expect(out).toBe("Value ▒▒▒.\n\n> ⚠️ Some numeric values could not be traced to a verified result and were withheld.");
  });

  it("returns the content untouched when there is no done payload", () => {
    expect(finalizeServerStream("plain text", null)).toBe("plain text");
    expect(finalizeServerStream("plain text", undefined)).toBe("plain text");
    expect(finalizeServerStream("plain text", {})).toBe("plain text");
  });
});
