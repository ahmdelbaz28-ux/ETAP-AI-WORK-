import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore } from "../../store/chatStore";

vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  const ar = (await import("../../locales/ar.json")).default;
  const getKey = (obj: Record<string, unknown>, path: string): string | undefined => {
    const val = path.split(".").reduce<unknown>((acc, k) => {
      if (acc && typeof acc === "object") return (acc as Record<string, unknown>)[k];
      return undefined;
    }, obj);
    return typeof val === "string" ? val : undefined;
  };
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string, fallback?: string) => getKey(ar as unknown as Record<string, unknown>, key) ?? fallback ?? key,
      i18n: { language: "ar" },
    }),
  };
});

vi.mock("../../lib/api", () => ({
  request: vi.fn().mockResolvedValue({ success: true, data: [] }),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
}));

import { AutoApproveToggle } from "../../components/chat/AutoApproveToggle";
import { MessageInput } from "../../components/chat/MessageInput";

describe("UX-06: AutoApproveToggle & MessageInput unambiguous localized copy", () => {
  beforeEach(() => {
    useChatStore.setState({
      autoApprove: { enabled: true, loading: false, error: null },
      approvals: [],
      emergencyStop: { active: false, activating: false, lastResult: null, error: null },
      draft: "",
    });
  });

  it("renders consistent Arabic copy clarifying read/advisory auto-approve vs control confirmation (no hardcoded English or Low-Risk contradiction)", () => {
    render(
      <>
        <AutoApproveToggle />
        <MessageInput />
      </>,
    );

    const toggleWrap = screen.getByTestId("auto-approve-toggle");
    const statusLine = screen.getByTestId("auto-approve-status");

    expect(toggleWrap.textContent).not.toContain("Auto-approve session actions");
    expect(toggleWrap.textContent).not.toContain("Each action requires explicit approval");
    expect(/[\u0600-\u06FF]/.test(toggleWrap.textContent ?? "")).toBe(true);
    expect(toggleWrap.textContent).toContain("القراءة");
    expect(toggleWrap.textContent).toContain("التحكم");

    expect(statusLine.textContent).not.toContain("Auto-Approve Enabled (Low-Risk)");
    expect(/[\u0600-\u06FF]/.test(statusLine.textContent ?? "")).toBe(true);
    expect(statusLine.textContent).toContain("قراءة");
    expect(statusLine.textContent).toContain("تأكيد");
  });
});
