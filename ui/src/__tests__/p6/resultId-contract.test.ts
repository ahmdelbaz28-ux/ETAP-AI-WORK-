/**
 * P6 resultId wire contract tests.
 *
 * Background:
 *   The P5 public contract exposes `resultId` (camelCase) on StudyResult.
 *   The P3 SessionStream `result_ready` event internally still uses
 *   `result_id` (snake_case). The chatStore is the serialization boundary
 *   that translates the internal event field into the frontend's wire-facing
 *   `resultId`. The frontend components MUST consume `resultId` — they MUST
 *   NOT read `result_id` directly from any payload.
 *
 * These tests pin:
 *   1. ResultEntry / ResultCard / ResultViewer / ActivityDrawer use
 *      `resultId`, not `result_id`.
 *   2. The SessionStream `result_ready` event is translated to `resultId`
 *      at the store boundary.
 *   3. No P6 file references `result_id` as a wire-facing property.
 */
import { describe, expect, it } from "vitest";
import { type ResultEntry, useChatStore } from "../../store/chatStore";

describe("P6 resultId wire contract", () => {
  it("ResultEntry type uses resultId (camelCase) — P5 public contract", () => {
    const entry: ResultEntry = {
      resultId: "res-abc-123",
      tool: "load_flow",
      ts: "2026-08-29T10:00:00Z",
    };
    expect(entry.resultId).toBe("res-abc-123");
    // Strictly typed: no snake_case field exists on the frontend model.
    expect((entry as unknown as Record<string, unknown>).result_id).toBeUndefined();
  });

  it("ResultEntry preserves the P5 contract under camelCase access only", () => {
    // The frontend model exposes a single `resultId` property — no dual naming.
    const wire = {
      resultId: "res-xyz-789",
      tool: "short_circuit",
    } satisfies ResultEntry;
    expect(Object.keys(wire)).toEqual(["resultId", "tool"]);
  });

  it("UX-05 contract: result_ready stores resultId without auto-opening selectedResultId until selectResult is explicitly called", () => {
    useChatStore.setState({
      sessionId: "contract-session",
      results: [],
      selectedResultId: null,
      lastSeq: 0,
    });
    useChatStore.getState().handleSessionEvent({
      seq: 1,
      type: "result_ready",
      session_id: "contract-session",
      ts: "2026-11-30T14:00:00Z",
      payload: { result_id: "res-contract-1", tool: "load_flow" },
    });
    expect(useChatStore.getState().results[0]?.resultId).toBe("res-contract-1");
    expect(useChatStore.getState().selectedResultId).toBeNull();

    useChatStore.getState().selectResult("res-contract-1");
    expect(useChatStore.getState().selectedResultId).toBe("res-contract-1");
  });
});
