import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useChatStore, type ResultEntry } from "../../store/chatStore";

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
  request: vi.fn().mockResolvedValue({ data: [] }),
  fetchFeatureFlags: vi.fn().mockResolvedValue({ success: true, data: [] }),
  executeStudyReRun: vi.fn(),
  ApiError: class extends Error {},
}));

import { ResultCard } from "../../components/cards/ResultCard";
import { ResultViewer } from "../../components/viewer/ResultViewer";

describe("UX-09: Single authoritative engineering standard across ResultCard and ResultViewer", () => {
  beforeEach(() => {
    useChatStore.setState({ selectedResultId: null, results: [], projectId: "SUB-01" });
  });

  it("shows IEEE 3002.7 (never [IEC 60909 / IEEE 1584]) in ResultViewer header for load_flow", () => {
    const entry: ResultEntry = {
      resultId: "res-lf-std-1",
      tool: "load_flow",
      loaded: true,
      summary: { study_type: "load_flow", standard: "IEEE 3002.7", converged: true },
    };

    render(
      <>
        <ResultCard result={entry} />
        <ResultViewer result={entry} onClose={() => {}} />
      </>,
    );

    const cardBanner = screen.getByTestId("validation-banner-res-lf-std-1");
    expect(cardBanner.textContent).toContain("IEEE 3002.7");

    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("IEEE 3002.7");
    expect(dialog.textContent).not.toContain("IEC 60909 / IEEE 1584");
  });

  it("shows IEC 60909 consistently for short_circuit and never displays IEEE 1584 for short_circuit", () => {
    const entry: ResultEntry = {
      resultId: "res-sc-std-1",
      tool: "short_circuit",
      loaded: true,
      summary: { study_type: "short_circuit" },
    };

    render(<ResultViewer result={entry} onClose={() => {}} />);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("IEC 60909");
    expect(dialog.textContent).not.toContain("IEEE 1584");
  });

  it("preserves Educational (Non-Compliant) honesty on arc_flash across both Card and Viewer", () => {
    const entry: ResultEntry = {
      resultId: "res-af-std-1",
      tool: "arc_flash",
      loaded: true,
      summary: { study_type: "arc_flash", incident_energy_cal_cm2: 5.2 },
    };

    render(
      <>
        <ResultCard result={entry} />
        <ResultViewer result={entry} onClose={() => {}} />
      </>,
    );

    const cardBanner = screen.getByTestId("validation-banner-res-af-std-1");
    expect(cardBanner.textContent).toContain("Educational (Non-Compliant)");
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("Educational (Non-Compliant)");
  });
});
