import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore } from "../../store/chatStore";

const mockRequest = vi.fn().mockResolvedValue({ success: true, data: [] });

vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (_key: string, fallbackOrOpts?: string | Record<string, unknown>, opts?: Record<string, unknown>) => {
        const str =
          typeof fallbackOrOpts === "string"
            ? fallbackOrOpts
            : typeof fallbackOrOpts?.defaultValue === "string"
              ? fallbackOrOpts.defaultValue
              : _key;
        const vars = typeof fallbackOrOpts === "object" && fallbackOrOpts !== null ? fallbackOrOpts : opts;
        if (vars && typeof vars.count !== "undefined") {
          return str.replace("{{count}}", String(vars.count));
        }
        return str;
      },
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
}));

import { ChatWorkspace } from "../../app/ChatWorkspace";

const TEST_APPROVAL = {
  id: "pa-discover-1",
  session_id: "sess-1",
  tool: "load_flow",
  args_hash: "sha256:abc",
  risk_class: "medium",
  status: "pending",
  expires_at: "2099-01-01T00:00:00Z",
  requested_by_role: "admin",
};

describe("UX-03: Inline approvals discoverability & idempotent resolution", () => {
  beforeEach(() => {
    mockRequest.mockReset().mockResolvedValue({ success: true, data: [] });
    useChatStore.setState({
      approvals: [TEST_APPROVAL],
      messages: [],
      results: [],
      proposedActions: [],
      decisions: [],
      approvalResults: [],
      activity: [],
      approvalsError: null,
    });
  });

  it("renders approval-card inline inside the visible conversation column (not hidden behind 2xl aside)", () => {
    render(<ChatWorkspace />);
    const column = screen.getByTestId("chat-conversation-column");
    const card = screen.getByTestId("approval-card-pa-discover-1");
    expect(column.contains(card)).toBe(true);
    expect(screen.getByTestId("approve-pa-discover-1")).toBeTruthy();
    expect(screen.getByTestId("reject-pa-discover-1")).toBeTruthy();
  });

  it("renders sticky approvals bar with aria-live polite, focus action button, View All button, and header badge", () => {
    render(<ChatWorkspace />);
    const bar = screen.getByTestId("pending-approvals-bar");
    expect(bar.getAttribute("aria-live")).toBe("polite");
    expect(screen.getByTestId("focus-inline-approval-btn")).toBeTruthy();
    expect(screen.getByTestId("view-all-approvals-btn")).toBeTruthy();
    const headerBadge = screen.getByTestId("approvals-header-badge");
    expect(headerBadge.textContent).toContain("1");
  });

  it("prevents duplicate resolve POST calls while an approval decision is already in flight", async () => {
    let resolveDeferred: (v: unknown) => void = () => {};
    mockRequest.mockImplementation((url: string) => {
      if (String(url).includes("/resolve")) {
        return new Promise((res) => {
          resolveDeferred = res;
        });
      }
      return Promise.resolve({ success: true });
    });

    const first = useChatStore.getState().resolveApproval("pa-discover-1", "approve");
    const second = useChatStore.getState().resolveApproval("pa-discover-1", "approve");

    const resolveCalls = mockRequest.mock.calls.filter(([url]) => String(url).includes("/resolve"));
    expect(resolveCalls).toHaveLength(1);

    resolveDeferred({ success: true });
    expect(await first).toBe(true);
    expect(await second).toBe(false);
  });

  it("opens approvals drawer when View All button in sticky bar is clicked", () => {
    render(<ChatWorkspace />);
    const viewAllBtn = screen.getByTestId("view-all-approvals-btn");
    fireEvent.click(viewAllBtn);
    expect(screen.getAllByTestId("session-feed").length).toBeGreaterThanOrEqual(1);
  });
});
