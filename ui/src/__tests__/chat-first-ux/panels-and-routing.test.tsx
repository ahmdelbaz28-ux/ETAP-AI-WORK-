import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore } from "../../store/chatStore";

const mockRequest = vi.fn();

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
  request: (...args: unknown[]) => mockRequest(...args),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
}));

import { AutoViewPanel } from "../../components/chat/AutoViewPanel";
import { ParametersDrawer } from "../../components/chat/ParametersDrawer";

describe("UX-15: AutoViewPanel responsive overlay <1536px and UX-16: ParametersDrawer error & retry", () => {
  beforeEach(() => {
    mockRequest.mockReset();
    useChatStore.setState({
      projectId: "SUB-01",
      streamStatus: "idle",
      activeView: "scada",
      results: [],
    });
  });

  it("UX-15: AutoViewPanel uses overlay positioning below 2xl (1536px) and docks inline only at >=2xl, with Escape support and >=44px close button", () => {
    render(<AutoViewPanel />);
    const panel = screen.getByTestId("auto-view-panel");
    expect(panel.className).toContain("fixed");
    expect(panel.className).toContain("2xl:static");

    const closeBtn = screen.getByTestId("autoview-close-btn");
    expect(closeBtn.className).toContain("min-h-[44px]");
    expect(closeBtn.className).toContain("min-w-[44px]");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(useChatStore.getState().activeView).toBeNull();
  });

  it("UX-16: ParametersDrawer displays explicit error banner, default markers, and working Retry button when GET parameters fails", async () => {
    mockRequest.mockRejectedValueOnce(new Error("500 Backend Error"));

    render(<ParametersDrawer open={true} onClose={() => {}} projectId="SUB-01" />);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const errBanner = screen.getByTestId("parameters-fetch-error");
    expect(errBanner.textContent).toContain("500 Backend Error");
    expect(screen.getAllByTestId("parameters-default-badge").length).toBeGreaterThanOrEqual(1);

    mockRequest.mockResolvedValueOnce({ convergence_tolerance: 1e-6, max_iterations: 75 });
    const retryBtn = screen.getByTestId("parameters-retry-btn");
    fireEvent.click(retryBtn);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByTestId("parameters-fetch-error")).toBeNull();
    expect(screen.queryAllByTestId("parameters-default-badge")).toHaveLength(0);
  });
});
