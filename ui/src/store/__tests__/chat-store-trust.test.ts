/**
 * AI-layer remediation — chat store trust fields (C5 / H5 / H6 / M2).
 * The store must surface the server's verification outcome on the assistant message:
 * unvalidated flag + reason, numeric release, finish notice, model / prompt provenance,
 * citations and retrieval status — and withhold held numbers when a stream errors out.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const streamMock = vi.fn();
vi.mock("../../lib/llm-chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../lib/llm-chat")>();
  return { ...actual, streamFromServerChat: (...args: unknown[]) => streamMock(...args) };
});

import { useChatStore } from "../chatStore";

type Opts = {
  onStreamDone?: (payload: Record<string, unknown>) => void;
  onWorkflowStep?: (step: Record<string, unknown>) => void;
};

async function resetStore() {
  useChatStore.setState({ messages: [], streamStatus: "idle", workflowSteps: [], workflowRunId: null });
}

describe("chatStore — server trust fields reach the assistant message", () => {
  beforeEach(() => {
    streamMock.mockReset();
    useChatStore.setState({ emergencyStop: { active: false, reason: null, activatedBy: null, activatedAt: null } });
  });
  afterEach(async () => {
    await resetStore();
  });

  it("applies the numeric release and copies every trust field from the done event", async () => {
    streamMock.mockImplementation(async function* (_history: unknown[], opts: Opts) {
      yield "Incident energy is ⟦n1⟧ and the boundary ⟦n2⟧.";
      opts.onStreamDone?.({
        answer_unvalidated: true,
        unvalidated_reason: "1 numeric value(s) had no traceable source and were withheld",
        verification: { status: "partially_verified", held: 2, released: 1, masked: 1 },
        numeric_release: { "1": { text: "8.3 cal/cm²", masked: false }, "2": { text: "▒▒▒ mm", masked: true } },
        notice: "The reply was cut short by the model's output limit.",
        truncated: true,
        model: "gpt-5.5",
        prompt_version: "manifest-7",
        citations: [{ source: "ETAP User Guide", chapter: "Arc Flash" }],
        retrieval: { status: "hits", layer: "guide" },
        usage: { total_tokens: 42 },
      });
    });
    const ok = await useChatStore.getState().sendMessage("What is the incident energy?");
    expect(ok).toBe(true);
    const last = useChatStore.getState().messages.at(-1)!;
    expect(last.role).toBe("assistant");
    expect(last.content).toBe("Incident energy is 8.3 cal/cm² and the boundary ▒▒▒ mm.");
    expect(last.answerUnvalidated).toBe(true);
    expect(last.unvalidatedReason).toContain("withheld");
    expect(last.verification).toEqual({ status: "partially_verified", held: 2, released: 1, masked: 1 });
    expect(last.notice).toContain("cut short");
    expect(last.model).toBe("gpt-5.5");
    expect(last.promptVersion).toBe("manifest-7");
    expect(last.citations).toEqual([{ source: "ETAP User Guide", chapter: "Arc Flash" }]);
    expect(last.retrievalStatus).toBe("hits");
    expect(useChatStore.getState().streamStatus).toBe("completed");
  });

  it("records workflow steps emitted during the stream", async () => {
    streamMock.mockImplementation(async function* (_history: unknown[], opts: Opts) {
      opts.onWorkflowStep?.({ step_id: "s1", action: "arc_flash", status: "PENDING_APPROVAL", requires_approval: true, pending_action_id: "pa-1" });
      yield "Approval requested.";
    });
    await useChatStore.getState().sendMessage("run the study");
    const steps = useChatStore.getState().workflowSteps;
    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({ step_id: "s1", action: "arc_flash", status: "PENDING_APPROVAL", requires_approval: true });
  });

  it("withholds every held number when the stream fails mid-answer", async () => {
    streamMock.mockImplementation(async function* () {
      yield "The boundary is ⟦n1⟧ and the energy ⟦n2⟧.";
      throw new Error("upstream disconnected");
    });
    const ok = await useChatStore.getState().sendMessage("boundary?");
    expect(ok).toBe(false);
    const last = useChatStore.getState().messages.at(-1)!;
    expect(last.status).toBe("error");
    expect(last.error).toContain("upstream disconnected");
    expect(last.content).not.toContain("⟦n");
    expect(useChatStore.getState().streamStatus).toBe("error");
  });
});
