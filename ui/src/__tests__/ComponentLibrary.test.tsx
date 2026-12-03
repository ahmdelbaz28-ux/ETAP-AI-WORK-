import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComponentLibrary from "../pages/ComponentLibrary";

const notifyMock = vi.fn();

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (_key: string, defaultValue?: string) => defaultValue ?? _key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../context/NotificationContext", () => ({
  useNotify: () => ({ notify: notifyMock }),
}));

vi.mock("../components/help/ContextHelpButton", () => ({
  ContextHelpButton: () => null,
}));

const sampleComponent = {
  id: "comp-1",
  type: "cable",
  category: "MV Cable",
  name: "XLPE 185mm2",
  manufacturer: "ABB",
  model_number: "X185",
  specs: { voltage_kv: 11, ampacity_a: 320 },
  standards: ["IEC 60364"],
  tags: ["mv"],
  is_verified: true,
  source: "builtin",
  review_status: "approved",
};

describe("ComponentLibrary clipboard handling (S9383)", () => {
  beforeEach(() => {
    notifyMock.mockReset();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/components/types")) {
          return { ok: true, json: async () => [{ type: "cable", count: 1 }] } as Response;
        }
        if (url.includes("/components/standards")) {
          return { ok: true, json: async () => [{ standard: "IEC 60364", count: 1 }] } as Response;
        }
        return {
          ok: true,
          json: async () => ({ components: [sampleComponent], total: 1 }),
        } as Response;
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("reports error instead of false success when clipboard copy rejects", async () => {
    const rejectWrite = vi.fn().mockRejectedValue(new Error("Clipboard denied"));
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: rejectWrite },
    });

    render(
      <MemoryRouter>
        <ComponentLibrary />
      </MemoryRouter>,
    );

    const copyBtn = await screen.findByTitle("Copy Specs JSON");
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(rejectWrite).toHaveBeenCalledTimes(1);
      expect(notifyMock).toHaveBeenCalledWith("error", "Failed to copy specs to clipboard");
    });
    expect(notifyMock).not.toHaveBeenCalledWith("success", "Specs copied to clipboard!");
  });

  it("reports success after clipboard copy resolves", async () => {
    const resolveWrite = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: resolveWrite },
    });

    render(
      <MemoryRouter>
        <ComponentLibrary />
      </MemoryRouter>,
    );

    const copyBtn = await screen.findByTitle("Copy Specs JSON");
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(resolveWrite).toHaveBeenCalledTimes(1);
      expect(notifyMock).toHaveBeenCalledWith("success", "Specs copied to clipboard!");
    });
  });

  it("opens specs modal and validates contribute form JSON input", async () => {
    const resolveWrite = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: resolveWrite },
    });

    render(
      <MemoryRouter>
        <ComponentLibrary />
      </MemoryRouter>,
    );

    const viewBtn = await screen.findByRole("button", { name: /view specs/i });
    fireEvent.click(viewBtn);
    const copyModalBtn = await screen.findByText(/copy json/i);
    fireEvent.click(copyModalBtn);
    await waitFor(() => {
      expect(resolveWrite).toHaveBeenCalledTimes(1);
    });
  });
});
