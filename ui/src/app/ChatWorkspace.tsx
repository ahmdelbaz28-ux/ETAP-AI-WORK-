import {
  Activity,
  ArrowLeft,
  Bot,
  Download,
  History,
  LogOut,
  Plus,
  Settings as CogIcon,
  Sliders,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../hooks/useAuth";
import { ActionCard } from "../components/cards/ActionCard";
import { ApprovalCard } from "../components/cards/ApprovalCard";
import { DecisionCard } from "../components/cards/DecisionCard";
import { ResultCard } from "../components/cards/ResultCard";
import { AISettingsModal } from "../components/chat/AISettingsModal";
import { ActivityDrawer } from "../components/chat/ActivityDrawer";
import { AutoApproveToggle } from "../components/chat/AutoApproveToggle";
import { AutoViewPanel } from "../components/chat/AutoViewPanel";
import { EmergencyStopButton } from "../components/chat/EmergencyStopButton";
import { IntegrationStatusPills } from "../components/chat/IntegrationStatusPills";
import { MessageInput } from "../components/chat/MessageInput";
import { MessageList } from "../components/chat/MessageList";
import { ParametersDrawer } from "../components/chat/ParametersDrawer";
import { ProjectSelector } from "../components/chat/ProjectSelector";
import { QuickActionsBar } from "../components/chat/QuickActionsBar";
import { TokenBudgetIndicator } from "../components/chat/TokenBudgetIndicator";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { ResultViewer } from "../components/viewer/ResultViewer";
import { useChatStore } from "../store/chatStore";
import { cn } from "../utils/helpers";

export interface ChatWorkspaceProps {
  readonly onExitToLegacy?: () => void;
}

function SessionFeed() {
  const { t } = useTranslation();
  const proposedActions = useChatStore((s) => s.proposedActions);
  const approvals = useChatStore((s) => s.approvals);
  const decisions = useChatStore((s) => s.decisions);
  const results = useChatStore((s) => s.results);
  const approvalResults = useChatStore((s) => s.approvalResults);

  const isEmpty =
    proposedActions.length +
      approvals.length +
      decisions.length +
      results.length +
      approvalResults.length ===
    0;

  if (isEmpty) {
    return (
      <p className="text-xs text-[var(--text-tertiary)] px-1" data-testid="session-feed-empty">
        {t("chat.sessionFeedEmpty", "Session feed is empty. Ask the assistant to get started.")}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-3" data-testid="session-feed">
      {proposedActions.map((action) => (
        <ActionCard key={action.seq} action={action} />
      ))}
      {approvals.map((approval) => (
        <ApprovalCard key={approval.id} approval={approval} />
      ))}
      {decisions.map((decision) => (
        <DecisionCard key={decision.seq} decision={decision} />
      ))}
      {results.map((result) => (
        <ResultCard key={result.resultId} result={result} />
      ))}
      {approvalResults.map((ar) => (
        <div
          key={`${ar.seq}-${ar.ts}`}
          className="p-2 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-xs font-mono"
          data-testid="approval-result-item"
        >
          <div className="flex items-center justify-between">
            <span className="font-semibold text-[var(--text-primary)]">
              Approval {ar.decision}
            </span>
            <Badge variant={ar.decision === "approve" ? "success" : "danger"}>
              {ar.decision}
            </Badge>
          </div>
          {typeof ar.tool === "string" && (
            <p className="text-[var(--text-secondary)] mt-1">{ar.tool}</p>
          )}
        </div>
      ))}
    </div>
  );
}

/**
 * ChatWorkspace — P6 chat-first UI.
 *
 * Rendered only when the `chat_first_ui` feature flag is ON (see
 * `lib/chat-first-ui.ts`). Streams the chat via the existing SSE contract,
 * mirrors session events via SessionStream, and reflects backend gateways
 * (Approvals / auto-approve / kill-switch / ResultStore) without acting on
 * the user's behalf.
 */
export function ChatWorkspace({ onExitToLegacy }: ChatWorkspaceProps) {
  const { t, i18n } = useTranslation();
  const isRtl = i18n.language === "ar";
  const { user, logout } = useAuth();

  const connectSession = useChatStore((s) => s.connectSession);
  const disconnectSession = useChatStore((s) => s.disconnectSession);
  const selectResult = useChatStore((s) => s.selectResult);
  const streamStatus = useChatStore((s) => s.streamStatus);
  const selectedResultId = useChatStore((s) => s.selectedResultId);
  const results = useChatStore((s) => s.results);
  const activity = useChatStore((s) => s.activity);
  const projectId = useChatStore((s) => s.projectId);
  const activeRevision = useChatStore((s) => s.activeRevision);
  const sessionId = useChatStore((s) => s.sessionId);
  const startNewSession = useChatStore((s) => s.startNewSession);
  const exportSessionMarkdown = useChatStore((s) => s.exportSessionMarkdown);

  const [paramsOpen, setParamsOpen] = useState(false);
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [mobileActivityOpen, setMobileActivityOpen] = useState(false);
  const [mobileFeedOpen, setMobileFeedOpen] = useState(false);

  const selectedResult = selectedResultId ? results.find((r) => r.resultId === selectedResultId) ?? null : null;

  useEffect(() => {
    connectSession();
    return () => disconnectSession();
  }, [connectSession, disconnectSession]);

  const handleExportChat = () => {
    const md = exportSessionMarkdown();
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", `etap-chat-${sessionId || "session"}.md`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const activeJobs = activity.filter((a) => a.phase !== "completed" && a.phase !== "failed");
  const activeJobCount = activeJobs.length;
  const activeJob = activeJobs[0] ?? null;

  return (
    <div
      className={cn("h-screen flex flex-col bg-[var(--bg-primary)] text-[var(--text-primary)] overflow-hidden", isRtl && "font-sans")}
      dir={isRtl ? "rtl" : "ltr"}
      data-testid="chat-workspace"
    >
      {/* Top Header */}
      <header
        className="flex items-center gap-2 sm:gap-3 px-3 sm:px-4 h-14 border-b border-[var(--border-primary)] shrink-0 bg-[var(--bg-elevated)]"
        data-testid="chat-header"
      >
        <div className="flex items-center gap-2 shrink-0">
          <span className="w-7 h-7 rounded-lg bg-brand-600 text-white flex items-center justify-center shadow-md">
            <Bot className="w-4 h-4" />
          </span>
          <div className="hidden sm:block">
            <h1 className="text-sm font-semibold text-[var(--text-primary)] leading-tight">
              {t("chat.workspace", "Chat Workspace")}
            </h1>
            <p className="text-[10px] text-[var(--text-tertiary)] leading-none">
              {t("chat.subtitle", "MV Protection & Studies")} • Rev: {activeRevision ?? (projectId ? "Active" : "—")}
            </p>
          </div>
        </div>

        {/* Project Selector */}
        <div className="shrink-0">
          <ProjectSelector />
        </div>

        {/* Integration Telemetry Pills */}
        <div className="hidden lg:flex items-center shrink-0">
          <IntegrationStatusPills />
        </div>

        {/* Token Budget Indicator */}
        <div className="hidden md:flex items-center shrink-0">
          <TokenBudgetIndicator />
        </div>

        {/* Header Action Controls */}
        <div className="ml-auto flex items-center gap-1.5 sm:gap-2">
          {/* New Session Button */}
          <Button
            variant="ghost"
            size="sm"
            icon={Plus}
            onClick={startNewSession}
            data-testid="new-session-btn"
            title={t("chat.newSession", "New Session")}
          >
            <span className="hidden xl:inline">{t("chat.newSession", "New")}</span>
          </Button>

          {/* Export Chat Button */}
          <Button
            variant="ghost"
            size="sm"
            icon={Download}
            onClick={handleExportChat}
            data-testid="export-chat-btn"
            title={t("chat.exportChat", "Export Chat")}
          >
            <span className="hidden xl:inline">{t("chat.exportChat", "Export")}</span>
          </Button>

          {/* Parameters Drawer Trigger */}
          <Button
            variant="outline"
            size="sm"
            icon={Sliders}
            onClick={() => setParamsOpen(true)}
            data-testid="parameters-drawer-trigger"
          >
            <span className="hidden lg:inline">{t("chat.parameters", "Parameters")}</span>
          </Button>

          {/* AI Settings Trigger */}
          <Button
            variant="outline"
            size="sm"
            icon={CogIcon}
            onClick={() => setAiModalOpen(true)}
            data-testid="ai-settings-trigger"
          >
            <span className="hidden lg:inline">{t("chat.aiEngine", "AI Engine")}</span>
          </Button>

          <AutoApproveToggle />
          <EmergencyStopButton />

          {/* Responsive Drawer Toggles for <1500px */}
          <button
            type="button"
            onClick={() => setMobileFeedOpen((prev) => !prev)}
            className="2xl:hidden p-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-hover)] text-[var(--text-primary)] hover:text-[var(--text-primary)] relative cursor-pointer"
            data-testid="toggle-feed-drawer"
            title={t("chat.sessionHistory", "Session History")}
          >
            <History className="w-4 h-4" />
          </button>

          <button
            type="button"
            onClick={() => setMobileActivityOpen((prev) => !prev)}
            className="2xl:hidden p-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-hover)] text-[var(--text-primary)] hover:text-[var(--text-primary)] relative cursor-pointer"
            data-testid="toggle-activity-drawer"
            title={t("chat.sessionActivity", "Session Activity")}
          >
            <Activity className="w-4 h-4" />
            {activeJobCount > 0 && (
              <span className="absolute -top-1 -right-1 w-3.5 h-3.5 rounded-full bg-emerald-500 text-[9px] font-bold text-black flex items-center justify-center animate-pulse">
                {activeJobCount}
              </span>
            )}
          </button>

          {/* Controlled Limited Beta Capacity Badge */}
          <div
            className="hidden lg:flex items-center gap-1.5 px-2 py-1 rounded bg-amber-500/10 border border-amber-500/25 text-[11px] text-amber-400 font-mono"
            data-testid="beta-capacity-badge"
            title="Controlled Limited Beta: Shared concurrency limit of up to 8 calculations"
          >
            <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
            <span>Controlled Limited Beta — Up to 8 concurrent engineering calculations</span>
          </div>

          {/* Customer Support Channel */}
          <a
            href="mailto:ahmdelbaz28@gmail.com"
            className="hidden xl:inline text-xs text-[var(--text-tertiary)] hover:text-[var(--text-primary)] transition-colors px-1"
            data-testid="support-channel-link"
            title="Customer Support Channel"
          >
            Support
          </a>

          {/* User Profile & Logout Button */}
          {user && (
            <div
              className="flex items-center gap-1.5 sm:gap-2 pl-2 border-l border-[var(--border-primary)]"
              data-testid="user-profile-badge"
            >
              <span
                className="hidden xl:inline text-xs font-medium text-[var(--text-primary)] max-w-[120px] truncate"
                title={user.email}
              >
                {user.name || user.email}
              </span>
              <Button
                variant="ghost"
                size="sm"
                icon={LogOut}
                onClick={logout}
                data-testid="chat-logout-btn"
                title={t("auth.logout", "Log out")}
              >
                <span className="hidden sm:inline">{t("auth.logout", "Log out")}</span>
              </Button>
            </div>
          )}

          {onExitToLegacy && (
            <Button
              variant="ghost"
              size="sm"
              icon={ArrowLeft}
              onClick={onExitToLegacy}
              data-testid="exit-to-legacy"
            >
              <span className="hidden sm:inline">{t("chat.legacyUi", "Legacy UI")}</span>
            </Button>
          )}
        </div>
      </header>

      {/* U-01 Compact Live Per-Node Execution Progress Strip */}
      {(activeJob || streamStatus === "streaming") && (
        <div
          className="flex items-center gap-3 px-4 py-1.5 bg-brand-500/5 border-b border-brand-500/20 text-xs shrink-0"
          data-testid="workspace-progress-strip"
        >
          <span className="font-mono font-semibold text-brand-400 shrink-0" data-testid="workspace-progress-pct">
            {activeJob ? `${Math.round(activeJob.pct)}%` : "..."}
          </span>
          {(activeJob?.agent_key || activeJob?.tool) && (
            <span
              className="px-1.5 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] font-mono text-[10px] text-[var(--text-secondary)] shrink-0"
              data-testid="workspace-progress-agent"
            >
              {activeJob.agent_key ?? activeJob.tool}
            </span>
          )}
          <span className="truncate text-[var(--text-secondary)] flex-1" data-testid="workspace-progress-message">
            {activeJob?.message ??
              activeJob?.trace?.[activeJob.trace.length - 1] ??
              t("chat.running", "Executing workflow...")}
          </span>
          <div className="w-28 h-1.5 rounded-full bg-[var(--bg-elevated)] overflow-hidden border border-[var(--border-primary)] shrink-0">
            <div
              className="h-full bg-brand-500 transition-all duration-300"
              style={{
                width: `${activeJob ? Math.min(100, Math.max(4, Math.round(activeJob.pct))) : 15}%`,
              }}
            />
          </div>
        </div>
      )}

      {/* Engineering Title Block Signature Strip */}
      <div
        className="flex items-center justify-between px-4 py-1 bg-[var(--bg-input)] border-b border-[var(--border-primary)] text-[10px] font-mono text-[var(--text-tertiary)] shrink-0 select-none overflow-x-auto no-scrollbar"
        data-testid="title-block-strip"
      >
        <div className="flex items-center gap-3 shrink-0">
          <div>
            <span className="text-[var(--text-muted)]">{t("chat.project", "PROJECT")}:</span>{" "}
            <span className="text-[var(--text-primary)] font-semibold">{projectId || t("chat.unassigned", "UNASSIGNED")}</span>
          </div>
          <div className="h-3 w-px bg-[var(--border-primary)]" />
          <div>
            <span className="text-[var(--text-muted)]">REV:</span>{" "}
            <span className="text-[var(--text-primary)]">{activeRevision ?? (projectId ? "Active" : "—")}</span>
          </div>
          <div className="h-3 w-px bg-[var(--border-primary)]" />
          <div>
            <span className="text-[var(--text-muted)]">STANDARD:</span>{" "}
            <span className="text-emerald-500 font-semibold">IEC 60909 / IEEE 1584 / IEEE 3002.7</span>
          </div>
        </div>
        <div className="flex items-center gap-3 shrink-0 ml-4">
          <div>
            <span className="text-[var(--text-muted)]">GATEWAY:</span>{" "}
            <span className="text-cyan-500 font-semibold">DUAL-CONTROL ENFORCED</span>
          </div>
          <div className="h-3 w-px bg-[var(--border-primary)]" />
          <div>
            <span className="text-[var(--text-muted)]">SESSION:</span>{" "}
            <span className="text-[var(--text-primary)]">{sessionId ? sessionId.slice(0, 10) : "N/A"}…</span>
          </div>
        </div>
      </div>

      {/* Arc Flash Life-Safety Banner (NFPA 70E & IEEE 1584) */}
      {(selectedResult?.tool === "arc_flash" ||
        selectedResult?.summary?.study_type === "arc_flash" ||
        results.some(
          (r) =>
            r.tool === "arc_flash" ||
            r.summary?.study_type === "arc_flash" ||
            Boolean(r.summary?.incident_energy_cal_per_cm2),
        )) && (
        <div
          role="alert"
          className="px-4 py-2 bg-gradient-to-r from-orange-600/20 via-red-600/20 to-orange-600/20 border-b border-red-500/40 text-xs text-red-200 flex items-center gap-2 shrink-0"
        >
          <span className="font-bold uppercase tracking-wide text-orange-300">
            NFPA 70E &amp; IEEE 1584 SAFETY WARNING:
          </span>
          <span>
            Arc flash incident energy values require formal review and physical P.E. stamp before field PPE selection or live work.
          </span>
        </div>
      )}

      {/* Main Workspace Layout */}
      <div className="flex flex-1 min-h-0 relative overflow-hidden">
        {/* Chat Conversation Column (Highest Priority) */}
        <section className="flex flex-col flex-1 min-w-0 h-full relative">
          <MessageList className="flex-1" />
          <div className="px-4 pb-1 text-[10px] text-[var(--text-tertiary)] flex items-center justify-between">
            <div>
              Stream: <span data-testid="stream-status-label" className="font-mono">{streamStatus}</span>
            </div>
            {streamStatus === "streaming" && (
              <span className="text-emerald-500 animate-pulse text-[10px] font-mono">
                ● Live Streaming Response…
              </span>
            )}
          </div>

          {/* Quick Actions Bar directly above MessageInput */}
          <QuickActionsBar />

          {/* Unified Input */}
          <MessageInput attachmentsEnabled={true} />
        </section>

        {/* AutoViewPanel for SCADA, GIS, or SLD Grid Viewer */}
        <ErrorBoundary>
          <AutoViewPanel />
        </ErrorBoundary>

        {/* Static Sidebars for 2xl (>1500px) */}
        <aside className="hidden 2xl:flex flex-col w-72 border-l border-[var(--border-primary)] overflow-y-auto p-3 space-y-3 shrink-0 bg-[var(--bg-card)]">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-[var(--text-tertiary)]">
            {t("chat.sessionActivity", "Session Activity")}
          </h2>
          <SessionFeed />
        </aside>
        <aside className="hidden 2xl:flex flex-col w-80 border-l border-[var(--border-primary)] overflow-y-auto p-3 shrink-0 bg-[var(--bg-card)]">
          <ActivityDrawer />
        </aside>

        {/* Floating / Responsive Drawers for <1500px */}
        {mobileFeedOpen && (
          <div
            className="2xl:hidden fixed inset-0 z-40 flex justify-end bg-black/50 backdrop-blur-xs animate-in fade-in"
            onClick={() => setMobileFeedOpen(false)}
          >
            <div
              className="w-80 h-full bg-[var(--bg-elevated)] border-l border-[var(--border-primary)] p-4 overflow-y-auto shadow-2xl animate-in slide-in-from-right"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between pb-3 mb-3 border-b border-[var(--border-primary)]">
                <h3 className="text-xs font-semibold uppercase text-[var(--text-primary)]">
                  {t("chat.sessionActivity", "Session Activity")}
                </h3>
                <button
                  type="button"
                  onClick={() => setMobileFeedOpen(false)}
                  className="p-1 rounded text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
              <SessionFeed />
            </div>
          </div>
        )}

        {mobileActivityOpen && (
          <div
            className="2xl:hidden fixed inset-0 z-40 flex justify-end bg-black/50 backdrop-blur-xs animate-in fade-in"
            onClick={() => setMobileActivityOpen(false)}
          >
            <div
              className="w-80 h-full bg-[var(--bg-elevated)] border-l border-[var(--border-primary)] p-4 overflow-y-auto shadow-2xl animate-in slide-in-from-right"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between pb-3 mb-3 border-b border-[var(--border-primary)]">
                <h3 className="text-xs font-semibold uppercase text-[var(--text-primary)]">
                  {t("chat.sessionStream", "Session Stream & Progress")}
                </h3>
                <button
                  type="button"
                  onClick={() => setMobileActivityOpen(false)}
                  className="p-1 rounded text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
              <ActivityDrawer />
            </div>
          </div>
        )}
      </div>

      {/* Modal & Drawer Overlays */}
      <ParametersDrawer open={paramsOpen} onClose={() => setParamsOpen(false)} />
      <AISettingsModal open={aiModalOpen} onClose={() => setAiModalOpen(false)} />
      <ErrorBoundary>
        <ResultViewer result={selectedResult} onClose={() => selectResult(null)} />
      </ErrorBoundary>
    </div>
  );
}

export default ChatWorkspace;