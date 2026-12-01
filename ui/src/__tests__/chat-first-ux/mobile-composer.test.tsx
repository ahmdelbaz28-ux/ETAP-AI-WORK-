import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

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
    user: { id: "u1", email: "eng@etap.com", role: "engineer" },
    logout: vi.fn(),
  }),
}));

vi.mock("../../lib/api", () => ({
  request: vi.fn().mockResolvedValue({ projects: [], pending: [], enabled: false, active: false, data: null }),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
}));

import { ChatWorkspace } from "../../app/ChatWorkspace";
import { MessageList } from "../../components/chat/MessageList";
import { MessageInput } from "../../components/chat/MessageInput";

describe("UX-01: Mobile composer & scroll container structure", () => {
  it("renders MessageList empty state inside a min-h-0 overflow-y-auto scrollable container", () => {
    render(<MessageList messages={[]} />);
    const empty = screen.getByTestId("chat-empty-state");
    expect(empty.className).toContain("overflow-y-auto");
    expect(empty.className).toContain("min-h-0");
  });

  it("renders ChatWorkspace conversation column with min-h-0 and non-shrinking composer dock", () => {
    render(<ChatWorkspace />);
    const column = screen.getByTestId("chat-conversation-column");
    expect(column.className).toContain("min-h-0");
    const dock = screen.getByTestId("chat-composer-dock");
    expect(dock.className).toContain("shrink-0");
  });

  it("includes safe-area-inset-bottom padding on mobile MessageInput form", () => {
    render(<MessageInput />);
    const form = screen.getByTestId("message-input-form");
    expect(form.className).toMatch(/safe-area-inset-bottom/);
  });
});
