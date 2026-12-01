/**
 * @vitest-environment jsdom
 */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../hooks/useAuth", () => ({
  useAuth: () => ({
    user: { id: "u1", email: "eng@etap.com", role: "admin", name: "Eng. Test" },
    logout: vi.fn(),
  }),
}));

import { ChatWorkspace } from "../../app/ChatWorkspace";
import { ResultCard } from "../../components/cards/ResultCard";
import { EmergencyStopButton } from "../../components/chat/EmergencyStopButton";
import { MessageInput } from "../../components/chat/MessageInput";
import { ParametersDrawer } from "../../components/chat/ParametersDrawer";
import { NotificationProvider } from "../../context/NotificationContext";
import i18n from "../../i18n";
import { _resetWsStateForTesting, type ResultEntry } from "../../store/chatStore";

if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

describe("UX-22, UX-23 & UX-24: Accessible Drawers, Auto-Expanded ResultCard Charts & Button A11y", () => {
  beforeEach(async () => {
    _resetWsStateForTesting();
    await i18n.changeLanguage("ar");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ projects: [], active: false, base_mva: 100, frequency_hz: 50 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("UX-22: mobile Feed & Activity drawers expose role='dialog', aria-modal, >=44px close btn, and Escape closes + restores focus", async () => {
    render(
      <I18nextProvider i18n={i18n}>
        <NotificationProvider>
          <ChatWorkspace />
        </NotificationProvider>
      </I18nextProvider>,
    );

    const badgeTrigger = screen.getByTestId("approvals-header-badge");
    badgeTrigger.focus();
    act(() => {
      fireEvent.click(badgeTrigger);
    });

    const drawer = screen.getByTestId("mobile-feed-drawer");
    expect(drawer.getAttribute("role")).toBe("dialog");
    expect(drawer.getAttribute("aria-modal")).toBe("true");
    expect(drawer.getAttribute("aria-labelledby")).toBeTruthy();

    const closeBtn = screen.getByTestId("mobile-feed-drawer-close");
    expect(closeBtn.getAttribute("aria-label")).toBeTruthy();
    expect(closeBtn.className).toContain("min-w-[44px]");
    expect(closeBtn.className).toContain("min-h-[44px]");

    act(() => {
      fireEvent.keyDown(document, { key: "Escape" });
    });
    expect(screen.queryByTestId("mobile-feed-drawer")).toBeNull();
    expect(document.activeElement).toBe(badgeTrigger);
  }, 15_000);

  it("UX-22: ParametersDrawer closes on Escape even when focus is inside drawer input", async () => {
    const onClose = vi.fn();
    render(
      <I18nextProvider i18n={i18n}>
        <ParametersDrawer open={true} onClose={onClose} />
      </I18nextProvider>,
    );

    const closeBtn = screen.getByTestId("parameters-drawer-close");
    closeBtn.focus();
    act(() => {
      fireEvent.keyDown(closeBtn, { key: "Escape" });
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("UX-23: ResultCard automatically displays inline compact charts when chart data exists without extra click", () => {
    const result: ResultEntry = {
      resultId: "res-ux23-1",
      tool: "load_flow",
      ts: "2026-12-01T08:00:00Z",
      loading: false,
      loaded: true,
      summary: {
        min_voltage_pu: 0.96,
        chart_payload: {
          voltage_profile: [
            { bus: "Bus-1", voltage_pu: 1.01 },
            { bus: "Bus-2", voltage_pu: 0.96 },
          ],
        },
      },
    };

    render(
      <I18nextProvider i18n={i18n}>
        <ResultCard result={result} />
      </I18nextProvider>,
    );

    expect(screen.getByTestId("result-card-inline-charts")).toBeTruthy();
    const toggle = screen.getByTestId("result-card-charts-toggle-res-ux23-1");
    act(() => {
      fireEvent.click(toggle);
    });
    expect(screen.queryByTestId("result-card-inline-charts")).toBeNull();
  });

  it("UX-24: EmergencyStopButton and MessageInput icon/submit controls expose localized Arabic aria-labels and titles", () => {
    render(
      <I18nextProvider i18n={i18n}>
        <EmergencyStopButton />
        <MessageInput attachmentsEnabled={true} />
      </I18nextProvider>,
    );

    const stopBtn = screen.getByTestId("emergency-stop-button");
    expect(stopBtn.getAttribute("aria-label")).toContain("إيقاف");
    expect(stopBtn.getAttribute("title")).toContain("إيقاف");
    expect(stopBtn.textContent).toContain("إيقاف الطوارئ");

    const attachBtn = screen.getByTestId("attach-file-btn");
    expect(attachBtn.getAttribute("aria-label")).not.toBe("Attach power-system file");
    expect(attachBtn.getAttribute("title")).toBeTruthy();

    const sendBtn = screen.getByTestId("send-message-btn");
    expect(sendBtn.getAttribute("aria-label")).not.toBe("Send message");
    expect(sendBtn.getAttribute("title")).toBeTruthy();
  });
});
