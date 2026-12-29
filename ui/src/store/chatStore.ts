/**
 * chatStore — Chat Workspace state (P6). Frontend state ONLY.
 *
 * Backend contracts:
 *  - chat stream     : POST /api/v1/chat/stream (llm-chat.streamFromServerChat)
 *  - session stream  : POST /api/v1/ws-ticket → WS /ws/sessions/{id}?ticket=...
 *                      events: session_init, token, action_proposed, approval_result,
 *                      job_progress, result_ready, decision_request (seq dedupe on replay)
 *  - approvals       : GET /api/v1/approvals/pending?session_id=...
 *                      POST /api/v1/approvals/{id}/resolve ({ decision })
 *                      PUT /api/v1/session/auto-approve ({ session_id, enabled })
 *  - results         : GET /api/v1/results/{resultId}
 *  - kill switch     : GET /admin/cua/kill-switch, POST /admin/cua/kill-switch/activate ({ reason })
 */
import { type StoreApi, create } from "zustand";
import { request } from "../lib/api";
import { API_BASE_URL } from "../lib/api-config";
import {
  CHAT_STREAM_TIMEOUT_MS,
  getChatSessionId,
  streamFromServerChat,
  applyNumericRelease,
} from "../lib/llm-chat";
import {
  type TokenBudgetState,
  calculateTokenBudgetState,
  estimateMessagesTokens,
  loadSessionTokenUsage,
  saveSessionTokenUsage,
  pruneMessagesForBudget,
} from "../lib/token-governance";
import { generateId } from "../utils/helpers";

export type ChatStreamStatus = "idle" | "connecting" | "streaming" | "completed" | "error";
export type WsConnectionStatus =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "disconnected"
  | "completed"
  | "failed";

export interface ChatMessage {
  readonly id: string;
  readonly role: "user" | "assistant";
  readonly content: string;
  readonly status: "complete" | "streaming" | "error";
  readonly error?: string;
  readonly createdAt: number;
  readonly assertionPassed?: boolean;
  readonly assertionSummary?: Record<string, unknown> | string;
  /** C5: the platform withheld ≥1 numeric value (no traceable source) or the verifier failed. */
  readonly answerUnvalidated?: boolean;
  readonly unvalidatedReason?: string;
  readonly verification?: Record<string, unknown>;
  /** H5: truncation / refusal notice from the server. */
  readonly notice?: string;
  /** M2: model + prompt version that produced this answer. */
  readonly model?: string;
  readonly promptVersion?: string;
  /** H6: real citations of the retrieved passages (chapter/page or file/line). */
  readonly citations?: Record<string, unknown>[];
  readonly retrievalStatus?: string;
}

/** Event types published on the SessionStream hub (P3 wire contract). */
export type SessionEventType =
  | "session_init"
  | "token"
  | "action_proposed"
  | "approval_result"
  | "job_progress"
  | "result_ready"
  | "decision_request"
  | "token_usage";

export interface SessionEvent<TPayload = Record<string, unknown>> {
  readonly seq: number;
  readonly type: SessionEventType;
  readonly session_id: string;
  readonly ts: string;
  readonly payload: TPayload;
}

/** Pending action returned by the Approval Gateway. */
export interface PendingApproval {
  readonly id: string;
  readonly session_id: string;
  readonly tool: string;
  readonly args_hash?: string | null;
  readonly risk_class: string;
  readonly status: string;
  readonly expires_at?: string | null;
  readonly created_at?: string | null;
  readonly requested_by_user_id?: string | null;
  readonly requested_by_role?: string | null;
  // transient UI state — not part of the wire contract
  readonly resolving?: "approve" | "reject";
  readonly error?: string | null;
}

export interface ActivityProgress {
  readonly execution_id?: string;
  readonly phase: string;
  readonly pct: number;
  readonly message?: string;
  readonly agent_key?: string;
  readonly tool?: string;
  readonly ts?: string;
  readonly trace?: string[];
  readonly started_at?: number;
  readonly tools_count?: number;
  readonly messages_count?: number;
}

/** A `result_ready` event optionally enriched with the ResultStore payload. */
export interface ResultEntry {
  readonly resultId: string;
  readonly execution_id?: string;
  readonly tool?: string;
  readonly plan_id?: string;
  readonly project_id?: string;
  readonly ts?: string;
  readonly version?: number | string;
  readonly summary?: Record<string, unknown> | null;
  readonly loading?: boolean;
  readonly loaded?: boolean;
  readonly error?: string | null;
}

export interface ProposedActionEntry {
  readonly seq: number;
  readonly ts: string;
  readonly payload: Record<string, unknown>;
}

export interface ApprovalResultEntry {
  readonly seq: number;
  readonly ts: string;
  readonly tool?: string;
  readonly decision: string;
  readonly reason?: string;
}

export interface DecisionEntry {
  readonly seq: number;
  readonly ts: string;
  readonly payload: Record<string, unknown>;
}

// ─── Module-level mutable refs (store internals — never exposed) ─────────────
const WS_TOKEN_MARKER = "ws_token_";
const MAX_LIST_ITEMS = 50;
const RECONNECT_MAX_ATTEMPTS = 5;

let activeWs: WebSocket | null = null;
let wsClosedByUser = false;
let reconnectAttempt = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let activeChatAbort: AbortController | null = null;
const resolvingApprovalIds = new Set<string>();

function wsBaseUrl(): string {
  if (!API_BASE_URL) {
    if (typeof window === "undefined") return "";
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${ protocol }//${ window.location.host }`;
  }
  return API_BASE_URL.replace(/^http/, "ws");
}

function toErrorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

function initialAutoApprove(): { enabled: boolean; loading: boolean; error: string | null } {
  return { enabled: false, loading: false, error: null };
}

function initialEmergencyStop(): {
  active: boolean;
  activating: boolean;
  scope?: "session" | "global" | null;
  lastResult: "success" | "error" | null;
  error: string | null;
} {
  return { active: false, activating: false, scope: null, lastResult: null, error: null };
}

function setupWebSocketHandlers(
  socket: WebSocket,
  get: StoreGet,
  set: StoreSet,
): void {
  socket.addEventListener("open", () => {
    reconnectAttempt = 0;
    set({ wsStatus: "connected", wsError: null, reconnectAttempts: 0 });
  });
  socket.addEventListener("message", (event) => {
    try {
      get().handleSessionEvent(JSON.parse(String(event.data)));
    } catch {
      // Non-JSON frames (heartbeats/pings) are ignored — never crash.
    }
  });
  socket.addEventListener("error", () => {
    set({ wsStatus: "failed", wsError: "Session stream connection failed" });
  });
  socket.addEventListener("close", () => {
    if (wsClosedByUser || get().wsStatus === "disconnected") {
      set({ wsStatus: "disconnected" });
      return;
    }
    set({ wsStatus: "reconnecting", wsError: "Session stream disconnected — reconnecting" });
    scheduleReconnect(get);
  });
}

// @@CHUNK_STORE_CONTINUE@@

export interface ChatWorkspaceState {
  sessionId: string;
  projectId: string | null;
  activeRevision: string | null;
  activeView: "scada" | "gis" | "grid" | null;
  messages: ChatMessage[];
  streamStatus: ChatStreamStatus;
  lastAssistantId: string | null;
  wsStatus: WsConnectionStatus;
  lastSeq: number;
  reconnectAttempts: number;
  wsError: string | null;
  activity: ActivityProgress[];
  proposedActions: ProposedActionEntry[];
  approvalResults: ApprovalResultEntry[];
  approvals: PendingApproval[];
  results: ResultEntry[];
  decisions: DecisionEntry[];
  workflowRunId: string | null;
  workflowSteps: Array<{
    step_id: string;
    action: string;
    status: string;
    requires_approval?: boolean;
    pending_action_id?: string;
  }>;
  selectedResultId: string | null;
  approvalsError: string | null;
  autoApprove: { enabled: boolean; loading: boolean; error: string | null };
  emergencyStop: {
    active: boolean;
    activating: boolean;
    scope?: "session" | "global" | null;
    lastResult: "success" | "error" | null;
    error: string | null;
  };
  setProjectId: (projectId: string | null) => void;
  setActiveRevision: (activeRevision: string | null) => void;
  setActiveView: (activeView: "scada" | "gis" | "grid" | null) => void;
  connectSession: () => void;
  disconnectSession: () => void;
  handleSessionEvent: (frame: unknown) => void;
  setWsStatus: (status: WsConnectionStatus, error?: string | null) => void;
  sendMessage: (text: string) => Promise<boolean>;
  setStreamStatus: (status: ChatStreamStatus) => void;
  restoreWorkflowRun: () => Promise<void>;
  refreshApprovals: () => Promise<void>;
  resolveApproval: (
    approvalId: string,
    decision: "approve" | "reject",
    extra?: Record<string, unknown>,
  ) => Promise<boolean>;
  setAutoApprove: (enabled: boolean) => Promise<boolean>;
  activateEmergencyStop: (reason?: string) => Promise<boolean>;
  checkEmergencyStop: () => Promise<void>;
  loadResult: (resultId: string) => Promise<void>;
  selectResult: (resultId: string | null) => void;
  addResult: (entry: ResultEntry) => void;
  addProposedAction: (payload: Record<string, unknown>) => void;
  proposeImportApproval: (preview: {
    preview_id: string;
    filename: string;
    records_count?: number;
    buses_count?: number;
    branches_count?: number;
    format?: string;
  }) => Promise<PendingApproval | null>;
  executeImport: (previewId: string, approvalId: string) => Promise<string | null>;
  clearSessionData: () => void;
  abortStream: () => void;
  exportSessionMarkdown: () => string;
  startNewSession: () => void;
  tokenBudget: TokenBudgetState;
  updateTokenBudget: (usage: Partial<TokenBudgetState>) => void;
}

export function _resetWsStateForTesting(): void {
  reconnectAttempt = 0;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (activeWs) {
    try {
      activeWs.close();
    } catch {
      // ignore
    }
    activeWs = null;
  }
  wsClosedByUser = false;
}

const scheduleReconnect = (get: () => ChatWorkspaceState) => {
  if (wsClosedByUser) return;
  if (reconnectAttempt >= RECONNECT_MAX_ATTEMPTS) {
    // Launch-audit R16 (cosmetic fix): exhausting retries is the EXPECTED
    // outcome on single-replica deployments (HF Spaces runs one uvicorn
    // worker with an in-memory session backend — there is no cross-replica
    // WS hub to attach to). The previous state kept the badge in an
    // alarming red "Stream Failed" / "reconnect attempts exhausted" state
    // forever. Settle into the calm neutral "disconnected" status instead:
    // SSE chat streaming still works, and a reconnect attempt is made the
    // next time the user actually opens the session drawer.
    useChatStore.setState({
      wsStatus: "disconnected",
      wsError: null,
      reconnectAttempts: reconnectAttempt,
    });
    return;
  }
  reconnectAttempt += 1;
  useChatStore.setState({
    wsStatus: "reconnecting",
    reconnectAttempts: reconnectAttempt,
  });
  const delay = Math.min(1000 * 2 ** reconnectAttempt, 15000);
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    get().connectSession();
  }, delay);
};

type StoreSet = StoreApi<ChatWorkspaceState>["setState"];
type StoreGet = StoreApi<ChatWorkspaceState>["getState"];

function handleTokenEvent(payload: Record<string, unknown>, get: StoreGet, set: StoreSet): void {
  const text = typeof payload.text === "string" ? payload.text : "";
  if (!text) return;
  const { messages, lastAssistantId } = get();
  if (lastAssistantId) {
    set({
      messages: messages.map((m) => {
        if (m.id !== lastAssistantId) return m;
        // Avoid duplicate token insertion if parallel SSE stream already produced this chunk
        if (m.content.endsWith(text) && text.length > 2) return m;
        return { ...m, content: m.content + text, status: "streaming" };
      }),
    });
  } else {
    const newId = `${ WS_TOKEN_MARKER }${ generateId() }`;
    const newMsg: ChatMessage = {
      id: newId,
      role: "assistant",
      content: text,
      status: "streaming",
      createdAt: Date.now(),
    };
    set({ messages: [...messages, newMsg], lastAssistantId: newId });
  }
}

function extractResultId(payload: Record<string, unknown>): string | undefined {
  const candidates = [
    payload.result_id,
    payload.resultId,
    payload.execution_id,
    payload.executionId,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) {
      return candidate.trim();
    }
  }
  return undefined;
}

function handleResultReadyEvent(
  payload: Record<string, unknown>,
  ts: string,
  get: StoreGet,
  set: StoreSet,
): void {
  const resultId = extractResultId(payload);
  if (!resultId) return;

  const current = get().results;
  if (current.some((r) => r.resultId === resultId)) return;

  const entry: ResultEntry = {
    resultId,
    execution_id: typeof payload.execution_id === "string" ? payload.execution_id : undefined,
    tool: typeof payload.tool === "string" ? payload.tool : undefined,
    plan_id: typeof payload.plan_id === "string" ? payload.plan_id : undefined,
    ts,
    summary: (payload.summary as Record<string, unknown>) ?? null,
    loading: true,
    loaded: false,
    error: null,
  };
  set({
    results: [entry, ...current].slice(0, MAX_LIST_ITEMS),
  });
  void get().loadResult(resultId);
}

function sanitizeTrace(line: string): string {
  if (!line || typeof line !== "string") return "";
  return line
    .replace(/[A-Za-z]:\\[^:\n\r\t]+(?=[^a-zA-Z0-9_-]|$)/g, "[local_path]")
    .replace(/\/(?:home|Users|var|tmp|etc)\/[^\s:]+/g, "[system_path]")
    .replace(/(?:bearer\s+|token\s+|pat_|sk-|api[_-]?key[:=]\s*)[a-zA-Z0-9_\-\.]{8,}/gi, "[redacted_credential]");
}

function handleJobProgressEvent(
  payload: Record<string, unknown>,
  ts: string,
  get: StoreGet,
  set: StoreSet,
): void {
  const execId = typeof payload.execution_id === "string" ? payload.execution_id : undefined;
  const currentActivity = get().activity;
  const existing = execId ? currentActivity.find((a) => a.execution_id === execId) : undefined;

  const rawTrace = Array.isArray(payload.trace)
    ? (payload.trace as string[])
    : typeof payload.message === "string"
      ? [payload.message]
      : [];
  const sanitizedTrace = rawTrace.map(sanitizeTrace);
  const mergedTrace = existing?.trace
    ? Array.from(new Set([...existing.trace, ...sanitizedTrace]))
    : sanitizedTrace;

  const progress: ActivityProgress = {
    execution_id: execId,
    phase: typeof payload.phase === "string" ? payload.phase : (existing?.phase ?? "running"),
    pct: typeof payload.pct === "number" ? payload.pct : (existing?.pct ?? 0),
    message: typeof payload.message === "string" ? sanitizeTrace(payload.message) : existing?.message,
    agent_key: typeof payload.agent_key === "string" ? payload.agent_key : existing?.agent_key,
    tool: typeof payload.tool === "string" ? payload.tool : existing?.tool,
    ts,
    started_at: existing?.started_at ?? Date.now(),
    trace: mergedTrace.length > 0 ? mergedTrace : undefined,
    tools_count: typeof payload.tools_count === "number" ? payload.tools_count : existing?.tools_count,
    messages_count: typeof payload.messages_count === "number" ? payload.messages_count : existing?.messages_count,
  };

  const filtered = execId ? currentActivity.filter((a) => a.execution_id !== execId) : currentActivity;
  set({ activity: [progress, ...filtered].slice(0, MAX_LIST_ITEMS) });
}

function handleActionProposedEvent(
  seq: number,
  ts: string,
  payload: Record<string, unknown>,
  get: StoreGet,
  set: StoreSet,
): void {
  const entry: ProposedActionEntry = { seq, ts, payload };
  const rawHint = (payload.ui_hint ?? {}) as Record<string, unknown>;
  const openHint = typeof rawHint.open === "string" ? rawHint.open.toLowerCase() : null;
  if (openHint === "scada" || openHint === "gis" || openHint === "grid") {
    set({ activeView: openHint });
  }
  set({ proposedActions: [entry, ...get().proposedActions].slice(0, MAX_LIST_ITEMS) });
}

function handleApprovalResultEvent(
  seq: number,
  ts: string,
  payload: Record<string, unknown>,
  get: StoreGet,
  set: StoreSet,
): void {
  const approvalId = (payload.approval_id || payload.id) as string | undefined;
  const entry: ApprovalResultEntry = {
    seq,
    ts,
    tool: typeof payload.tool === "string" ? payload.tool : undefined,
    decision: typeof payload.decision === "string" ? payload.decision : "unknown",
    reason: typeof payload.reason === "string" ? payload.reason : undefined,
  };
  const currentApprovals = get().approvals;
  const updatedApprovals = approvalId
    ? currentApprovals.filter((a) => a.id !== approvalId)
    : currentApprovals;
  set({
    approvals: updatedApprovals,
    approvalResults: [entry, ...get().approvalResults].slice(0, MAX_LIST_ITEMS),
  });
}

function handleDecisionRequestEvent(
  seq: number,
  ts: string,
  payload: Record<string, unknown>,
  get: StoreGet,
  set: StoreSet,
): void {
  const entry: DecisionEntry = { seq, ts, payload };
  set({ decisions: [entry, ...get().decisions].slice(0, MAX_LIST_ITEMS) });
}

function handleTokenUsageEvent(
  payload: Record<string, unknown>,
  get: StoreGet,
  set: StoreSet,
): void {
  const totalUsed = typeof payload.total_used === "number" ? payload.total_used : undefined;
  const budget = typeof payload.budget === "number" ? payload.budget : undefined;
  if (totalUsed !== undefined) {
    saveSessionTokenUsage(get().sessionId, totalUsed);
    set({
      tokenBudget: calculateTokenBudgetState(totalUsed, budget || get().tokenBudget.totalBudget),
    });
  }
}

const sessionEventHandlers: Record<
  string,
  (evt: Partial<SessionEvent>, ts: string, payload: Record<string, unknown>, get: StoreGet, set: StoreSet) => void
> = {
  token: (_evt, _ts, payload, get, set) => handleTokenEvent(payload, get, set),
  result_ready: (_evt, ts, payload, get, set) => handleResultReadyEvent(payload, ts, get, set),
  job_progress: (_evt, ts, payload, get, set) => handleJobProgressEvent(payload, ts, get, set),
  action_proposed: (evt, ts, payload, get, set) => handleActionProposedEvent(evt.seq!, ts, payload, get, set),
  approval_result: (evt, ts, payload, get, set) => handleApprovalResultEvent(evt.seq!, ts, payload, get, set),
  decision_request: (evt, ts, payload, get, set) => handleDecisionRequestEvent(evt.seq!, ts, payload, get, set),
  token_usage: (_evt, _ts, payload, get, set) => handleTokenUsageEvent(payload, get, set),
};

function appendStreamDelta(acc: string, get: StoreGet, set: StoreSet): void {
  const { messages } = get();
  const last = messages.at(-1);
  if (last?.role === "assistant" && last?.id?.startsWith(WS_TOKEN_MARKER)) {
    const nextMessages = messages.map((m) =>
      m.id === last.id ? { ...m, content: acc, status: "streaming" as const } : m,
    );
    const liveTokens = Math.max(get().tokenBudget.tokensUsed, estimateMessagesTokens(nextMessages));
    set({
      messages: nextMessages,
      streamStatus: "streaming",
      tokenBudget: calculateTokenBudgetState(liveTokens, get().tokenBudget.totalBudget),
    });
  } else {
    const assistantMessage: ChatMessage = {
      id: `${ WS_TOKEN_MARKER }${ generateId() }`,
      role: "assistant",
      content: acc,
      status: "streaming",
      createdAt: Date.now(),
    };
    const nextMessages = [...messages, assistantMessage];
    const liveTokens = Math.max(get().tokenBudget.tokensUsed, estimateMessagesTokens(nextMessages));
    set({
      messages: nextMessages,
      streamStatus: "streaming",
      lastAssistantId: assistantMessage.id,
      tokenBudget: calculateTokenBudgetState(liveTokens, get().tokenBudget.totalBudget),
    });
  }
}

interface StreamDoneMeta {
  assertionPassed?: boolean;
  assertionSummary?: Record<string, unknown> | string;
  tokensUsed?: number;
  numericRelease?: Record<string, { text?: string }>;
  answerUnvalidated?: boolean;
  unvalidatedReason?: string;
  verification?: Record<string, unknown>;
  notice?: string;
  model?: string;
  promptVersion?: string;
  citations?: Record<string, unknown>[];
  retrievalStatus?: string;
}

function finalizeAssistantMessage(
  msg: ChatMessage,
  acc: string,
  doneMeta?: StreamDoneMeta,
): ChatMessage {
  const assertionFields =
    typeof doneMeta?.assertionPassed === "boolean"
      ? {
          assertionPassed: doneMeta.assertionPassed,
          assertionSummary: doneMeta.assertionSummary,
        }
      : {};
  const trustFields: { -readonly [K in keyof ChatMessage]?: ChatMessage[K] } = {};
  if (typeof doneMeta?.answerUnvalidated === "boolean") {
    trustFields.answerUnvalidated = doneMeta.answerUnvalidated;
    if (doneMeta.unvalidatedReason) trustFields.unvalidatedReason = doneMeta.unvalidatedReason;
  }
  if (doneMeta?.verification && typeof doneMeta.verification === "object") {
    trustFields.verification = doneMeta.verification;
  }
  if (typeof doneMeta?.notice === "string" && doneMeta.notice) trustFields.notice = doneMeta.notice;
  if (typeof doneMeta?.model === "string" && doneMeta.model) trustFields.model = doneMeta.model;
  if (typeof doneMeta?.promptVersion === "string" && doneMeta.promptVersion) {
    trustFields.promptVersion = doneMeta.promptVersion;
  }
  if (Array.isArray(doneMeta?.citations) && doneMeta.citations.length > 0) {
    trustFields.citations = doneMeta.citations;
  }
  if (typeof doneMeta?.retrievalStatus === "string" && doneMeta.retrievalStatus) {
    trustFields.retrievalStatus = doneMeta.retrievalStatus;
  }
  return {
    ...msg,
    status: "complete" as const,
    content: acc || msg.content,
    ...assertionFields,
    ...trustFields,
  };
}

function finalizeStreamCompletion(
  acc: string,
  get: StoreGet,
  set: StoreSet,
  doneMeta?: StreamDoneMeta,
): void {
  // C5: swap the positional hold-back markers for the values the server verified.
  const released = applyNumericRelease(acc, doneMeta?.numericRelease);
  acc = released.text;
  const { messages: afterStream } = get();
  const last = afterStream.at(-1);
  const isStreamingLast = last?.role === "assistant" && last?.id?.startsWith(WS_TOKEN_MARKER);
  const nextMessages = isStreamingLast
    ? afterStream.map((m) => (m.id === last.id ? finalizeAssistantMessage(m, acc, doneMeta) : m))
    : afterStream;
  const authoritativeTokens =
    typeof doneMeta?.tokensUsed === "number" && Number.isFinite(doneMeta.tokensUsed)
      ? Math.max(get().tokenBudget.tokensUsed, doneMeta.tokensUsed)
      : Math.max(get().tokenBudget.tokensUsed, estimateMessagesTokens(nextMessages));
  saveSessionTokenUsage(get().sessionId, authoritativeTokens);
  set({
    messages: nextMessages,
    streamStatus: "completed",
    tokenBudget: calculateTokenBudgetState(authoritativeTokens, get().tokenBudget.totalBudget),
  });
}

function handleStreamError(
  err: unknown,
  controller: AbortController,
  get: StoreGet,
  set: StoreSet,
): void {
  const isTimeout =
    controller.signal.aborted &&
    ((err instanceof Error && err.message.includes("15s")) ||
      (err instanceof Error && err.message.includes("timed out")));
  const message = isTimeout
    ? "Chat stream timed out after 15s. Please retry."
    : toErrorMessage(err, "Chat stream failed");
  const { messages: errMsgs } = get();
  const last = errMsgs.at(-1);
  if (
    last?.role === "assistant" &&
    last?.id?.startsWith(WS_TOKEN_MARKER) &&
    last?.status === "streaming"
  ) {
    set({
      messages: errMsgs.map((m) =>
        m.id === last.id
          ? { ...m, status: "error", error: message, content: applyNumericRelease(m.content, null).text }
          : m,
      ),
      streamStatus: "error",
    });
  } else {
    set({
      messages: [
        ...errMsgs,
        {
          id: generateId(),
          role: "assistant",
          content: message,
          status: "error",
          error: message,
          createdAt: Date.now(),
        },
      ],
      streamStatus: "error",
    });
  }
}

function resolvePendingApprovalsList(res: {
  data?: PendingApproval[];
  items?: PendingApproval[];
}): PendingApproval[] {
  if (Array.isArray(res?.data)) return res.data;
  if (Array.isArray(res?.items)) return res.items;
  if (Array.isArray(res)) return res;
  return [];
}

function loadSavedMessages(sessionId: string): ChatMessage[] {
  if (typeof localStorage === "undefined") return [];
  try {
    const raw = localStorage.getItem(`etap_chat_history_${ sessionId }`);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    }
  } catch {
    /* ignore */
  }
  return [];
}

export const useChatStore = create<ChatWorkspaceState>()((set, get) => ({
  sessionId: getChatSessionId(),
  projectId:
    typeof localStorage !== "undefined"
      ? localStorage.getItem("etap_last_project_id") || null
      : null,
  activeRevision: null,
  activeView: null,
  messages: loadSavedMessages(getChatSessionId()),
  streamStatus: "idle",
  lastAssistantId: null,
  wsStatus: "disconnected",
  lastSeq: 0,
  reconnectAttempts: 0,
  wsError: null,
  activity: [],
  proposedActions: [],
  approvalResults: [],
  approvals: [],
  results: [],
  decisions: [],
  workflowRunId: null,
  workflowSteps: [],
  selectedResultId: null,
  approvalsError: null,
  autoApprove: initialAutoApprove(),
  emergencyStop: initialEmergencyStop(),
  tokenBudget: calculateTokenBudgetState(loadSessionTokenUsage(getChatSessionId())),

  updateTokenBudget: (usage) => {
    set({
      tokenBudget: { ...get().tokenBudget, ...usage },
    });
  },

  setProjectId: (projectId) => {
    if (typeof localStorage !== "undefined") {
      if (projectId) localStorage.setItem("etap_last_project_id", projectId);
      else localStorage.removeItem("etap_last_project_id");
    }
    set({ projectId });
  },

  setActiveRevision: (activeRevision) => set({ activeRevision }),

  setActiveView: (activeView) => set({ activeView }),

  setStreamStatus: (status) => set({ streamStatus: status }),

  setWsStatus: (status, error = null) => {
    set({ wsStatus: status, wsError: error });
  },

  connectSession: () => {
    void get().restoreWorkflowRun();
    const { wsStatus } = get();
    if (wsStatus === "connected" || wsStatus === "connecting") return;
    if (typeof WebSocket === "undefined") {
      set({ wsStatus: "failed", wsError: "WebSocket is not available in this environment" });
      return;
    }
    set({ wsStatus: "connecting", wsError: null });
    void (async () => {
      try {
        const res = await request<{ ticket: string; expires_at?: string; ttl_seconds?: number }>(
          "/api/v1/ws-ticket",
          { method: "POST", body: JSON.stringify({ session_id: get().sessionId }) },
        );
        if (!res?.ticket) throw new Error("No session stream ticket returned");
        const resume = get().lastSeq > 0 ? `&after_seq=${ get().lastSeq }` : "";
        const url = `${ wsBaseUrl() }/ws/sessions/${ encodeURIComponent(get().sessionId) }?ticket=${ encodeURIComponent(
          res.ticket,
        ) }${ resume }`;
        const socket = new WebSocket(url);
        activeWs = socket;
        wsClosedByUser = false;
        setupWebSocketHandlers(socket, get, set);
      } catch (err) {
        set({ wsStatus: "failed", wsError: toErrorMessage(err, "Failed to open session stream") });
      }
    })();
  },

  disconnectSession: () => {
    wsClosedByUser = true;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (activeWs) {
      try {
        activeWs.close();
      } catch {
        // ignore close error
      }
      activeWs = null;
    }
    set({ wsStatus: "disconnected", wsError: null });
  },

  handleSessionEvent: (frame) => {
    if (!frame || typeof frame !== "object") return;
    const evt = frame as Partial<SessionEvent>;
    if (typeof evt.seq !== "number" || typeof evt.type !== "string") return;
    if (typeof evt.session_id === "string" && evt.session_id !== get().sessionId) return;

    if (evt.seq <= get().lastSeq) return;
    set({ lastSeq: evt.seq });

    const ts = typeof evt.ts === "string" ? evt.ts : new Date().toISOString();
    const payload = (evt.payload ?? {}) as Record<string, unknown>;

    const handler = sessionEventHandlers[evt.type];
    if (handler) {
      handler(evt, ts, payload, get, set);
    }
  },

  sendMessage: async (text) => {
    const trimmed = (text ?? "").trim();
    if (!trimmed) return false;

    // Fail-Closed: halt message sending when emergency stop is active
    if (get().emergencyStop.active) {
      const blockedMsg: ChatMessage = {
        id: generateId(),
        role: "assistant",
        content: "Emergency stop is active. Chat actions and execution are halted.",
        status: "error",
        error: "EMERGENCY_STOP_ACTIVE",
        createdAt: Date.now(),
      };
      set({ messages: [...get().messages, blockedMsg], streamStatus: "error" });
      return false;
    }

    if (activeChatAbort) {
      try {
        activeChatAbort.abort();
      } catch {
        /* ignore */
      }
    }
    const controller = new AbortController();
    activeChatAbort = controller;

    const userMessage: ChatMessage = {
      id: generateId(),
      role: "user",
      content: trimmed,
      status: "complete",
      createdAt: Date.now(),
    };
    set({
      messages: [...get().messages, userMessage],
      streamStatus: "connecting",
    });

    let timedOut = false;
    let streamTimeoutTimer: ReturnType<typeof setTimeout> | null = null;
    const armStreamTimeout = () => {
      if (streamTimeoutTimer !== null) clearTimeout(streamTimeoutTimer);
      streamTimeoutTimer = setTimeout(() => {
        timedOut = true;
        try {
          controller.abort(new Error("Chat stream timed out after 15s"));
        } catch {
          controller.abort();
        }
      }, CHAT_STREAM_TIMEOUT_MS);
    };

    try {
      const rawHistory = get()
        .messages.filter((m) => m.status !== "error")
        .map((m) => ({ role: m.role, content: m.content }));
      const history = pruneMessagesForBudget(rawHistory);

      armStreamTimeout();
      let acc = "";
      const doneMeta: StreamDoneMeta = {};
      for await (const delta of streamFromServerChat(history, {
        signal: controller.signal,
        projectId: get().projectId,
        activeRevision: get().activeRevision,
        onRevisionUpdate: (rev) => {
          get().setActiveRevision(rev);
        },
        onStreamDone: (donePayload) => {
          if (typeof donePayload.answer_unvalidated === "boolean") {
            doneMeta.answerUnvalidated = donePayload.answer_unvalidated;
          }
          if (typeof donePayload.unvalidated_reason === "string") {
            doneMeta.unvalidatedReason = donePayload.unvalidated_reason;
          }
          if (donePayload.verification && typeof donePayload.verification === "object") {
            doneMeta.verification = donePayload.verification as Record<string, unknown>;
          }
          if (typeof donePayload.numeric_release === "object" && donePayload.numeric_release !== null) {
            doneMeta.numericRelease = donePayload.numeric_release as Record<string, { text?: string }>;
          }
          if (typeof donePayload.notice === "string") doneMeta.notice = donePayload.notice;
          if (typeof donePayload.model === "string") doneMeta.model = donePayload.model;
          if (Array.isArray(donePayload.citations)) {
            doneMeta.citations = donePayload.citations as Record<string, unknown>[];
          }
          const retrieval = donePayload.retrieval as { status?: unknown } | undefined;
          if (retrieval && typeof retrieval.status === "string") {
            doneMeta.retrievalStatus = retrieval.status;
          }
          if (typeof donePayload.prompt_version === "string") {
            doneMeta.promptVersion = donePayload.prompt_version;
          }
          if (typeof donePayload.assertion_passed === "boolean") {
            doneMeta.assertionPassed = donePayload.assertion_passed;
          }
          if (
            donePayload.assertion_summary &&
            (typeof donePayload.assertion_summary === "object" ||
              typeof donePayload.assertion_summary === "string")
          ) {
            doneMeta.assertionSummary = donePayload.assertion_summary as
              | Record<string, unknown>
              | string;
          }
          const nestedUsage = donePayload.token_usage as { total_used?: unknown } | undefined;
          const serverTotal =
            typeof donePayload.tokens_used === "number"
              ? donePayload.tokens_used
              : typeof donePayload.total_used === "number"
                ? donePayload.total_used
                : typeof nestedUsage?.total_used === "number"
                  ? nestedUsage.total_used
                  : undefined;
          if (serverTotal !== undefined) {
            doneMeta.tokensUsed = serverTotal;
          }
        },
        onWorkflowStep: (step) => {
          const stepId = String(step.step_id ?? "");
          const action = String(step.action ?? "");
          const status = String(step.status ?? "READY");
          const runId = typeof step.run_id === "string" ? step.run_id : get().workflowRunId;
          const pendingActionId =
            typeof step.pending_action_id === "string" ? step.pending_action_id : undefined;
          const existing = get().workflowSteps.filter((s) => s.step_id !== stepId);
          set({
            workflowRunId: runId,
            workflowSteps: [
              ...existing,
              {
                step_id: stepId,
                action,
                status,
                requires_approval: Boolean(step.requires_approval),
                pending_action_id: pendingActionId,
              },
            ],
          });
          if (status === "PENDING_APPROVAL") {
            void get().refreshApprovals();
          }
        },
      })) {
        armStreamTimeout();
        acc += delta;
        appendStreamDelta(acc, get, set);
      }
      finalizeStreamCompletion(acc, get, set, doneMeta);
      return true;
    } catch (err) {
      const finalErr =
        timedOut && !(err instanceof Error && (err.message.includes("15s") || err.message.includes("timed out")))
          ? new Error("Chat stream timed out after 15s")
          : err;
      handleStreamError(finalErr, controller, get, set);
      return false;
    } finally {
      if (streamTimeoutTimer !== null) {
        clearTimeout(streamTimeoutTimer);
        streamTimeoutTimer = null;
      }
      if (activeChatAbort === controller) activeChatAbort = null;
    }
  },

  clearSessionData: () => {
    if (activeChatAbort) {
      try {
        activeChatAbort.abort();
      } catch {
        /* ignore */
      }
      activeChatAbort = null;
    }
    set({
      messages: [],
      lastAssistantId: null,
      activity: [],
      proposedActions: [],
      approvalResults: [],
      approvals: [],
      results: [],
      decisions: [],
      selectedResultId: null,
      approvalsError: null,
      lastSeq: 0,
      streamStatus: "idle",
      tokenBudget: calculateTokenBudgetState(0),
    });
  },

  addResult: (entry) => {
    const current = get().results;
    const exists = current.some((r) => r.resultId === entry.resultId);
    if (exists) {
      set({
        results: current.map((r) => (r.resultId === entry.resultId ? { ...r, ...entry } : r)),
      });
    } else {
      set({
        results: [entry, ...current].slice(0, MAX_LIST_ITEMS),
      });
    }
  },

  addProposedAction: (payload) => {
    const seq = get().lastSeq + 1;
    const ts = new Date().toISOString();
    const entry: ProposedActionEntry = { seq, ts, payload };
    set({
      lastSeq: seq,
      proposedActions: [entry, ...get().proposedActions].slice(0, MAX_LIST_ITEMS),
    });
  },

  proposeImportApproval: async (preview) => {
    try {
      const approval = await request<PendingApproval>("/api/v1/approvals", {
        method: "POST",
        body: JSON.stringify({
          session_id: get().sessionId,
          tool: "data_import",
          args: {
            preview_id: preview.preview_id,
            filename: preview.filename,
            records_count: preview.records_count,
            buses_count: preview.buses_count,
            branches_count: preview.branches_count,
            format: preview.format,
          },
        }),
      });
      if (approval?.id) {
        set({
          approvals: [approval, ...get().approvals.filter((a) => a.id !== approval.id)].slice(
            0,
            MAX_LIST_ITEMS,
          ),
        });
        return approval;
      }
      return null;
    } catch (err) {
      set({ approvalsError: toErrorMessage(err, "Failed to propose import approval") });
      return null;
    }
  },

  executeImport: async (previewId, approvalId) => {
    const ts = new Date().toISOString();
    const session_id = get().sessionId;
    // Broadcast progress events to store activity
    const p1: ActivityProgress = { phase: "validating", pct: 25, tool: "data_import", ts };
    const p2: ActivityProgress = { phase: "parsing", pct: 50, tool: "data_import", ts };
    const p3: ActivityProgress = { phase: "persisting", pct: 80, tool: "data_import", ts };
    set({ activity: [p3, p2, p1, ...get().activity].slice(0, MAX_LIST_ITEMS) });

    try {
      const res = await request<{
        success: boolean;
        import_id: string;
        result_id: string;
        records_imported: number;
        buses_count: number;
        branches_count: number;
        status: string;
        executed_at: string;
      }>("/api/v1/import/execute", {
        method: "POST",
        headers: {
          "Idempotency-Key": `idemp-import-${ previewId }-${ Date.now() }`,
        },
        body: JSON.stringify({
          preview_id: previewId,
          approval_id: approvalId,
          session_id,
        }),
      });

      const pDone: ActivityProgress = {
        phase: "completed",
        pct: 100,
        tool: "data_import",
        ts: res?.executed_at || ts,
      };
      set({ activity: [pDone, ...get().activity].slice(0, MAX_LIST_ITEMS) });

      if (res?.result_id) {
        const resultEntry: ResultEntry = {
          resultId: res.result_id,
          execution_id: res.import_id,
          tool: "data_import",
          ts: res.executed_at || ts,
          summary: {
            records_imported: res.records_imported,
            buses_count: res.buses_count,
            branches_count: res.branches_count,
          },
          loading: false,
          loaded: true,
        };
        get().addResult(resultEntry);
        return res.result_id;
      }
      return null;
    } catch (err) {
      const errMessage = toErrorMessage(err, "Failed to execute import");
      const pErr: ActivityProgress = {
        phase: `failed: ${ errMessage }`,
        pct: 0,
        tool: "data_import",
        ts,
      };
      set({ activity: [pErr, ...get().activity].slice(0, MAX_LIST_ITEMS) });
      throw err;
    }
  },

  selectResult: (resultId) => {
    set({ selectedResultId: resultId });
  },

  loadResult: async (resultId) => {
    if (!resultId) return;
    const results = get().results.map((r) =>
      r.resultId === resultId ? { ...r, loading: true, error: null } : r,
    );
    set({ results });
    try {
      const data = await request<Record<string, unknown>>(
        `/api/v1/results/${ encodeURIComponent(resultId) }`,
      );
      const updated = get().results.map((r) =>
        r.resultId === resultId
          ? {
            ...r,
            loading: false,
            loaded: true,
            project_id: (data?.project_id as string | undefined) ?? r.project_id,
            summary: (data?.summary as Record<string, unknown> | undefined) ?? r.summary ?? null,
          }
          : r,
      );
      set({ results: updated });
    } catch (err) {
      const message = toErrorMessage(err, "Failed to load result");
      const updated = get().results.map((r) =>
        r.resultId === resultId ? { ...r, loading: false, error: message } : r,
      );
      set({ results: updated });
    }
  },

  restoreWorkflowRun: async () => {
    try {
      const qs = new URLSearchParams({ session_id: get().sessionId });
      if (get().projectId) qs.set("project_id", get().projectId!);
      const res = await request<{
        data?: {
          run_id?: string;
          active_revision?: string;
          steps?: Array<{
            step_id: string;
            action: string;
            status: string;
            requires_approval?: boolean;
            pending_action_id?: string;
          }>;
        } | null;
      }>(`/api/v1/chat/runs/current?${ qs.toString() }`);
      const run = res?.data;
      if (run) {
        set({
          workflowRunId: run.run_id ?? null,
          workflowSteps: Array.isArray(run.steps) ? run.steps : [],
          ...(run.active_revision ? { activeRevision: run.active_revision } : {}),
        });
        if ((run.steps ?? []).some((s) => s.status === "PENDING_APPROVAL")) {
          void get().refreshApprovals();
        }
      }
    } catch {
      /* fail-closed: leave existing store state intact if offline */
    }
  },

  refreshApprovals: async () => {
    try {
      const res = await request<{ data?: PendingApproval[]; items?: PendingApproval[] }>(
        `/api/v1/approvals/pending?session_id=${ encodeURIComponent(get().sessionId) }`,
      );
      const list = resolvePendingApprovalsList(res);
      set({ approvals: list, approvalsError: null });
    } catch (err) {
      set({ approvalsError: toErrorMessage(err, "Failed to load pending approvals") });
    }
  },

  resolveApproval: async (approvalId, decision, extra) => {
    if (!approvalId) return false;
    const targetApproval = get().approvals.find((a) => a.id === approvalId);
    if (targetApproval?.resolving !== undefined || resolvingApprovalIds.has(approvalId)) {
      return false;
    }
    resolvingApprovalIds.add(approvalId);
    const next = get().approvals.map((a) =>
      a.id === approvalId ? { ...a, resolving: decision, error: null } : a,
    );
    set({ approvals: next });
    try {
      await request<{ success: boolean }>(
        `/api/v1/approvals/${ encodeURIComponent(approvalId) }/resolve`,
        {
          method: "POST",
          body: JSON.stringify({
            decision,
            session_id: get().sessionId,
            ...(extra || {}),
          }),
        },
      );
      set({
        approvals: get().approvals.filter((a) => a.id !== approvalId),
      });
      if (decision === "approve" && targetApproval?.tool === "data_import") {
        const previewId = (targetApproval as unknown as { args?: { preview_id?: string } })?.args
          ?.preview_id;
        if (previewId) {
          void get()
            .executeImport(previewId, approvalId)
            .catch(() => { });
        }
      }
      return true;
    } catch (err) {
      const message = toErrorMessage(err, "Failed to resolve approval");
      set({
        approvals: get().approvals.map((a) =>
          a.id === approvalId ? { ...a, resolving: undefined, error: message } : a,
        ),
      });
      return false;
    } finally {
      resolvingApprovalIds.delete(approvalId);
    }
  },

  setAutoApprove: async (enabled) => {
    set({ autoApprove: { ...get().autoApprove, loading: true, error: null } });
    try {
      const res = await request<{ enabled: boolean; effective_enabled?: boolean }>(
        "/api/v1/session/auto-approve",
        {
          method: "PUT",
          body: JSON.stringify({ session_id: get().sessionId, enabled }),
        },
      );
      const resolved =
        typeof res?.effective_enabled === "boolean" ? res.effective_enabled : enabled;
      set({ autoApprove: { enabled: resolved, loading: false, error: null } });
      return true;
    } catch (err) {
      set({
        autoApprove: {
          enabled: get().autoApprove.enabled,
          loading: false,
          error: toErrorMessage(err, "Failed to update auto-approve"),
        },
      });
      return false;
    }
  },

  checkEmergencyStop: async () => {
    try {
      const sid = get().sessionId?.trim();
      const statusUrl = sid
        ? `/api/v1/admin/cua/kill-switch/status?session_id=${ encodeURIComponent(sid) }`
        : "/api/v1/admin/cua/kill-switch/status";
      const res = await request<{
        active?: boolean;
        enabled?: boolean;
        is_active?: boolean;
        scope?: "session" | "global" | null;
      }>(statusUrl);
      const active = !!(res?.active ?? res?.enabled ?? res?.is_active);
      const scope = active ? (res?.scope ?? "session") : null;
      set({ emergencyStop: { ...get().emergencyStop, active, scope, error: null } });
    } catch (err) {
      set({
        emergencyStop: {
          ...get().emergencyStop,
          error: toErrorMessage(err, "Failed to read kill-switch state"),
        },
      });
    }
  },

  abortStream: () => {
    if (activeChatAbort) {
      try {
        activeChatAbort.abort(new Error("USER_ABORT"));
      } catch {
        /* ignore */
      }
      activeChatAbort = null;
    }
    set({
      streamStatus: "idle",
      activity: get().activity.map((a) =>
        a.phase !== "completed" && a.phase !== "failed"
          ? { ...a, phase: "failed", pct: 100 }
          : a
      ),
    });
  },

  exportSessionMarkdown: () => {
    const { messages, sessionId, projectId, results } = get();
    const dateStr = new Date().toISOString();
    let md = `# AhmedETAP Engineering Session Transcript\n\n`;
    md += `- **Date**: ${ dateStr }\n`;
    md += `- **Session ID**: \`${ sessionId }\`\n`;
    md += `- **Project ID**: \`${ projectId || "UNASSIGNED" }\`\n`;
    md += `- **Completed Studies**: ${ results.length }\n`;
    md += `- **Standards**: IEC 60909 / IEEE 1584 / IEEE 3002.2 / IEC 60255\n\n`;
    md += `---\n\n## Chat Messages\n\n`;

    for (const msg of messages) {
      const time = new Date(msg.createdAt).toLocaleTimeString();
      const role = msg.role === "user" ? "👤 Engineer" : "🤖 ETAP AI Assistant";
      md += `### ${ role } (${ time })\n\n${ msg.content }\n\n`;
      if (msg.error) {
        md += `> ⚠️ **Error**: ${ msg.error }\n\n`;
      }
    }
    return md;
  },

  startNewSession: () => {
    get().abortStream();
    get().disconnectSession();
    const newId = generateId();
    const newSessionId = `sess-web-${ Date.now().toString(36) }-${ newId.slice(0, 8) }`;
    if (typeof window !== "undefined") {
      (window as unknown as { __chatSessionId?: string }).__chatSessionId = newSessionId;
    }
    set({
      sessionId: newSessionId,
      messages: [],
      activity: [],
      results: [],
      streamStatus: "idle",
      tokenBudget: calculateTokenBudgetState(0),
    });
    get().connectSession();
  },

  activateEmergencyStop: async (reason) => {
    // 1. Immediately abort active stream and stop ongoing activity
    get().abortStream();
    set({
      emergencyStop: { ...get().emergencyStop, activating: true, error: null },
      streamStatus: "idle",
    });
    const stopPayload = {
      reason: reason || "User-triggered emergency stop from ChatWorkspace",
      scope: "session",
      session_id: get().sessionId,
    };
    try {
      const res = await request<{ success?: boolean; active?: boolean; scope?: "session" | "global" }>(
        "/api/v1/admin/cua/kill-switch/activate",
        {
          method: "POST",
          body: JSON.stringify(stopPayload),
        },
      );
      set({
        emergencyStop: {
          active: true,
          activating: false,
          scope: res?.scope ?? "session",
          lastResult: "success",
          error: null,
        },
      });
      get().disconnectSession();
      return true;
    } catch (err) {
      set({
        emergencyStop: {
          ...get().emergencyStop,
          activating: false,
          lastResult: "error",
          error: toErrorMessage(err, "Emergency stop activation failed"),
        },
      });
      return false;
    }
  },
}));

// Session message persistence subscription
if (typeof localStorage !== "undefined") {
  useChatStore.subscribe((state) => {
    try {
      if (state.sessionId && Array.isArray(state.messages)) {
        localStorage.setItem(`etap_chat_history_${ state.sessionId }`, JSON.stringify(state.messages));
      }
    } catch {
      /* ignore quota errors */
    }
  });
}
