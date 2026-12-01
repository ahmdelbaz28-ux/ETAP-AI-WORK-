import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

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

import { ResultsCharts } from "../../components/viewer/ResultsCharts";

describe("UX-08: Engineering Charts RTL/LTR wrapper, explicit Arabic legend, and threshold annotations", () => {
  it("wraps charts in dir='ltr' container and renders Arabic color legend for voltage bounds", () => {
    render(
      <ResultsCharts
        summary={{
          chart_payload: {
            voltage_profile: [
              { bus: "Bus-1", voltage_pu: 1.0 },
              { bus: "Bus-2", voltage_pu: 0.96 },
              { bus: "Bus-3", voltage_pu: 0.91 },
            ],
            branch_loading: [{ branch: "Line-1", loading_pct: 85 }],
          },
        }}
      />,
    );

    const ltrWrap = screen.getByTestId("charts-ltr-canvas");
    expect(ltrWrap.getAttribute("dir")).toBe("ltr");

    const legend = screen.getByTestId("charts-status-legend");
    expect(legend.textContent).toContain("مقبول");
    expect(legend.textContent).toContain("تحذير");
    expect(legend.textContent).toContain("تجاوز");
    expect(legend.textContent).toContain("p.u.");
  });
});
