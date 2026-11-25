/**
 * Gate N3 + Arc Flash UI verification tests:
 *  1. SSE `revision_update` event updates `activeRevision` in `chatStore` and renders in ChatWorkspace header.
 *  2. An `arc_flash` result in `chatStore` renders the `role="alert"` banner with `NFPA 70E & IEEE 1584 SAFETY WARNING`.
 */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../hooks/useAuth", () => ({
  useAuth: () => ({
    user: { id: "u-n3", username: "eng-n3", role: "engineer" },
    logout: vi.fn(),
  }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (_key: string, fallback?: string) => fallback || _key,
    i18n: { language: "en", changeLanguage: vi.fn() },
  }),
}));

vi.mock("../../components/chat/MessageList", () => ({
  MessageList: () => <div data-testid="message-list" />,
}));
vi.mock("../../components/chat/QuickActionsBar", () => ({
  QuickActionsBar: () => <div data-testid="quick-actions" />,
}));
vi.mock("../../components/chat/MessageInput", () => ({
  MessageInput: () => <div data-testid="message-input" />,
}));
vi.mock("../../components/chat/SessionFeed", () => ({
  SessionFeed: () => <div data-testid="session-feed" />,
}));
vi.mock("../../components/chat/ActivityDrawer", () => ({
  ActivityDrawer: () => <div data-testid="activity-drawer" />,
}));
vi.mock("../../components/chat/ParametersDrawer", () => ({
  ParametersDrawer: () => null,
}));
vi.mock("../../components/chat/AISettingsModal", () => ({
  AISettingsModal: () => null,
}));
vi.mock("../../components/chat/AutoViewPanel", () => ({
  AutoViewPanel: () => null,
}));
vi.mock("../../components/viewer/ResultViewer", () => ({
  ResultViewer: () => null,
}));

import { ChatWorkspace } from "../../app/ChatWorkspace";
import { streamFromServerChat } from "../../lib/llm-chat";
import { useChatStore } from "../../store/chatStore";

describe("Gate N3 & Arc Flash UI Verification", () => {
  beforeEach(() => {
    useChatStore.setState({
      sessionId: "sess-ui-n3",
      projectId: "proj-ui-n3",
      activeRevision: null,
      results: [],
      selectedResultId: null,
      messages: [],
      streamStatus: "idle",
      wsStatus: "disconnected",
      approvals: [],
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("updates activeRevision from SSE revision_update event and renders it in ChatWorkspace header", async () => {
    const ssePayload = [
      "event: workflow_step\n",
      'data: {"type":"workflow_step","run_id":"run-1","step_id":"s1","action":"load_flow","status":"COMPLETED"}\n\n',
      "event: revision_update\n",
      'data: {"type":"revision_update","active_revision":"Rev-7","project_id":"proj-ui-n3","status":"completed"}\n\n',
      "event: token\n",
      'data: {"delta":"Completed load_flow (active revision: Rev-7)."}\n\n',
      "event: done\n",
      'data: {"session_id":"sess-ui-n3","active_revision":"Rev-7"}\n\n',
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

    const tokens: string[] = [];
    for await (const delta of streamFromServerChat(
      [{ id: "m1", role: "user", content: "run load flow", status: "complete", createdAt: Date.now() }],
      {
        projectId: "proj-ui-n3",
        onRevisionUpdate: (rev) => useChatStore.getState().setActiveRevision(rev),
      },
    )) {
      tokens.push(delta);
    }

    expect(tokens.join("")).toContain("Rev-7");
    expect(useChatStore.getState().activeRevision).toBe("Rev-7");

    render(<ChatWorkspace />);

    expect(screen.getByText(/Rev:\s*Rev-7/)).toBeTruthy();
  });

  it("renders NFPA 70E & IEEE 1584 SAFETY WARNING alert banner when an arc_flash result is present", () => {
    useChatStore.setState({
      results: [
        {
          resultId: "res-af-1",
          tool: "arc_flash",
          summary: { study_type: "arc_flash", incident_energy_cal_per_cm2: 6.4 },
        },
      ],
    });

    render(<ChatWorkspace />);

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("NFPA 70E & IEEE 1584 SAFETY WARNING");
  });
});
