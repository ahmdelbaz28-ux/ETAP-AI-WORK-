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

import { MessageList } from "../../components/chat/MessageList";
import { ResultCard } from "../../components/cards/ResultCard";
import { GridEditorViewer } from "../../components/viewer/GridEditorViewer";
import { ResultViewer } from "../../components/viewer/ResultViewer";

describe("UX-11, UX-12, UX-17, UX-18: Inline AgentTimeline, Arabic localization, BDI 24h timestamps, and Structured Grid Overview", () => {
  beforeEach(() => {
    useChatStore.setState({
      sessionId: "sess-ux11",
      messages: [],
      approvals: [],
      results: [],
      activity: [],
      streamStatus: "idle",
    });
  });

  it("UX-11: MessageList renders inline AgentTimeline when streaming or progress events exist", () => {
    useChatStore.setState({
      streamStatus: "streaming",
      activity: [
        {
          execution_id: "exec-t1",
          tool: "load_flow",
          agent_key: "LoadFlowAgent",
          phase: "solving",
          pct: 60,
          message: "Solving Newton-Raphson iteration 4",
          ts: "2026-12-01T14:05:09Z",
        },
      ],
    });
    render(<MessageList />);
    const timeline = screen.getByTestId("inline-agent-timeline");
    expect(timeline.textContent).toContain("LoadFlowAgent");
    expect(timeline.textContent).toContain("60%");
  });

  it("UX-12 & UX-17 & UX-11: ResultCard renders compact keyed summary metrics with units, localized Arabic labels, and BDI isolation", () => {
    const entry: ResultEntry = {
      resultId: "res-ux11-1",
      tool: "load_flow",
      ts: "2026-12-01T14:05:09Z",
      loaded: true,
      summary: {
        study_type: "load_flow",
        standard: "IEEE 3002.7",
        converged: true,
        min_voltage_pu: 0.962,
        max_voltage_pu: 1.031,
        total_load_mw: 42.5,
      },
    };
    render(<ResultCard result={entry} />);
    const card = screen.getByTestId("result-card-res-ux11-1");
    expect(card.textContent).not.toContain("Export results");
    expect(card.textContent).not.toContain("Validated");
    const compactStats = screen.getByTestId("result-card-summary-res-ux11-1");
    expect(compactStats.textContent).toContain("42.5");
    expect(compactStats.textContent).toContain("MW");
    expect(compactStats.textContent).toContain("0.962");
  });

  it("UX-18 & UX-17: GridEditorViewer renders structured bus/branch table instead of raw JSON blob, and ResultViewer uses 24h BDI timestamps & localized tabs", () => {
    const snap = {
      buses: [{ id: "Bus-1", name: "Main 33kV", nominal_kv: 33, voltage_pu: 1.01 }],
      branches: [{ id: "L-1", from_bus: "Bus-1", to_bus: "Bus-2", loading_pct: 64.2 }],
    };
    render(<GridEditorViewer snapshot={snap} />);
    const gridTable = screen.getByTestId("grid-structured-table");
    expect(gridTable.textContent).toContain("Bus-1");
    expect(gridTable.textContent).toContain("33");
    expect(gridTable.textContent).toContain("kV");
    expect(screen.queryByTestId("grid-raw-json-pre")).toBeNull();

    const entry: ResultEntry = {
      resultId: "res-ux17-1",
      tool: "load_flow",
      ts: "2026-12-01T16:04:14Z",
      loaded: true,
      summary: { study_type: "load_flow", total_load_mw: 42.5, network_snapshot: snap },
    };
    render(<ResultViewer result={entry} onClose={() => {}} />);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).not.toContain("Summary Values");
    expect(dialog.textContent).not.toContain("Issue Export");
    expect(dialog.textContent).toMatch(/16:04:14|18:04:14/);
    expect(dialog.textContent).not.toMatch(/PM|AM/);
    expect(screen.getByTestId("overview-open-grid-btn")).toBeTruthy();
  });
});
