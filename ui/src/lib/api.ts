// UI components are intentionally complex for feature-rich DX
/**
 * AhmedETAP Platform — API Client
 *
 * REAL backend only. No demo mode, no mock data, no silent fallback.
 *
 * The API base URL is resolved centrally in ./api-config.ts.
 * See that file for configuration options (VITE_API_URL env var).
 */

import { authHeaders } from "./admin-fetch";
import { API_BASE_URL } from "./api-config";
import { CANONICAL_IEEE_9BUS_SYSTEM } from "./canonical-system";
import {
  clearAuthTokens,
  getAuthToken,
  getCsrfToken,
  getRefreshToken,
  removeCsrfToken,
  setAuthToken,
  setCsrfToken,
  setRefreshToken,
} from "./tokenStorage";

// SECURITY (provider-key hardening):
// The plaintext provider key used to be attached to EVERY backend request via
// the `x-active-key` header. That leaked the credential into access logs,
// proxies and browser history for no benefit: the backend never consumed
// `x-active-key` / `x-active-provider` / `x-active-model`.
//
// Provider credentials now travel ONLY on the endpoints that need them:
//   * chat  → the dedicated BYOK headers `X-User-LLM-Key` / `X-User-LLM-Provider`
//             (see ui/src/lib/llm-chat.ts)
//   * keys  → the server-side encrypted key store (POST /api/v1/settings/keys)
//
// The backend still READS the legacy `x-active-*` headers into the ASGI scope
// state, so older clients keep working unchanged.

// Extract a user-facing error detail from a non-OK HTTP response.
// Tries JSON first (structured backend error), then plain text, then a
// generic HTTP status fallback.
async function extractErrorDetail(response: Response): Promise<string> {
  if (response.status === 503) {
    return "Server is under high calculation load (max 8 concurrent slots). Please retry shortly.";
  }
  if (response.status === 504) {
    return "Calculation timed out. Please check network/model size or try again.";
  }
  try {
    const body = await response.json();
    const detail = body.detail || body.message || (typeof body === "string" ? body : JSON.stringify(body));
    if (typeof detail === "string") {
      if (detail.includes("Traceback (most recent call last)") || detail.includes("File \"/")) {
        return "An internal calculation error occurred. Please verify your system parameters and retry.";
      }
      return detail;
    }
    return JSON.stringify(detail);
  } catch {
    try {
      const text = await response.text();
      if (text.includes("Traceback (most recent call last)") || text.includes("File \"/")) {
        return "An internal calculation error occurred. Please verify your system parameters and retry.";
      }
      return text;
    } catch {
      return `HTTP ${response.status} ${response.statusText}`;
    }
  }
}

export class ApiError extends Error {
  status: number;
  detail?: string;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = message;
    Object.setPrototypeOf(this, ApiError.prototype);
  }
}

export async function ensureCsrfToken(): Promise<string | null> {
  let csrf = getCsrfToken();
  if (csrf) return csrf;
  try {
    const csrfRes = await fetch(`${API_BASE_URL}/api/v1/csrf/token`);
    if (csrfRes?.ok) {
      const csrfData = await csrfRes.json().catch(() => null);
      const tokenValue =
        typeof csrfData?.token === "string" && csrfData.token.length > 0
          ? csrfData.token
          : typeof csrfData?.csrf_token === "string" && csrfData.csrf_token.length > 0
            ? csrfData.csrf_token
            : null;
      if (tokenValue) {
        csrf = tokenValue;
        setCsrfToken(tokenValue);
        return csrf;
      }
    }
  } catch {
    // proceed if endpoint unavailable or fetch mocked
  }
  return null;
}

async function handleCsrfRetry<T>(
  url: string,
  options: RequestInit | undefined,
  headers: Record<string, string>,
): Promise<T | null> {
  removeCsrfToken();
  const freshCsrf = await ensureCsrfToken();
  if (!freshCsrf) return null;
  const retryHeaders = { ...headers, "X-CSRF-Token": freshCsrf };
  const retryRes = await fetch(url, {
    ...options,
    headers: retryHeaders,
    signal: options?.signal ?? AbortSignal.timeout(15000),
  });
  if (!retryRes.ok) return null;
  if (retryRes.status === 204) return undefined as unknown as T;
  return retryRes.json() as Promise<T>;
}

export const CAPABILITY_TIMEOUTS_MS: Record<string, number> = {
  load_flow: 60000,
  short_circuit: 60000,
  arc_flash: 45000,
  protection_coordination: 75000,
  motor_starting: 75000,
  cable_sizing: 45000,
  earth_grid: 60000,
  renewable_integration: 75000,
  battery_storage: 75000,
  transient_stability: 135000,
  optimal_power_flow: 135000,
  harmonic_analysis: 105000,
  etap_expert: 45000,
};
export const DEFAULT_STUDY_TIMEOUT_MS = 75000;

let inFlightRefreshPromise: Promise<string | null> | null = null;

export async function refreshAccessTokenSingleFlight(): Promise<string | null> {
  if (inFlightRefreshPromise) {
    return inFlightRefreshPromise;
  }

  inFlightRefreshPromise = (async () => {
    try {
      const refreshTokenValue = getRefreshToken();
      if (!refreshTokenValue) {
        return null;
      }

      const refreshRes = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${refreshTokenValue}`,
        },
        body: JSON.stringify({ refresh_token: refreshTokenValue }),
      });

      if (!refreshRes.ok) {
        clearAuthTokens();
        if (typeof window !== "undefined") {
          window.dispatchEvent(new Event("auth-session-expired"));
        }
        return null;
      }

      const refreshData = await refreshRes.json();
      if (refreshData?.access_token) {
        setAuthToken(refreshData.access_token);
        if (refreshData.refresh_token) {
          setRefreshToken(refreshData.refresh_token);
        }
        return refreshData.access_token as string;
      }
      return null;
    } catch (err) {
      console.error("Refresh token error:", err);
      return null;
    } finally {
      inFlightRefreshPromise = null;
    }
  })();

  return inFlightRefreshPromise;
}

export interface RequestOptions extends RequestInit {
  timeoutMs?: number;
}

export async function request<T>(path: string, options?: RequestOptions): Promise<T> {
  const url = `${API_BASE_URL}${path}`;
  // SECURITY FIX: Use sessionStorage instead of localStorage for auth tokens.
  const token = getAuthToken();
  const timeoutMs = options?.timeoutMs ?? 15000;

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options?.headers as Record<string, string> | undefined),
  };

  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  // NOTE: the active provider key/model is deliberately NOT attached here —
  // see the SECURITY note at the top of this file.

  const method = (options?.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD" && !headers["X-CSRF-Token"]) {
    const csrf = await ensureCsrfToken();
    if (csrf) {
      headers["X-CSRF-Token"] = csrf;
    }
  }

  let response: Response;
  try {
    response = await fetch(url, {
      ...options,
      headers,
      signal: options?.signal ?? AbortSignal.timeout(timeoutMs),
    });
  } catch (err: unknown) {
    if (err instanceof Error && (err.name === "AbortError" || err.name === "TimeoutError")) {
      if (path.includes("/studies/")) {
        throw new ApiError(
          504,
          "Calculation request timed out or was interrupted while the calculation may still be executing on the server. Please check the study results history or retry."
        );
      }
      throw new ApiError(504, `Request timed out after ${timeoutMs}ms.`);
    }
    throw err;
  }

  if (!response.ok) {
    if (response.status === 401 && !path.includes("/auth/")) {
      const newAccessToken = await refreshAccessTokenSingleFlight();
      if (newAccessToken) {
        const retryHeaders = {
          ...headers,
          Authorization: `Bearer ${newAccessToken}`,
        };
        const retryRes = await fetch(url, {
          ...options,
          headers: retryHeaders,
          signal: options?.signal ?? AbortSignal.timeout(timeoutMs),
        });
        if (retryRes.ok) {
          if (retryRes.status === 204) return undefined as unknown as T;
          return retryRes.json() as Promise<T>;
        }
      } else {
        throw new ApiError(401, "Session expired. Please log in again.");
      }
    }
    if (response.status === 403 && method !== "GET" && method !== "HEAD") {
      // Only wipe/refresh CSRF token and retry when the 403 actually reports a CSRF failure.
      // Business 403s (PILOT_FEATURE_FLAG_DISABLED, RBAC missing permission, Maker-Checker)
      // must not delete the valid sessionStorage CSRF token or duplicate mutating requests.
      const errBody =
        typeof response.clone === "function"
          ? await response.clone().text().catch(() => "")
          : "";
      if (errBody.toLowerCase().includes("csrf")) {
        const retried = await handleCsrfRetry<T>(url, options, headers);
        if (retried !== null) return retried;
      }
    }
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, `API ${response.status}: ${detail}`);
  }

  // 204 No Content
  if (response.status === 204) {
    return undefined as unknown as T;
  }

  return response.json() as Promise<T>;
}

// ============ Types ============

export interface HealthResponse {
  ok?: boolean;
  status: string;
  version: string;
  uptime?: number;
  uptime_seconds?: number;
  agents?: number;
  etap_manuals?: number;
  zenon_guides?: number;
  standards?: number;
  engineeringService?: { configured: boolean; healthy: boolean; latencyMs?: number };
  providers?: Record<string, unknown>;
  timestamp?: string;
}

export interface AgentMeta {
  id: string;
  name: string;
  description: string;
  capabilities: string[];
  model: string;
  provider: string;
}

export interface StudyResult {
  study_type: string;
  status: string;
  results?: Record<string, unknown>;
  errors?: string[];
  warnings?: string[];
  duration_ms?: number;
  timestamp?: string;
}

export interface MetricsResponse {
  requests_total: number;
  requests_per_minute: number;
  agents_active: number;
  studies_run: number;
  providers: Record<string, { requests: number; errors: number; latency_ms: number }>;
  timestamp: string;
}

export interface AuditEntry {
  timestamp: string;
  method: string;
  path: string;
  statusCode: number;
  action: string;
  latencyMs?: number;
  userId?: string;
}

// ============ API functions ============

export async function fetchHealth(): Promise<HealthResponse> {
  const raw = await request<HealthResponse>("/health");
  // Audit fix UI-1 (2026-12-27): the backend /health responds with
  // {success: true, status: "healthy", ...} and NO `ok` field, so the
  // Dashboard/Diagnostics `health?.ok` checks always saw undefined and
  // displayed a permanent "Offline"/"Unhealthy" badge while the API was
  // healthy. Derive `ok` from the authoritative fields when absent.
  return { ...raw, ok: raw.ok ?? (raw.status === "healthy" || (raw as { success?: boolean }).success === true) };
}

export async function fetchAgents(): Promise<AgentMeta[]> {
  const data = await request<{ agents: AgentMeta[] } | AgentMeta[]>("/api/v1/agents");
  return Array.isArray(data) ? data : (data.agents ?? []);
}

function buildStudyRequestPayload(
  studyType: string,
  params: Record<string, unknown>,
  dryRun = false,
): { body: Record<string, unknown>; timeoutMs: number } {
  const isBenchmark = Boolean(params.use_benchmark || params.is_benchmark);
  let system = params.system as Record<string, unknown> | undefined;

  // System-dependent studies require a network model
  const SYSTEM_DEPENDENT_STUDIES = new Set([
    "load_flow",
    "short_circuit",
    "fault",
    "harmonic_analysis",
    "optimal_power_flow",
    "transient_stability",
    "motor_starting",
  ]);

  if (SYSTEM_DEPENDENT_STUDIES.has(studyType)) {
    if (!system && !isBenchmark) {
      throw new Error(
        "Missing mandatory network model for calculation. Please provide a valid customer network model or explicitly enable the benchmark option."
      );
    }
    if (!system && isBenchmark) {
      system = CANONICAL_IEEE_9BUS_SYSTEM;
    }
  }

  const projectId = (params.project_id || params.projectId) as string | undefined;
  const {
    system: _ignored,
    use_benchmark: _ignoredBench,
    is_benchmark: _ignoredIsBench,
    project_id: _ignoredPid,
    projectId: _ignoredPid2,
    ...parameters
  } = params;

  if (studyType === "short_circuit" || studyType === "fault") {
    // Launch-audit R16 (live user-journey finding): the Studies UI labelled
    // the faulted node "fault_bus" while the execution orchestrator fail-
    // closes short-circuit without `bus_id` (required_params=("bus_id",);
    // "fault_buses" list also accepted). Every UI submit returned 422
    // SCHEMA_VALIDATION_FAILED: Missing mandatory parameters: ['bus_id'].
    // Alias normalization only — NO fabricated defaults.
    if (parameters.fault_bus !== undefined && parameters.bus_id === undefined) {
      parameters.bus_id = parameters.fault_bus;
    }
    if (parameters.bus_id === undefined && parameters.fault_buses === undefined) {
      throw new Error(
        "Missing mandatory Short Circuit parameter: bus_id (the faulted bus number in the network model).",
      );
    }
  }

  if (studyType === "arc_flash") {
    // Parameter alias normalization only - NO fabricated defaults
    if (parameters.bolted_fault_ka !== undefined && parameters.bolted_fault_current_ka === undefined) {
      parameters.bolted_fault_current_ka = parameters.bolted_fault_ka;
    }
    if (parameters.clearing_time_s !== undefined && parameters.arc_duration_sec === undefined) {
      parameters.arc_duration_sec = parameters.clearing_time_s;
    }
    if (parameters.arc_duration_s !== undefined && parameters.arc_duration_sec === undefined) {
      parameters.arc_duration_sec = parameters.arc_duration_s;
    }
    if (parameters.gap_mm !== undefined && parameters.arc_gap_mm === undefined) {
      parameters.arc_gap_mm = parameters.gap_mm;
    }

    // Validate mandatory Arc Flash parameters without injecting hidden defaults
    const missing: string[] = [];
    if (parameters.voltage_kv === undefined && parameters.base_kv === undefined && (!system || !system.buses)) {
      missing.push("voltage_kv");
    }
    if (parameters.bolted_fault_current_ka === undefined) {
      missing.push("bolted_fault_current_ka");
    }
    if (parameters.arc_duration_sec === undefined) {
      missing.push("arc_duration_sec / clearing_time_s");
    }
    if (parameters.working_distance_mm === undefined) {
      missing.push("working_distance_mm");
    }
    if (parameters.arc_gap_mm === undefined) {
      missing.push("arc_gap_mm / gap_mm");
    }
    if (parameters.electrode_config === undefined) {
      missing.push("electrode_config");
    }
    if (parameters.enclosure_type === undefined) {
      missing.push("enclosure_type");
    }
    const encType = String(parameters.enclosure_type || "").trim().toLowerCase();
    if (encType === "box") {
      if (parameters.enclosure_width_mm === undefined) missing.push("enclosure_width_mm");
      if (parameters.enclosure_height_mm === undefined) missing.push("enclosure_height_mm");
      if (parameters.enclosure_depth_mm === undefined) missing.push("enclosure_depth_mm");
    }

    if (missing.length > 0) {
      throw new Error(
        `Missing mandatory Arc Flash parameter(s): ${missing.join(", ")}. All parameters must be explicitly specified.`
      );
    }
  }

  return {
    body: {
      study_type: studyType,
      parameters,
      params: parameters,
      dry_run: dryRun,
      system,
      project_id: projectId,
      is_benchmark: isBenchmark,
    },
    timeoutMs: CAPABILITY_TIMEOUTS_MS[studyType] ?? DEFAULT_STUDY_TIMEOUT_MS,
  };
}

export async function runStudy(
  studyType: string,
  params: Record<string, unknown>,
  dryRun = false,
): Promise<StudyResult> {
  const { body, timeoutMs } = buildStudyRequestPayload(studyType, params, dryRun);
  return request<StudyResult>("/api/v1/studies/run", {
    method: "POST",
    body: JSON.stringify(body),
    timeoutMs,
  });
}

export interface AsyncStudyTaskAccepted {
  task_id: string;
  status: string;
  study_type: string;
  submitted_at?: string;
}

export async function runStudyAsync(
  studyType: string,
  params: Record<string, unknown>,
  dryRun = false,
): Promise<AsyncStudyTaskAccepted> {
  const { body, timeoutMs } = buildStudyRequestPayload(studyType, params, dryRun);
  return request<AsyncStudyTaskAccepted>("/api/v1/studies/run-async", {
    method: "POST",
    body: JSON.stringify(body),
    timeoutMs,
  });
}

export async function fetchStudyTaskStatus(taskId: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    `/api/v1/studies/task_status/${encodeURIComponent(taskId)}`,
  );
}

export async function fetchStudies(): Promise<unknown[]> {
  return request<unknown[]>("/api/v1/studies");
}

export interface StudyTypesResponse {
  study_types: string[];
  disabled_studies: Array<{ study_type: string; status: string; description: string }>;
}

export async function fetchStudyTypes(): Promise<StudyTypesResponse> {
  return request<StudyTypesResponse>("/api/v1/studies/types");
}

export async function validateSystem(): Promise<{ valid: boolean; errors?: string[] }> {
  return request<{ valid: boolean; errors?: string[] }>("/api/v1/system/validate", {
    method: "POST",
  });
}

export async function fetchMetrics(): Promise<MetricsResponse> {
  return request<MetricsResponse>("/metrics");
}

export async function chatWithAgent(
  agentId: string,
  message: string,
): Promise<{ response: string; agentId: string }> {
  return request<{ response: string; agentId: string }>("/api/v1/agents/chat", {
    method: "POST",
    body: JSON.stringify({ agentId, message }),
  });
}

export async function fetchAuditLogs(): Promise<AuditEntry[]> {
  return request<AuditEntry[]>("/api/v1/audit");
}

export async function exportAuditLogsCsv(params?: {
  severity?: string;
  action?: string;
  user?: string;
  startDate?: string;
  endDate?: string;
  search?: string;
}): Promise<string> {
  const qs = new URLSearchParams();
  if (params?.severity && params.severity !== "all") qs.set("severity", params.severity);
  if (params?.action) qs.set("action", params.action);
  if (params?.user) qs.set("user", params.user);
  if (params?.startDate) qs.set("start_date", params.startDate);
  if (params?.endDate) qs.set("end_date", params.endDate);
  if (params?.search) qs.set("search", params.search);
  const query = qs.toString();
  const path = `/api/v1/security/audit-logs/export/csv${query ? `?${query}` : ""}`;
  const token = getAuthToken();
  const res = await fetch(`${API_BASE_URL}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    throw new ApiError(res.status, `Audit CSV export failed (${res.status})`);
  }
  return res.text();
}

export async function changeMyPassword(
  currentPassword: string,
  newPassword: string,
): Promise<{ id: string; username: string }> {
  return request<{ id: string; username: string }>("/api/v1/auth/me/password", {
    method: "PUT",
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
}

export async function exportSldDxfDirect(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>("/api/v1/cad-bim/export/sld-dxf", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// ============ Guard Skills API ============

export interface GuardViolation {
  rule_id: string;
  rule_name: string;
  severity: "must_fix" | "should_fix" | "worth_noting";
  description: string;
  location: string;
  suggestion: string;
  evidence: string;
}

export interface GuardReviewResult {
  success: boolean;
  guard_results: Record<
    string,
    {
      guard_name: string;
      mode: string;
      passed: boolean;
      must_fix: number;
      should_fix: number;
      worth_noting: number;
      violations: GuardViolation[];
    }
  >;
  all_passed: boolean;
  must_fix_total: number;
  should_fix_total: number;
  worth_noting_total: number;
  trace_id: string;
}

export interface GuardInfo {
  guards: Record<
    string,
    {
      name: string;
      description: string;
      rules_checked: number;
      failure_modes?: Array<{
        id: string;
        name: string;
        severity: string;
        description: string;
        research_source: string;
      }>;
    }
  >;
  severity_levels: Record<string, string>;
  source: string;
}

export async function guardReview(
  source: string,
  guardType = "all",
  language = "python",
): Promise<GuardReviewResult> {
  return request<GuardReviewResult>("/api/v1/guards/review", {
    method: "POST",
    body: JSON.stringify({ source, guard_type: guardType, language }),
  });
}

export async function fetchGuardInfo(): Promise<GuardInfo> {
  const data = await request<{ success: boolean; data: GuardInfo }>("/api/v1/guards/info");
  return data.data;
}

// ============ Vision API Keys (Settings) ============

export interface VisionKeyConfig {
  provider: string;
  api_key_masked: string;
  api_key_set: boolean;
  base_url: string | null;
  model_name: string | null;
  is_active: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface VisionKeysResponse {
  success: boolean;
  data: Record<string, VisionKeyConfig>;
  providers: string[];
}

export interface VisionKeyTestResult {
  success: boolean;
  message: string;
  base_url?: string;
  model?: string;
  sample_models?: string[];
}

export async function fetchVisionKeys(): Promise<VisionKeysResponse> {
  return request<VisionKeysResponse>("/api/v1/settings/keys");
}

export async function saveVisionKey(
  provider: string,
  apiKey: string,
  baseUrl?: string,
  modelName?: string,
  isActive = true,
): Promise<{ success: boolean; data: VisionKeyConfig | null; message: string }> {
  // SECURITY: the API key travels in the JSON BODY, never in the query
  // string — query strings end up in access logs, proxy logs and browser
  // history. Mirrors saveProviderKey() in ui/src/lib/provider-keys.ts.
  return request(`/api/v1/settings/keys/${provider}`, {
    method: "POST",
    body: JSON.stringify({
      api_key: apiKey,
      base_url: baseUrl ?? null,
      model_name: modelName ?? null,
      is_active: isActive,
    }),
  });
}

export async function deleteVisionKey(
  provider: string,
): Promise<{ success: boolean; message: string }> {
  return request(`/api/v1/settings/keys/${provider}`, {
    method: "DELETE",
  });
}

export async function testVisionKey(
  provider: string,
): Promise<{ success: boolean; data: VisionKeyTestResult }> {
  return request(`/api/v1/settings/keys/${provider}/test`, {
    method: "POST",
  });
}

// ============ MCP Servers ============

export interface McpServerInfo {
  id: string;
  name: string;
  type: string;
  command: string;
  args: string[];
  env_keys: string[];
  env_redacted: Record<string, string>;
  status: string;
}

export interface McpServersResponse {
  success: boolean;
  data: {
    servers: McpServerInfo[];
    total: number;
    config_path?: string;
    message?: string;
  };
  trace_id?: string;
}

export async function fetchMcpServers(): Promise<McpServersResponse> {
  return request<McpServersResponse>("/api/v1/agents/mcp-servers");
}

// P7c: backend-authoritative health probe for ONE configured MCP server.
// The probe is SSRF-guarded server-side (HTTPS-only unless explicitly allowed;
// loopback/RFC1918/link-local targets blocked) and never spawns stdio servers.
// Statuses: ok | degraded | unreachable | blocked | invalid.
export interface McpHealthResult {
  id: string;
  transport: string;
  connected: boolean;
  status: "ok" | "degraded" | "unreachable" | "blocked" | "invalid";
  message: string;
  http_status?: number;
  command_resolvable?: boolean;
  reachable?: boolean;
  checked_at?: string;
}

export interface McpHealthResponse {
  success: boolean;
  data?: McpHealthResult;
  errors?: string[];
  trace_id?: string;
}

export async function checkMcpServerHealth(serverId: string): Promise<McpHealthResponse> {
  return request<McpHealthResponse>(
    `/api/v1/agents/mcp-servers/${encodeURIComponent(serverId)}/health`,
    { method: "POST" },
  );
}

// ============ Feature Flags ============

export interface FeatureFlag {
  key: string;
  enabled: boolean;
  status: string;
  description: string;
  effective_enabled: boolean;
}

export interface FeatureFlagListResponse {
  success: boolean;
  data: FeatureFlag[];
  total: number;
  env: string;
  trace_id?: string;
}

export interface FeatureFlagPatchResponse {
  success: boolean;
  data: FeatureFlag & { previous_enabled: boolean; env: string };
  trace_id?: string;
}

export async function fetchFeatureFlags(): Promise<FeatureFlagListResponse> {
  return request<FeatureFlagListResponse>("/api/v1/feature-flags");
}

export async function patchFeatureFlag(
  key: string,
  enabled: boolean,
): Promise<FeatureFlagPatchResponse> {
  return request<FeatureFlagPatchResponse>(`/api/v1/feature-flags/${key}`, {
    method: "PATCH",
    body: JSON.stringify({ enabled }),
    headers: { "Content-Type": "application/json" },
  });
}

// ============ AI/ML Playground ============

export interface AiMlResult {
  success: boolean;
  data?: unknown;
  errors?: string[];
  trace_id?: string;
  rate_limit?: {
    remaining?: number;
    reset_at?: string;
    limit?: number;
  };
}

export type AiMlCapability =
  | "predict/load"
  | "predict/fault"
  | "predict/anomaly"
  | "gnn/predict"
  | "rag/query";

export interface AiMlCapabilityInfo {
  id: AiMlCapability;
  label: string;
  method: "POST";
  path: string;
  description: string;
  inputSchema: Record<string, unknown>;
  sampleInput: unknown;
}

export const AI_ML_CAPABILITIES: AiMlCapabilityInfo[] = [
  {
    id: "predict/load",
    label: "Load Forecast",
    method: "POST",
    path: "/api/v1/predict/load",
    description:
      "Predict future load using Prophet / LSTM / Linear LoadForecaster. Pass historical_data array + horizon_hours (1–168).",
    inputSchema: {
      type: "object",
      required: ["historical_data"],
      properties: {
        historical_data: { type: "array", items: { type: "number" }, maxItems: 10000 },
        horizon_hours: { type: "integer", minimum: 1, maximum: 168, default: 24 },
        method: { type: "string", enum: ["auto", "prophet", "lstm", "linear"], default: "auto" },
      },
    },
    sampleInput: {
      historical_data: [120, 132, 145, 158, 162, 170, 168, 175, 182, 190, 188, 195],
      horizon_hours: 6,
      method: "auto",
    },
  },
  {
    id: "predict/fault",
    label: "Fault Prediction",
    method: "POST",
    path: "/api/v1/predict/fault",
    description:
      "Predict fault probability using XGBoost with SHAP explanations. Pass features object + optional model_version.",
    inputSchema: {
      type: "object",
      required: ["features"],
      properties: {
        features: { type: "object" },
        model_version: { type: "string" },
      },
    },
    sampleInput: {
      features: {
        voltage_pu: 0.94,
        current_a: 410,
        power_factor: 0.85,
        temperature_c: 78,
        harmonic_thd: 0.08,
        load_pct: 0.92,
      },
    },
  },
  {
    id: "predict/anomaly",
    label: "Anomaly Detection",
    method: "POST",
    path: "/api/v1/predict/anomaly",
    description:
      "Detect anomalies using Isolation Forest / PyOD. Pass data array + method + contamination.",
    inputSchema: {
      type: "object",
      required: ["data"],
      properties: {
        data: { type: "array", items: { type: "number" }, maxItems: 10000 },
        method: {
          type: "string",
          enum: ["iforest", "pyod_iforest", "pyod_knn", "pyod_autoencoder"],
          default: "iforest",
        },
        contamination: { type: "number", minimum: 0.01, maximum: 0.5, default: 0.05 },
      },
    },
    sampleInput: {
      data: [10, 12, 11, 13, 12, 14, 11, 50, 12, 13, 11, 12, 75, 12, 13, 11],
      method: "iforest",
      contamination: 0.1,
    },
  },
  {
    id: "gnn/predict",
    label: "GNN Power Grid",
    method: "POST",
    path: "/api/v1/gnn/predict",
    description:
      "Run Graph Neural Network analysis on the power grid topology. Pass nodes + edges.",
    inputSchema: {
      type: "object",
      required: ["nodes"],
      properties: {
        nodes: { type: "array" },
        edges: { type: "array" },
        target: { type: "string" },
      },
    },
    sampleInput: {
      nodes: [
        { id: "bus1", type: "bus", voltage_pu: 1.0 },
        { id: "bus2", type: "bus", voltage_pu: 0.98 },
        { id: "line1", type: "line" },
      ],
      edges: [
        { source: "bus1", target: "line1" },
        { source: "line1", target: "bus2" },
      ],
      target: "voltage_stability",
    },
  },
  {
    id: "rag/query",
    label: "RAG Query",
    method: "POST",
    path: "/api/v1/rag/query",
    description: "Run Retrieval-Augmented Generation query against the ETAP knowledge base.",
    inputSchema: {
      type: "object",
      required: ["query"],
      properties: {
        query: { type: "string", maxLength: 1000 },
        top_k: { type: "integer", minimum: 1, maximum: 20, default: 5 },
        filter_tags: { type: "array", items: { type: "string" } },
      },
    },
    sampleInput: {
      query: "What is the IEEE 519 harmonic limit for voltage distortion?",
      top_k: 3,
    },
  },
];

export async function callAiMlEndpoint(path: string, body: unknown): Promise<AiMlResult> {
  return request<AiMlResult>(path, {
    method: "POST",
    body: JSON.stringify(body),
    headers: { "Content-Type": "application/json" },
  });
}

// ============ Projects ============

export interface Project {
  id: string;
  name: string;
  description: string;
  system_config: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  status: "active" | "archived" | "deleted";
}

export interface ProjectListResponse {
  projects: Project[];
  total: number;
  page: number;
  page_size: number;
}

export interface ProjectCreateInput {
  name: string;
  description: string;
  system_config?: Record<string, unknown>;
}

export async function listProjects(
  statusFilter?: "active" | "archived",
  page = 1,
  pageSize = 50,
): Promise<ProjectListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  });
  if (statusFilter) params.set("status", statusFilter);
  return request(`/api/v1/projects/?${params.toString()}`);
}

export async function getProject(projectId: string): Promise<Project> {
  return request(`/api/v1/projects/${encodeURIComponent(projectId)}`);
}

export async function createProject(input: ProjectCreateInput): Promise<Project> {
  return request("/api/v1/projects/", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

// ── Network import (launch phase 1, item 2) ───────────────────────────────────
// A network file (JSON or CSV in the published template) is previewed first; the preview
// returns the fingerprint of what it showed and the save must carry that same fingerprint
// together with the user's approval.

export type NetworkImportFormat = "json" | "csv";

export interface NetworkImportIssue {
  where: string;
  message: string;
  suggestion: string | null;
}

export interface NetworkImportBusRow {
  bus_id: number;
  name: string;
  base_kv: number;
  bus_type: string;
  voltage_magnitude: number;
  load_mw: number;
  load_mvar: number;
  generation_mw: number;
}

export interface NetworkImportSummary {
  name: string;
  base_mva: number;
  bus_count: number;
  line_count: number;
  transformer_count: number;
  generator_count: number;
  load_count: number;
  slack_bus_ids: number[];
  voltage_levels_kv: number[];
  total_load_mw: number;
  total_generation_mw: number;
  buses: NetworkImportBusRow[];
}

export interface NetworkImportPreview {
  valid: boolean;
  format: string;
  errors: NetworkImportIssue[];
  warnings: NetworkImportIssue[];
  summary: NetworkImportSummary;
  import_hash: string | null;
  system_config: Record<string, unknown> | null;
}

export interface NetworkImportCommitResult {
  saved: boolean;
  project_id: string;
  import_hash: string;
  summary: NetworkImportSummary;
}

export async function previewNetworkImport(
  projectId: string,
  format: NetworkImportFormat,
  content: string,
): Promise<NetworkImportPreview> {
  return request(`/api/v1/projects/${encodeURIComponent(projectId)}/network/preview`, {
    method: "POST",
    body: JSON.stringify({ format, content }),
    timeoutMs: 60_000,
  });
}

export async function commitNetworkImport(
  projectId: string,
  format: NetworkImportFormat,
  content: string,
  importHash: string,
): Promise<NetworkImportCommitResult> {
  return request(`/api/v1/projects/${encodeURIComponent(projectId)}/network/commit`, {
    method: "POST",
    body: JSON.stringify({ format, content, import_hash: importHash, approved: true }),
    timeoutMs: 60_000,
  });
}

export async function updateProject(
  projectId: string,
  input: Partial<ProjectCreateInput> & { status?: "active" | "archived" },
): Promise<Project> {
  return request(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "PUT",
    body: JSON.stringify(input),
  });
}

export async function deleteProject(projectId: string): Promise<void> {
  await request(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
  });
}

// ============ Solver Parameters API ============

export interface SolverParameters {
  convergence_tolerance: number;
  max_iterations: number;
  zbus_calculation_enabled: boolean;
  zbus_iteration_limit: number;
  zbus_voltage_threshold: number;
}

export async function fetchSolverParameters(): Promise<SolverParameters> {
  return request<SolverParameters>("/api/v1/studies/parameters");
}

export async function updateSolverParameters(
  params: Partial<SolverParameters>,
): Promise<SolverParameters> {
  return request<SolverParameters>("/api/v1/studies/parameters", {
    method: "PUT",
    body: JSON.stringify(params),
  });
}

// ============ Copilot Config API ============

export interface CopilotConfig {
  primary_model: string;
  llm_temperature: number;
  max_tokens: number;
  fallback_chain: string[];
  fallback_notification_enabled: boolean;
}

export async function fetchCopilotConfig(): Promise<CopilotConfig> {
  return request<CopilotConfig>("/api/v1/copilot/config");
}

export async function updateCopilotConfig(config: Partial<CopilotConfig>): Promise<CopilotConfig> {
  return request<CopilotConfig>("/api/v1/copilot/config", {
    method: "PUT",
    body: JSON.stringify(config),
  });
}

// ============ Storage Management API ============

export interface StorageMetrics {
  total_size_bytes: number;
  total_objects: number;
  by_prefix: Record<string, { count: number; size_bytes: number }>;
  retention_days: number;
}

export async function fetchStorageMetrics(): Promise<StorageMetrics> {
  return request<StorageMetrics>("/api/v1/storage/metrics");
}

export async function purgeStorage(options?: {
  prefix?: string;
  older_than_days?: number;
  dry_run?: boolean;
  confirm?: boolean;
}): Promise<{ deleted_count: number; freed_bytes: number; dry_run: boolean }> {
  return request("/api/v1/storage/purge", {
    method: "POST",
    body: JSON.stringify(options ?? { dry_run: true }),
  });
}

export async function clearCADArtifacts(): Promise<{
  deleted_count: number;
  freed_bytes: number;
  dry_run: boolean;
}> {
  return request("/api/v1/storage/artifacts/cad", {
    method: "DELETE",
    body: JSON.stringify({ dry_run: false, confirm: true }),
  });
}

// ============ Notification Config API ============

export interface NotificationConfig {
  digest: {
    period: string;
    schedule_time: string;
    timezone: string;
    enabled: boolean;
  };
  alerts: Array<{
    alert_type: string;
    enabled: boolean;
    severity_threshold: string;
  }>;
  webhooks: Array<{
    id: string;
    url: string;
    events: string[];
    enabled: boolean;
  }>;
}

export async function fetchNotificationConfig(): Promise<NotificationConfig> {
  return request<NotificationConfig>("/api/v1/notifications/digest/config");
}

export async function updateNotificationConfig(
  config: Partial<NotificationConfig>,
): Promise<NotificationConfig> {
  return request<NotificationConfig>("/api/v1/notifications/digest/config", {
    method: "PUT",
    body: JSON.stringify(config),
  });
}

export async function markAllNotificationsRead(): Promise<{ message: string; updated_count: number }> {
  return request<{ message: string; updated_count: number }>("/api/v1/notifications/read-all", {
    method: "PUT",
  });
}

// ============ Autodesk Connector API ============

export interface ConnectorStatus {
  connector_type: string;
  connected: boolean;
  host: string;
  port: number;
  last_check: string | null;
  error: string | null;
}

export interface ConnectorHealthResponse {
  autocad_status: ConnectorStatus;
  revit_status: ConnectorStatus;
  overall_healthy: boolean;
}

export async function fetchConnectorHealth(): Promise<ConnectorHealthResponse> {
  return request<ConnectorHealthResponse>("/api/v1/connectors/autodesk/status");
}

export async function testConnectorConnection(
  connectorType: "autocad" | "revit",
  timeoutSeconds = 5,
): Promise<{ success: boolean; latency_ms: number; error: string | null; connector_type: string }> {
  return request("/api/v1/connectors/autodesk/test-connection", {
    method: "POST",
    body: JSON.stringify({ connector_type: connectorType, timeout_seconds: timeoutSeconds }),
  });
}

// ============ ZIP Load & Generator Config API ============

export interface ZIPLoadConfig {
  id: string;
  name: string;
  p0: number;
  q0: number;
  aZ: number;
  aI: number;
  aP: number;
  bZ: number;
  bI: number;
  bP: number;
  preset: string | null;
}

export interface ZIPPreset {
  name: string;
  aZ: number;
  aI: number;
  aP: number;
  bZ: number;
  bI: number;
  bP: number;
}

export async function fetchZIPLoads(): Promise<{ loads: ZIPLoadConfig[] }> {
  return request("/api/v1/equipment/zip-generators/zip-loads");
}

export async function fetchZIPPrests(): Promise<{ presets: ZIPPreset[] }> {
  return request("/api/v1/equipment/zip-generators/zip-presets");
}

export async function createZIPLoad(load: Omit<ZIPLoadConfig, "id">): Promise<ZIPLoadConfig> {
  return request("/api/v1/equipment/zip-generators/zip-loads", {
    method: "POST",
    body: JSON.stringify(load),
  });
}

export async function updateZIPLoad(
  loadId: string,
  load: Partial<ZIPLoadConfig>,
): Promise<ZIPLoadConfig> {
  return request(`/api/v1/equipment/zip-generators/zip-loads/${encodeURIComponent(loadId)}`, {
    method: "PUT",
    body: JSON.stringify(load),
  });
}

export async function deleteZIPLoad(loadId: string): Promise<void> {
  await request(`/api/v1/equipment/zip-generators/zip-loads/${encodeURIComponent(loadId)}`, {
    method: "DELETE",
  });
}

export async function previewZIPLoad(
  loadId: string,
  voltage: number,
): Promise<{ P: number; Q: number; voltage: number }> {
  return request(
    `/api/v1/equipment/zip-generators/zip-loads/${encodeURIComponent(loadId)}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ voltage }),
    },
  );
}

// ============ Dual Control ============

export type DualControlAction = "approve" | "reject";

export interface DualControlActionDetail {
  type: string;
  target?: string;
  description?: string;
}

export interface DualControlRequest {
  request_id: string;
  action: DualControlActionDetail;
  requested_by: string;
  status: "pending" | "approved" | "rejected" | "expired";
  created_at: string;
  expires_at: number;
  approved_by: string | null;
  approved_at: string | null;
  rejected_by: string | null;
  rejected_reason: string | null;
  qr_secret: string;
}

export interface DualControlResponse {
  success: boolean;
  error?: string;
  request?: DualControlRequest;
}

/** Approve a pending dual-control request. */
export async function approveDualControlRequest(
  requestId: string,
  secret?: string,
): Promise<DualControlResponse> {
  const res = await fetch(`${API_BASE_URL}/dual-control/approve/${requestId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ secret }),
  });
  return res.json();
}

/** Reject a pending dual-control request. */
export async function rejectDualControlRequest(
  requestId: string,
  reason: string,
): Promise<DualControlResponse> {
  const res = await fetch(`${API_BASE_URL}/dual-control/reject/${requestId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ reason }),
  });
  return res.json();
}

/** Create a new dual-control approval request. */
export async function createDualControlRequest(
  action: DualControlAction,
  target: string,
  description: string,
): Promise<{ success: boolean; data: DualControlRequest }> {
  const res = await fetch(`${API_BASE_URL}/dual-control/request`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ action: { type: action, target, description } }),
  });
  return res.json();
}

/** List pending dual-control requests. */
export async function listPendingDualControlRequests(): Promise<{
  success: boolean;
  data: DualControlRequest[];
}> {
  const res = await fetch(`${API_BASE_URL}/dual-control/pending`, {
    headers: authHeaders(),
  });
  return res.json();
}

/** Get QR secret for a dual-control request. */
export async function getDualControlQrSecret(
  requestId: string,
): Promise<{ success: boolean; data: { request_id: string; qr_secret: string } }> {
  const res = await fetch(`${API_BASE_URL}/dual-control/qr/${requestId}`, {
    headers: authHeaders(),
  });
  return res.json();
}

export interface SolverParametersPayload {
  convergence_tolerance?: number;
  solver_convergence_tolerance?: number;
  max_iterations?: number;
}

/** Update solver parameters for a project in the database. */
export async function updateProjectSolverParameters(
  projectId: string,
  params: SolverParametersPayload,
): Promise<SolverParametersPayload> {
  return request<SolverParametersPayload>(`/studies/parameters/${projectId}`, {
    method: "PUT",
    body: JSON.stringify(params),
  });
}

export interface StudyReRunPayload {
  project_id: string;
  tool?: string;
  parameters?: Record<string, unknown>;
}

export interface StudyReRunResponse {
  success: boolean;
  study_id: string;
  project_id: string;
  version: number;
  version_number: number;
  status: string;
  results: Record<string, unknown>;
  parameters: Record<string, unknown>;
}

/** Execute a study re-run with updated parameters and revision tracking. */
export async function executeStudyReRun(payload: StudyReRunPayload): Promise<StudyReRunResponse> {
  const url = `${API_BASE_URL}/studies/re-run`;
  const token = getAuthToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  // NOTE: the active provider key is deliberately NOT attached here — see the
  // SECURITY note at the top of this file.

  const res = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify({
      project_id: payload.project_id,
      tool: payload.tool || "load_flow",
      parameters: payload.parameters || {},
    }),
  });

  if (!res.ok) {
    const error = await res.json().catch(() => ({ detail: "Re-run failed" }));
    throw new ApiError(res.status, error.detail || "Re-run failed");
  }

  return res.json() as Promise<StudyReRunResponse>;
}

// ============ End of API client ============
