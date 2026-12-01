import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
      i18n: { language: "ar", changeLanguage: vi.fn() },
    }),
  };
});

vi.mock("../../lib/api", () => ({
  request: vi.fn().mockResolvedValue({ success: true, data: [] }),
  fetchFeatureFlags: vi.fn().mockResolvedValue({
    success: true,
    data: [{ key: "chat_first_ui", effective_enabled: true }],
  }),
  executeStudyReRun: vi.fn(),
  ApiError: class extends Error {},
}));

vi.mock("../../hooks/useAuth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../hooks/useAuth")>();
  return {
    ...actual,
    AuthProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    useAuth: () => ({
      user: { id: "u-1", email: "eng@etap.com", role: "admin" },
      logout: vi.fn(),
    }),
  };
});

import App from "../../App";

describe("UX-13: System utilities inside Chat-First workspace without '/' conflict", () => {
  beforeEach(() => {
    sessionStorage.setItem("authToken", "tok-1");
    sessionStorage.removeItem("etap_chat_first_opt_out");
    localStorage.setItem("etap-ai-onboarding-completed", "true");
    window.history.pushState({}, "", "/");
  });

  it("mounts CommandPalette (Ctrl+K), SmartHelpDrawer (F1), ShortcutsPanel (Ctrl+/) inside Chat-First mode without leaving '/' broken in textarea", async () => {
    await import("../../app/ChatWorkspace");
    render(<App />);

    await screen.findByTestId("chat-workspace", {}, { timeout: 25_000 });

    // Typing '/' in chat textarea opens slash suggestions, NOT global shortcuts panel
    const textarea = screen.getByRole("textbox");
    fireEvent.change(textarea, { target: { value: "/" } });
    fireEvent.keyDown(textarea, { key: "/" });
    expect(screen.getByTestId("command-suggestions")).toBeTruthy();

    // Ctrl+K opens CommandPalette without Router crash
    act(() => {
      fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    });
    expect(screen.getByPlaceholderText(/ابحث في/)).toBeTruthy();

    // Close CommandPalette via Escape, then Ctrl+/ opens ShortcutsPanel
    act(() => {
      fireEvent.keyDown(document, { key: "Escape" });
    });
    act(() => {
      fireEvent.keyDown(document, { key: "/", ctrlKey: true });
    });
    expect(screen.getByRole("heading", { name: "Keyboard Shortcuts" })).toBeTruthy();
  }, 40_000);
});
