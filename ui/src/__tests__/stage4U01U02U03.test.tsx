/**
 * @vitest-environment jsdom
 */

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatWorkspace } from "../app/ChatWorkspace";
import { ResultsCharts } from "../components/viewer/ResultsCharts";
import { NotificationProvider } from "../context/NotificationContext";
import { removeAuthToken, setAuthToken } from "../lib/tokenStorage";
import Diagnostics from "../pages/Diagnostics";
import { _resetWsStateForTesting, useChatStore } from "../store/chatStore";

vi.mock("../hooks/useAuth", () => ({
  useAuth: () => ({
    user: { name: "Eng. Ahmed", email: "ahmed@etap.test", role: "engineer" },
    logout: vi.fn(),
  }),
}));
vi.mock("../components/layout/ProjectSelector", () => ({
  ProjectSelector: () => <div data-testid="mock-project-selector" />,
}));
vi.mock("../components/chat/IntegrationStatusPills", () => ({
  IntegrationStatusPills: () => <div />,
}));
vi.mock("../components/chat/TokenBudgetIndicator", () => ({
  TokenBudgetIndicator: () => <div />,
}));
vi.mock("../components/chat/SessionFeed", () => ({
  SessionFeed: () => <div />,
}));
vi.mock("../components/chat/MessageList", () => ({
  MessageList: () => <div />,
}));
vi.mock("../components/chat/MessageInput", () => ({
  MessageInput: () => <div />,
}));
vi.mock("../components/chat/ActivityDrawer", () => ({
  ActivityDrawer: () => <div />,
}));
vi.mock("../components/chat/ParametersDrawer", () => ({
  ParametersDrawer: () => null,
}));
vi.mock("../components/chat/AISettingsModal", () => ({
  AISettingsModal: () => null,
}));

describe("Stage 4 UI — U-01, U-02, U-03 Verification", () => {
  beforeEach(() => {
    class MockResizeObserver {
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    }
    globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;

    if (!window.matchMedia) {
      window.matchMedia = vi.fn().mockImplementation((q: string) => ({
        matches: false,
        media: q,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }));
    }
  });

  afterEach(() => {
    cleanup();
    removeAuthToken();
    _resetWsStateForTesting();
    vi.restoreAllMocks();
  });

  it("U-01: ChatWorkspace displays live per-node progress strip from job_progress events", () => {
    useChatStore.setState({
      activity: [
        {
          execution_id: "exec-u01",
          phase: "solving",
          pct: 48,
          message: "Running load_flow via LoadFlowAgent",
          agent_key: "LoadFlowAgent",
          tool: "LoadFlowAgent",
          trace: ["Running load_flow via LoadFlowAgent"],
        },
      ],
    });
    vi.spyOn(useChatStore.getState(), "connectSession").mockImplementation(() => {});
    vi.spyOn(useChatStore.getState(), "disconnectSession").mockImplementation(() => {});

    render(
      <MemoryRouter>
        <ChatWorkspace />
      </MemoryRouter>,
    );

    const strip = screen.getByTestId("workspace-progress-strip");
    expect(strip).toBeTruthy();
    expect(screen.getByTestId("workspace-progress-pct").textContent).toBe("48%");
    expect(screen.getByTestId("workspace-progress-agent").textContent).toBe("LoadFlowAgent");
    expect(screen.getByTestId("workspace-progress-message").textContent).toContain("LoadFlowAgent");
  });

  it("U-02: Diagnostics renders UI Build Parity panel from /api/v1/diagnostics/ui-build", async () => {
    setAuthToken("jwt-u02-viewer");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
      if (url.includes("/api/v1/diagnostics/ui-build")) {
        return new Response(
          JSON.stringify({
            backend_version: "2.4.1",
            deploy_sha: "abc1234",
            ui_dist_present: true,
            ui_dist_entry_file: "index-test.js",
            ui_dist_entry_hash: "deadbeef1234",
            ui_dist_fingerprint: "fp-999",
            computed_ui_fingerprint: "fp-999",
            in_sync: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ ok: true, status: "healthy" }), { status: 200 });
    });

    render(
      <MemoryRouter>
        <NotificationProvider>
          <Diagnostics />
        </NotificationProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-ui-build-card").textContent).toContain("IN SYNC");
    });
    const cardText = screen.getByTestId("diagnostics-ui-build-card").textContent ?? "";
    expect(cardText).toContain("2.4.1");
    expect(cardText).toContain("deadbeef1234");
    expect(cardText).toContain("fp-999");
  });

  it("U-03: ResultsCharts renders Load Flow bounds, logarithmic TCC chart, and Arc Flash 495mm card", () => {
    const { rerender } = render(
      <ResultsCharts
        summary={{
          chart_payload: {
            kind: "load_flow",
            voltage_profile: [
              { bus: "Bus 1", voltage_pu: 1.0 },
              { bus: "Bus 2", voltage_pu: 0.96 },
            ],
            branch_loading: [{ branch: "Line 1", loading_pct: 72 }],
          },
        }}
      />,
    );
    expect(screen.getByTestId("voltage-profile-chart")).toBeTruthy();
    expect(screen.getByTestId("branch-loading-chart")).toBeTruthy();

    rerender(
      <ResultsCharts
        summary={{
          chart_payload: {
            kind: "tcc",
            curves: [
              {
                device: "R1",
                curve_type: "IEC_SI",
                points: [
                  { current_a: 300, time_s: 1.8 },
                  { current_a: 1200, time_s: 0.45 },
                ],
              },
            ],
          },
        }}
      />,
    );
    expect(screen.getByTestId("tcc-log-chart")).toBeTruthy();

    rerender(
      <ResultsCharts
        summary={{
          chart_payload: {
            kind: "arc_flash",
            incident_energy_cal_cm2: 6.4,
            working_distance_mm: 495,
            arc_flash_boundary_mm: 1240,
            ppe_category: "2",
          },
        }}
      />,
    );
    const afCard = screen.getByTestId("arc-flash-visual-card");
    expect(afCard.textContent).toContain("495 mm");
    expect(afCard.textContent).toContain("PPE Cat 2");

    rerender(<ResultsCharts summary={{}} />);
    expect(screen.getByTestId("result-viewer-charts-empty")).toBeTruthy();
  });
});
