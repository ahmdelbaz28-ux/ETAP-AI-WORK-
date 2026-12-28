/**
 * @vitest-environment jsdom
 *
 * R16 Sonar coverage tests — UI components.
 *
 * Purpose: genuinely execute recently-added code paths that the vitest suite
 * did not cover yet (see `git diff cc7f1a9d5^..HEAD` per file):
 *   - components/chat/MessageList.tsx   → inline approvals/results blocks inside
 *                                         the conversation list, scroll effect,
 *                                         updated IEEE 3002.2 suggestion prompt
 *   - components/Navbar.tsx             → pointer-events-none decorative badge,
 *                                         language toggle, sign-out flow
 *   - components/chat/QuickActionsBar.tsx → updated IEEE 3002.2 command payload
 *   - components/chat/MessageInput.tsx  → MediaRecorder mic fallback branches,
 *                                         voice command → draft, emergency voice
 *                                         confirm dialog + bypass, transcript clear
 *   - components/chat/ParametersDrawer.tsx → fetch-failure alert + defaults badge,
 *                                         retry recovery, save success alert
 *   - components/viewer/ResultViewer.tsx → resolved study standard in modal title,
 *                                         table/diff tabs, CSV export download
 *   - app/ChatWorkspace.tsx             → SlideOverDrawer portal + drawer-prefixed
 *                                         feed cards, more-menu Escape handling,
 *                                         context-strip toggle
 *   - pages/CadStudio.tsx               → handleExportRawSldDxf success & failure
 *   - pages/DataExport.tsx              → `void handleExport` card/button click path
 *   - pages/Login.tsx                   → noValidate username submission, password
 *                                         autoComplete toggle
 *
 * Everything runs offline: lib/api, useVoiceControl, useAuth, react-router and
 * react-i18next are mocked; fetch is stubbed with in-memory responses.
 */
import { cleanup, fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { _resetWsStateForTesting, useChatStore, type ResultEntry } from "../store/chatStore";
import { MessageList } from "../components/chat/MessageList";
import { Navbar } from "../components/Navbar";
import { QuickActionsBar } from "../components/chat/QuickActionsBar";
import { MessageInput } from "../components/chat/MessageInput";
import { ParametersDrawer } from "../components/chat/ParametersDrawer";
import { ResultViewer } from "../components/viewer/ResultViewer";
import { ChatWorkspace } from "../app/ChatWorkspace";
import { CadStudioPage } from "../pages/CadStudio";
import DataExport from "../pages/DataExport";
import Login from "../pages/Login";

// ─── shared hoisted mocks ────────────────────────────────────────────────────

const apiMock = vi.hoisted(() => ({
  request: vi.fn(),
  fetchFeatureFlags: vi.fn(),
  exportSldDxfDirect: vi.fn(),
  markAllNotificationsRead: vi.fn(),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    request: apiMock.request,
    fetchFeatureFlags: apiMock.fetchFeatureFlags,
    exportSldDxfDirect: apiMock.exportSldDxfDirect,
    markAllNotificationsRead: apiMock.markAllNotificationsRead,
  };
});

const voiceMock = vi.hoisted(() => {
  const fns = {
    startListening: vi.fn(),
    stopListening: vi.fn(),
    startRecording: vi.fn(),
    stopRecording: vi.fn(),
    stopRecordingAndTranscribe: vi.fn(async () => null),
    checkServerAsrStatus: vi.fn(async () => "disabled" as const),
    clearTranscript: vi.fn(),
  };
  const state = {
    isListening: false,
    isRecording: false,
    isSupported: true,
    isMediaRecorderSupported: false,
    transcript: "",
    interimTranscript: "",
    ambiguousSuggestions: [] as Array<{ commandText: string; description?: string }>,
    lastError: null as string | null,
    activeLocale: "en-US",
    asrStatus: "unknown" as string,
    serverAsrEnabled: false,
    isTranscribing: false,
    remainingSeconds: null as number | null,
    ...fns,
  };
  const optsRef: {
    current: {
      onTranscript?: (text: string) => void;
      onCommand?: (
        cmd: { type: string; commandText: string; description: string },
        transcript: string,
      ) => void;
      onAmbiguousCommand?: (suggestions: Array<{ commandText: string }>) => void;
    } | null;
  } = { current: null };
  return { state, fns, optsRef };
});

vi.mock("../hooks/useVoiceControl", () => ({
  useVoiceControl: (opts: NonNullable<typeof voiceMock.optsRef.current>) => {
    voiceMock.optsRef.current = opts;
    return voiceMock.state;
  },
  sanitizeTranscriptWithServer: vi.fn(async (text: string) => text),
  VOICE_MAX_DURATION_SECONDS: 45,
}));

const authMock = vi.hoisted(() => ({ login: vi.fn(), logout: vi.fn() }));

vi.mock("../hooks/useAuth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../hooks/useAuth")>();
  return {
    ...actual,
    useAuth: () => ({
      user: { id: "u1", email: "eng@etap.com", full_name: "Engineer", role: "admin" },
      isAuthenticated: true,
      isLoading: false,
      login: authMock.login,
      logout: authMock.logout,
      register: vi.fn(),
      refreshToken: vi.fn(),
    }),
  };
});

const navigateMock = vi.hoisted(() => vi.fn());

vi.mock("react-router", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router")>();
  return { ...actual, useNavigate: () => navigateMock };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallbackOrOpts?: string | Record<string, unknown>, opts?: Record<string, unknown>) => {
      const translations: Record<string, string> = {
        "auth.emailLabel": "Email",
        "auth.passwordLabel": "Password",
        "auth.loginButton": "Sign in",
        "auth.loggingIn": "Signing in",
        "auth.rememberMe": "Remember me",
        "auth.forgotPassword": "Forgot password?",
        "auth.errorMissingFields": "Email and password are required",
      };
      const str =
        translations[key] ??
        (typeof fallbackOrOpts === "string"
          ? fallbackOrOpts
          : typeof fallbackOrOpts?.defaultValue === "string"
            ? fallbackOrOpts.defaultValue
            : key);
      const vars = typeof fallbackOrOpts === "object" && fallbackOrOpts !== null ? fallbackOrOpts : opts;
      let out = str;
      if (vars) {
        for (const [name, value] of Object.entries(vars)) {
          out = out.replace(new RegExp(`\\{\\{\\s*${name}\\s*\\}\\}`, "g"), String(value));
        }
      }
      return out;
    },
    i18n: { language: "en", changeLanguage: vi.fn().mockResolvedValue(undefined) },
  }),
}));

// ─── shared fixtures & helpers ───────────────────────────────────────────────

const TEST_APPROVAL = {
  id: "pa-r16-1",
  session_id: "sess-r16",
  tool: "load_flow",
  args_hash: "sha256:abc",
  risk_class: "medium",
  status: "pending",
  expires_at: "2099-01-01T00:00:00Z",
  requested_by_role: "admin",
};

const BASE_RESULT: ResultEntry = {
  resultId: "res-r16-1",
  tool: "load_flow",
  ts: "2026-12-01T16:04:14Z",
  loaded: true,
  summary: {
    study_type: "load_flow",
    converged: true,
    min_voltage_pu: 0.97,
    total_load_mw: 45,
    results: [{ bus: "Bus-1", voltage_pu: 1.02 }],
  },
};

const ACTIVITY_EVENT = {
  execution_id: "exec-r16-1",
  tool: "load_flow",
  agent_key: "LoadFlowAgent",
  phase: "solving",
  pct: 55,
  message: "Solving iteration 3",
  ts: "2026-12-01T14:05:09Z",
};

const realCreateObjectURL = URL.createObjectURL;
const realRevokeObjectURL = URL.revokeObjectURL;
const createObjectURLSpy = vi.fn(() => "blob:mock-url");
const revokeObjectURLSpy = vi.fn();

const fetchMock = vi.fn();

function stubUrlObjectCreation() {
  URL.createObjectURL = createObjectURLSpy as unknown as typeof URL.createObjectURL;
  URL.revokeObjectURL = revokeObjectURLSpy as unknown as typeof URL.revokeObjectURL;
}

beforeEach(() => {
  stubUrlObjectCreation();
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => ({
    ok: true,
    json: async () => [],
    blob: async () => new Blob(["r16"]),
    text: async () => "",
  }));

  apiMock.request.mockReset();
  apiMock.request.mockResolvedValue({ success: true, data: [] });
  apiMock.fetchFeatureFlags.mockReset();
  apiMock.fetchFeatureFlags.mockResolvedValue({ success: true, data: [] });
  apiMock.exportSldDxfDirect.mockReset();
  apiMock.markAllNotificationsRead.mockReset();
  apiMock.markAllNotificationsRead.mockResolvedValue({});
  authMock.login.mockReset();
  authMock.logout.mockReset();
  navigateMock.mockReset();

  // reset hoisted voice-control state
  Object.assign(voiceMock.state, {
    isListening: false,
    isRecording: false,
    isSupported: true,
    isMediaRecorderSupported: false,
    transcript: "",
    interimTranscript: "",
    ambiguousSuggestions: [],
    lastError: null,
    asrStatus: "unknown",
    serverAsrEnabled: false,
    isTranscribing: false,
    remainingSeconds: null,
  });
  voiceMock.optsRef.current = null;
  for (const fn of Object.values(voiceMock.fns)) fn.mockClear();

  createObjectURLSpy.mockClear();
  revokeObjectURLSpy.mockClear();

  _resetWsStateForTesting();
  useChatStore.setState({
    messages: [],
    approvals: [],
    results: [],
    activity: [],
    proposedActions: [],
    decisions: [],
    approvalResults: [],
    streamStatus: "idle",
    projectId: null,
    selectedResultId: null,
    sessionId: "sess-r16",
    approvalsError: null,
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  URL.createObjectURL = realCreateObjectURL;
  URL.revokeObjectURL = realRevokeObjectURL;
});

// ─── MessageList ─────────────────────────────────────────────────────────────

describe("r16-sonar: MessageList inline approvals/results blocks", () => {
  it("renders inline approval, result and timeline blocks inside the conversation list when messages exist", () => {
    useChatStore.setState({
      approvals: [TEST_APPROVAL],
      results: [BASE_RESULT],
      activity: [ACTIVITY_EVENT],
      messages: [
        {
          id: "m-user-1",
          role: "user",
          content: "Run a load flow study",
          status: "complete",
          createdAt: 1,
        },
        {
          id: "m-bot-1",
          role: "assistant",
          content: "Study completed with voltage 1.02 p.u.",
          status: "complete",
          createdAt: 2,
        },
      ],
    });

    const { container } = render(<MessageList />);

    // Non-empty conversation container (not the empty state)
    const conversation = screen.getByTestId("message-list");
    expect(conversation).toBeDefined();
    expect(screen.queryByTestId("chat-empty-state")).toBeNull();

    // Inline blocks render after the message bubbles, inside the same scroll container
    const approvalsBlock = screen.getByTestId("inline-approvals-list");
    const resultsBlock = screen.getByTestId("inline-results-list");
    expect(conversation.contains(approvalsBlock)).toBe(true);
    expect(conversation.contains(resultsBlock)).toBe(true);
    expect(approvalsBlock.getAttribute("aria-label")).toBe("Pending approvals (1)");
    expect(screen.getByTestId("approval-card-pa-r16-1")).toBeDefined();
    expect(screen.getByTestId("result-card-res-r16-1")).toBeDefined();

    // The scroll effect settled the container (scrollHeight branch executed)
    expect(container.querySelector('[data-testid="message-list"]')).not.toBeNull();
  });

  it("empty state renders inline cards and the updated IEEE 3002.2 suggestion prompt", () => {
    const sendSpy = vi.fn().mockResolvedValue(true);
    useChatStore.setState({
      approvals: [TEST_APPROVAL],
      results: [BASE_RESULT],
      activity: [ACTIVITY_EVENT],
      messages: [],
      sendMessage: sendSpy,
    });

    render(<MessageList />);

    const emptyState = screen.getByTestId("chat-empty-state");
    expect(emptyState).toBeDefined();
    expect(screen.queryByTestId("message-list")).toBeNull();

    // Approvals + results render inline even before any conversation exists
    expect(screen.getByTestId("inline-approvals-list")).toBeDefined();
    expect(screen.getByTestId("inline-results-list")).toBeDefined();
    expect(screen.getByTestId("inline-agent-timeline")).toBeDefined();

    // The Load Flow suggestion card carries the updated standard and dispatches it
    const card = screen.getByTestId("suggestion-card-load-flow");
    expect(card.getAttribute("title") ?? card.textContent).toBeDefined();
    expect(card.textContent).toContain("IEEE 3002.2");
    fireEvent.click(card);
    expect(sendSpy).toHaveBeenCalledTimes(1);
    expect(String(sendSpy.mock.calls[0][0])).toContain("IEEE 3002.2");
  });
});

// ─── Navbar ──────────────────────────────────────────────────────────────────

describe("r16-sonar: Navbar", () => {
  it("keeps the decorative center brand badge pointer-events-none so it never blocks toolbar clicks", () => {
    render(
      <MemoryRouter>
        <Navbar />
      </MemoryRouter>,
    );
    const badgeText = screen.getByText("AhmedETAP v2.1");
    const badgeWrapper = badgeText.closest(".pointer-events-none");
    expect(badgeWrapper).not.toBeNull();
    expect(badgeWrapper?.className).toContain("pointer-events-none");
    expect(badgeWrapper?.className).toContain("absolute");
  });

  it("language toggle flips document direction to RTL and sign-out clears tokens then navigates to /login", () => {
    localStorage.setItem("authToken", "tok-r16");
    render(
      <MemoryRouter>
        <Navbar />
      </MemoryRouter>,
    );

    // Language toggle (Globe tool button shows the target-language hint in LTR mode)
    const langButton = document.querySelector('button[title="التبديل للعربية"]');
    expect(langButton).not.toBeNull();
    fireEvent.click(langButton as Element);
    expect(document.documentElement.dir).toBe("rtl");

    // Sign out via the user menu
    fireEvent.click(screen.getByLabelText("User menu"));
    const signOut = screen.getByText("Sign Out").closest("button");
    expect(signOut).not.toBeNull();
    fireEvent.click(signOut as Element);
    expect(localStorage.getItem("authToken")).toBeNull();
    expect(navigateMock).toHaveBeenCalledWith("/login");
  });
});

// ─── QuickActionsBar ─────────────────────────────────────────────────────────

describe("r16-sonar: QuickActionsBar updated command payloads", () => {
  it("dispatches the load-flow quick action with the updated IEEE 3002.2 command", async () => {
    const sendSpy = vi.fn().mockResolvedValue(true);
    useChatStore.setState({ projectId: "proj_cairo_substation", sendMessage: sendSpy, streamStatus: "idle" });

    render(<QuickActionsBar />);
    await waitFor(() => {
      expect(screen.getByTestId("quick-action-load_flow")).toBeDefined();
    });

    const button = screen.getByTestId("quick-action-load_flow");
    expect(button.getAttribute("title")).toContain("IEEE 3002.2");
    fireEvent.click(button);
    await waitFor(() => expect(sendSpy).toHaveBeenCalledTimes(1));
    expect(String(sendSpy.mock.calls[0][0])).toContain("IEEE 3002.2");
  });
});

// ─── MessageInput ────────────────────────────────────────────────────────────

describe("r16-sonar: MessageInput voice controls", () => {
  it("mic button uses the MediaRecorder fallback branches when SpeechRecognition is unsupported, with local mic check banner", () => {
    Object.assign(voiceMock.state, {
      isSupported: false,
      isMediaRecorderSupported: true,
      isRecording: false,
    });

    const { rerender } = render(
      <MemoryRouter>
        <MessageInput onSend={vi.fn().mockResolvedValue(true)} />
      </MemoryRouter>,
    );

    // No live recognition support + MediaRecorder available → mic button starts listening fallback
    fireEvent.click(screen.getByTestId("voice-input-btn"));
    expect(voiceMock.fns.startListening).toHaveBeenCalledTimes(1);

    // While a local recording is active, the same button stops the recording…
    Object.assign(voiceMock.state, { isRecording: true });
    rerender(
      <MemoryRouter>
        <MessageInput onSend={vi.fn().mockResolvedValue(true)} />
      </MemoryRouter>,
    );

    const banner = screen.getByTestId("voice-fallback-banner");
    expect(banner.textContent).toContain("Local microphone check active");
    fireEvent.click(screen.getByTestId("voice-input-btn"));
    expect(voiceMock.fns.stopRecording).toHaveBeenCalledTimes(1);

    // …and the banner's own record button stops the local mic check (server ASR disabled)
    fireEvent.click(screen.getByTestId("voice-fallback-record-btn"));
    expect(voiceMock.fns.stopRecording).toHaveBeenCalledTimes(2);
    expect(voiceMock.fns.stopRecordingAndTranscribe).not.toHaveBeenCalled();
  });

  it("recognized voice commands fill the draft, and an emergency phrase opens the confirm dialog that activates the kill switch", async () => {
    const activateStopSpy = vi.fn().mockResolvedValue(true);
    useChatStore.setState({ activateEmergencyStop: activateStopSpy });

    render(
      <MemoryRouter>
        <MessageInput onSend={vi.fn().mockResolvedValue(true)} />
      </MemoryRouter>,
    );

    // Non-emergency command lands in the textarea draft
    act(() => {
      voiceMock.optsRef.current?.onCommand?.(
        { type: "LOAD_FLOW", commandText: "/flow", description: "Run Newton-Raphson Load Flow (IEEE 3002.2)" },
        "run load flow",
      );
    });
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.value).toBe("/flow ");

    // Emergency phrase (single press) must NOT auto-trigger: confirm dialog opens
    act(() => {
      voiceMock.optsRef.current?.onCommand?.(
        { type: "EMERGENCY_STOP", commandText: "EMERGENCY_STOP", description: "Trigger system-wide emergency stop" },
        "emergency stop",
      );
    });
    expect(screen.getByTestId("voice-emergency-confirm-dialog")).toBeDefined();
    expect(activateStopSpy).not.toHaveBeenCalled();

    // Explicit confirmation activates the kill switch and closes the dialog
    await act(async () => {
      fireEvent.click(screen.getByTestId("confirm-voice-emergency-stop"));
    });
    expect(activateStopSpy).toHaveBeenCalledWith("Voice emergency stop");
    expect(screen.queryByTestId("voice-emergency-confirm-dialog")).toBeNull();
  });

  it("repeating the emergency phrase within 10s bypasses confirmation and stops immediately", async () => {
    const activateStopSpy = vi.fn().mockResolvedValue(true);
    useChatStore.setState({ activateEmergencyStop: activateStopSpy });

    render(
      <MemoryRouter>
        <MessageInput onSend={vi.fn().mockResolvedValue(true)} />
      </MemoryRouter>,
    );

    act(() => {
      voiceMock.optsRef.current?.onCommand?.(
        { type: "EMERGENCY_STOP", commandText: "EMERGENCY_STOP", description: "Trigger system-wide emergency stop" },
        "emergency stop",
      );
      voiceMock.optsRef.current?.onCommand?.(
        { type: "EMERGENCY_STOP", commandText: "EMERGENCY_STOP", description: "Trigger system-wide emergency stop" },
        "emergency stop",
      );
    });

    expect(activateStopSpy).toHaveBeenCalledWith("Voice emergency stop");
    expect(screen.queryByTestId("voice-emergency-confirm-dialog")).toBeNull();
  });

  it("clears the voice transcript after a successful send", async () => {
    const onSend = vi.fn().mockResolvedValue(true);
    Object.assign(voiceMock.state, { transcript: "احسب سريان الحمل" });

    render(
      <MemoryRouter>
        <MessageInput onSend={onSend} />
      </MemoryRouter>,
    );

    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Check bus voltages" } });
    fireEvent.click(screen.getByTestId("send-message-btn"));

    await waitFor(() => expect(onSend).toHaveBeenCalledWith("Check bus voltages"));
    await waitFor(() => expect(voiceMock.fns.clearTranscript).toHaveBeenCalledTimes(1));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
  });
});

// ─── ParametersDrawer ────────────────────────────────────────────────────────

describe("r16-sonar: ParametersDrawer fetch fallback & save", () => {
  it("shows a retryable load-error alert with the Defaults badge, then recovers after retry succeeds", async () => {
    apiMock.request.mockRejectedValueOnce(new Error("param store offline"));
    apiMock.request.mockResolvedValue({ convergence_tolerance: 5e-6, max_iterations: 80, damping: 0.9 });

    render(<ParametersDrawer open onClose={() => undefined} />);

    const alert = await screen.findByTestId("parameters-fetch-error");
    expect(alert.textContent).toContain("param store offline");
    // Solver fell back to DEFAULTS (badge shown on both inputs)
    expect(screen.getAllByTestId("parameters-default-badge").length).toBe(2);

    fireEvent.click(screen.getByTestId("parameters-retry-btn"));

    await waitFor(() => expect(screen.queryByTestId("parameters-fetch-error")).toBeNull());
    expect(screen.queryByTestId("parameters-default-badge")).toBeNull();
    const drawer = screen.getByTestId("parameters-drawer");
    expect(drawer.textContent).toContain("5.0e-6");
    expect(drawer.textContent).toContain("80");
    expect(drawer.textContent).toContain("damping");
    expect(drawer.textContent).toContain("0.9");
  });

  it("saving parameters shows the applied confirmation alert", async () => {
    apiMock.request.mockResolvedValue({ convergence_tolerance: 1e-5, max_iterations: 50 });

    render(<ParametersDrawer open onClose={() => undefined} />);

    await waitFor(() => expect(apiMock.request).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("parameters-save-btn"));
    expect(await screen.findByTestId("parameters-saved-alert")).toBeDefined();
    expect(screen.getByTestId("parameters-saved-alert").textContent).toContain(
      "Parameters applied — subsequent study runs will use these values.",
    );
  });
});

// ─── ResultViewer ────────────────────────────────────────────────────────────

describe("r16-sonar: ResultViewer standards, tabs and export", () => {
  it("resolves the authoritative standard into the modal title (arc flash → educational)", () => {
    render(
      <MemoryRouter>
        <ResultViewer
          result={{
            ...BASE_RESULT,
            resultId: "res-af-1",
            tool: "arc_flash",
            summary: { study_type: "arc_flash", incident_energy_cal_cm2: 1.4, working_distance_mm: 455 },
          }}
          onClose={() => undefined}
        />,
      </MemoryRouter>,
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("ARC_FLASH");
    expect(dialog.textContent).toContain("Educational (Non-Compliant)");
    expect(dialog.textContent).toContain("Incident Energy");
    expect(dialog.textContent).toContain("1.4");
  });

  it("table and diff tabs render rows extracted from the payload summaries", () => {
    useChatStore.setState({
      projectId: "proj_r16",
      results: [
        BASE_RESULT,
        {
          resultId: "res-base-1",
          tool: "load_flow",
          loaded: true,
          summary: { study_type: "load_flow", min_voltage_pu: 0.95, total_load_mw: 40 },
        },
      ],
    });

    render(
      <MemoryRouter>
        <ResultViewer result={BASE_RESULT} onClose={() => undefined} />
      </MemoryRouter>,
    );

    // Table tab — VirtualTable renders extracted columns; jsdom has no layout so
    // virtualized rows are absent, but headers + row/column counts reflect the payload.
    fireEvent.click(screen.getByTestId("tab-table"));
    const tablePane = screen.getByTestId("result-viewer-tab-table");
    expect(tablePane.textContent).toContain("voltage_pu");
    expect(tablePane.textContent).toContain("1 rows · 2 columns");

    // Diff tab — baseline comparison against the other stored result
    fireEvent.click(screen.getByTestId("tab-diff"));
    const diffPane = screen.getByTestId("result-viewer-tab-diff");
    expect(diffPane.textContent).toContain("min voltage pu");
    expect(diffPane.textContent).toContain("0.95");
    expect(diffPane.textContent).toContain("+0.02");
    expect(diffPane.textContent).toContain("improved");
  });

  it("CSV export posts to the server endpoint and downloads via a blob URL", async () => {
    useChatStore.setState({ projectId: "proj_r16" });
    fetchMock.mockImplementation(async (input: unknown) => {
      const url = String(input);
      if (url.includes("/api/v1/export/")) {
        return { ok: true, blob: async () => new Blob(["csv-bytes"]), json: async () => ({}) };
      }
      return { ok: true, json: async () => ({}) };
    });

    render(
      <MemoryRouter>
        <ResultViewer result={BASE_RESULT} onClose={() => undefined} />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByTestId("export-format-csv"));
    fireEvent.click(screen.getByTestId("result-download"));

    await waitFor(() => {
      const exportCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes("/api/v1/export/proj_r16/csv"));
      expect(exportCalls.length).toBe(1);
    });
    expect(createObjectURLSpy).toHaveBeenCalled();
  });
});

// ─── CadStudio ───────────────────────────────────────────────────────────────

describe("r16-sonar: CadStudio direct SLD DXF export", () => {
  it("exports the parametric SLD via exportSldDxfDirect and renders the success card", async () => {
    apiMock.exportSldDxfDirect.mockResolvedValue({
      file_size: 51200,
      layers: ["IEEE-BUS", "IEEE-TX"],
      verification_stamp: "STAMP-OK",
      dxf_url: "/files/sld.dxf",
    });

    render(<CadStudioPage />);
    fireEvent.click(screen.getByTestId("export-sld-dxf-direct-btn"));

    await waitFor(() => expect(apiMock.exportSldDxfDirect).toHaveBeenCalledTimes(1));
    const payload = apiMock.exportSldDxfDirect.mock.calls[0][0] as {
      study_run_id: string;
      dxf_version: string;
      title_block: { project_name: string; client_name: string; study_run_id: string };
      buses: unknown[];
      transformers: unknown[];
    };
    expect(payload.study_run_id).toMatch(/^STUDY_LF_/);
    expect(payload.dxf_version).toBe("R2018");
    expect(payload.title_block.project_name).toBe("AhmedETAP 33/11kV Substation");
    expect(payload.title_block.client_name).toBe("National Grid Utility");
    expect(payload.buses).toHaveLength(2);
    expect(payload.transformers).toHaveLength(1);

    expect(await screen.findByText("CAD Drawing Successfully Generated")).toBeDefined();
    const pageText = document.body.textContent ?? "";
    expect(pageText).toContain("50.0 KB");
    expect(pageText).toContain("STAMP-OK");
  });

  it("surfaces the backend error message when the direct export fails", async () => {
    apiMock.exportSldDxfDirect.mockRejectedValue(new Error("DXF backend offline"));

    render(<CadStudioPage />);
    fireEvent.click(screen.getByTestId("export-sld-dxf-direct-btn"));

    expect(await screen.findByText("DXF backend offline")).toBeDefined();
    expect(screen.queryByText("CAD Drawing Successfully Generated")).toBeNull();
  });
});

// ─── DataExport ──────────────────────────────────────────────────────────────

describe("r16-sonar: DataExport format card export", () => {
  it("downloads the requested format through /api/v1/export and reuses blob URL helpers", async () => {
    fetchMock.mockImplementation(async (input: unknown) => {
      const url = String(input);
      if (url.includes("/api/v1/exports")) return { ok: true, json: async () => [] };
      if (url.includes("/api/v1/export/")) {
        return { ok: true, blob: async () => new Blob(["pdf-bytes"]), json: async () => ({}) };
      }
      return { ok: true, json: async () => [] };
    });

    render(<DataExport />);
    expect(await screen.findByText("No exports yet.")).toBeDefined();

    fireEvent.click(screen.getByRole("button", { name: "Export PDF" }));

    await waitFor(() => {
      const exportCalls = fetchMock.mock.calls.filter(([u]) =>
        String(u).includes("/api/v1/export/ieee-9bus-wscc/pdf"),
      );
      expect(exportCalls.length).toBe(1);
    });
    expect(createObjectURLSpy).toHaveBeenCalled();
  });
});

// ─── Login ───────────────────────────────────────────────────────────────────

describe("r16-sonar: Login noValidate & password autofill", () => {
  it("submits username-only credentials because the form is noValidate", async () => {
    authMock.login.mockResolvedValue(undefined);

    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );

    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "etap_engineer" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "sup3r-secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(authMock.login).toHaveBeenCalledWith("etap_engineer", "sup3r-secret"));
    await waitFor(() => expect(navigateMock).toHaveBeenCalledWith("/dashboard", { replace: true }));
  });

  it("flips the password input autoComplete attribute when visibility is toggled", () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    );

    const password = screen.getByLabelText("Password") as HTMLInputElement;
    expect(password.getAttribute("autocomplete")).toBe("current-password");
    expect(password.type).toBe("password");

    fireEvent.click(screen.getByLabelText("Show password"));
    expect(password.type).toBe("text");
    expect(password.getAttribute("autocomplete")).toBe("off");
  });
});

// ─── ChatWorkspace ───────────────────────────────────────────────────────────

describe("r16-sonar: ChatWorkspace drawers & header controls", () => {
  it("header bell opens the approvals slide-over drawer (portal) with drawer-prefixed cards, then closes", () => {
    useChatStore.setState({ approvals: [TEST_APPROVAL] });

    render(
      <MemoryRouter>
        <ChatWorkspace />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByTestId("approvals-header-badge"));

    const drawer = screen.getByTestId("mobile-feed-drawer");
    expect(drawer.getAttribute("role")).toBe("dialog");
    expect(drawer.getAttribute("aria-modal")).toBe("true");
    // SessionFeed renders cards prefixed with "drawer-" so the drawer copies
    // never collide with the inline card test ids.
    expect(screen.getByTestId("drawer-approval-card-pa-r16-1")).toBeDefined();

    fireEvent.click(screen.getByTestId("mobile-feed-drawer-close"));
    expect(screen.queryByTestId("mobile-feed-drawer")).toBeNull();
  });

  it("more menu opens from the header, closes on Escape, and the context strip toggle flips state", () => {
    render(
      <MemoryRouter>
        <ChatWorkspace />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByTestId("header-more-menu-btn"));
    const panel = screen.getByTestId("header-more-menu-panel");
    expect(panel.getAttribute("role")).toBe("menu");
    expect(screen.getByTestId("new-session-btn")).toBeDefined();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("header-more-menu-panel")).toBeNull();

    const contextToggle = screen.getByTestId("toggle-context-strip-btn");
    expect(contextToggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(contextToggle);
    expect(contextToggle.getAttribute("aria-expanded")).toBe("false");
  });
});
