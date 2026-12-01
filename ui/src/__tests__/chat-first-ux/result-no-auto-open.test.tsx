import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore } from "../../store/chatStore";

const mockRequest = vi.fn().mockResolvedValue({
  result_id: "res-inline-1",
  tool: "load_flow",
  summary: { study_type: "load_flow", standard: "IEEE 3002.7", converged: true },
});

vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (_key: string, fallback?: string) => fallback ?? _key,
      i18n: { language: "ar" },
    }),
  };
});

vi.mock("../../hooks/useAuth", () => ({
  useAuth: () => ({
    user: { id: "u1", email: "eng@etap.com", role: "admin" },
    logout: vi.fn(),
  }),
}));

vi.mock("../../lib/api", () => ({
  request: (...args: unknown[]) => mockRequest(...args),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
  executeStudyReRun: vi.fn(),
  ApiError: class extends Error {},
}));

import { ChatWorkspace } from "../../app/ChatWorkspace";

describe("UX-05: result_ready renders inline ResultCard without auto-opening ResultViewer", () => {
  beforeEach(() => {
    mockRequest.mockClear();
    useChatStore.setState({
      sessionId: "sess-ux05",
      lastSeq: 0,
      results: [],
      selectedResultId: null,
      messages: [],
      approvals: [],
      proposedActions: [],
      decisions: [],
      approvalResults: [],
      activity: [],
    });
  });

  it("keeps selectedResultId null after result_ready event and does not auto-open ResultViewer modal", async () => {
    render(<ChatWorkspace />);

    await act(async () => {
      useChatStore.getState().handleSessionEvent({
        seq: 10,
        type: "result_ready",
        session_id: "sess-ux05",
        ts: "2026-11-30T14:00:00Z",
        payload: {
          result_id: "res-inline-1",
          tool: "load_flow",
          summary: { study_type: "load_flow", standard: "IEEE 3002.7", converged: true },
        },
      });
    });

    // 1. Must NOT auto-select or open modal
    expect(useChatStore.getState().selectedResultId).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();

    // 2. ResultCard must appear inline inside conversation column
    const column = screen.getByTestId("chat-conversation-column");
    const card = screen.getByTestId("result-card-res-inline-1");
    expect(column.contains(card)).toBe(true);

    // 3. Explicit click on View Details / View Result opens ResultViewer
    fireEvent.click(screen.getByTestId("open-result-res-inline-1"));
    expect(useChatStore.getState().selectedResultId).toBe("res-inline-1");
    expect(screen.getByRole("dialog")).toBeTruthy();
  }, 20_000);
});
