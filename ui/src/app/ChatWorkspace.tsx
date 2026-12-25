import {
  Activity,
  ArrowLeft,
  Bell,
  Bot,
  ChevronDown,
  Download,
  History,
  LogOut,
  MoreHorizontal,
  Plus,
  Settings as CogIcon,
  Sliders,
  X,
} from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../hooks/useAuth";
import { useDialogA11y } from "../hooks/useDialogA11y";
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

function SessionFeed({ testIdPrefix = "feed-" }: { readonly testIdPrefix?: string } = {}) {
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
        <ApprovalCard key={approval.id} approval={approval} testIdPrefix={testIdPrefix} />
      ))}
      {decisions.map((decision) => (
        <DecisionCard key={decision.seq} decision={decision} />
      ))}
      {results.map((result) => (
        <ResultCard key={result.resultId} result={result} testIdPrefix={testIdPrefix} />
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

interface SlideOverDrawerProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly title: string;
  readonly closeLabel: string;
  readonly testId: string;
  readonly wrapperClassName?: string;
  readonly children: ReactNode;
}

function SlideOverDrawer({
  open,
  onClose,
  title,
  closeLabel,
  testId,
  wrapperClassName,
  children,
}: SlideOverDrawerProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogA11y({ open, onClose, dialogRef });

  if (!open) return null;

  const node = (
    <div
      className={cn(
        "fixed inset-0 z-40 flex justify-end bg-black/50 backdrop-blur-xs",
        wrapperClassName,
      )}
    >
      <button
        type="button"
        tabIndex={-1}
        aria-label={closeLabel}
        onClick={onClose}
        className="fixed inset-0 cursor-default bg-transparent"
      />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        data-testid={testId}
        className="relative z-10 w-80 max-w-[90vw] h-full bg-[var(--bg-elevated)] border-s border-[var(--border-primary)] p-4 overflow-y-auto shadow-2xl focus:outline-none"
      >
        <div className="flex items-center justify-between pb-3 mb-3 border-b border-[var(--border-primary)]">
          <h3 id={titleId} className="text-xs font-semibold uppercase text-[var(--text-primary)]">
            {title}
          </h3>
          <button
            type="button"
            onClick={onClose}
            aria-label={closeLabel}
            title={closeLabel}
            data-testid={`${testId}-close`}
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--text-tertiary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        {children}
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(node, document.body) : node;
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
  const approvals = useChatStore((s) => s.approvals);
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
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [contextStripOpen, setContextStripOpen] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 768 : true,
  );
  const moreMenuRef = useRef<HTMLDivElement>(null);

  const selectedResult = selectedResultId ? results.find((r) => r.resultId === selectedResultId) ?? null : null;

  useEffect(() => {
    connectSession();
    return () => disconnectSession();
  }, [connectSession, disconnectSession]);

  useEffect(() => {
    if (!moreMenuOpen) return;
    const handlePointerDown = (e: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMoreMenuOpen(false);
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleEsc);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleEsc);
    };
  }, [moreMenuOpen]);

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
      className={cn("h-dvh flex flex-col bg-[var(--bg-primary)] text-[var(--text-primary)] overflow-x-clip", isRtl && "font-sans")}
      dir={isRtl ? "rtl" : "ltr"}
      data-testid="chat-workspace"
    >
      {/* Two-Tier Responsive Header */}
      <header
        className="border-b border-[var(--border-primary)] shrink-0 bg-[var(--bg-elevated)]"
        data-testid="chat-header"
      >
        {/* Tier-1: Primary Controls (Logo + Title + Project + Run Status + Bell + Emergency Stop + More Menu) */}
        <div className="flex items-center gap-1 sm:gap-2 px-2 sm:px-4 min-h-12 py-0.5">
          <div className="flex items-center gap-2 min-w-0 shrink">
            <span className="w-7 h-7 rounded-lg bg-brand-600 text-white flex items-center justify-center shadow-md shrink-0">
              <Bot className="w-4 h-4" />
            </span>
            <div className="hidden sm:block min-w-0">
              <h1 className="text-sm font-semibold text-[var(--text-primary)] leading-tight truncate">
                {t("chat.workspace", "مساحة المحادثة الهندسية")}
              </h1>
              <p className="text-xs text-[var(--text-tertiary)] leading-tight truncate">
                {t("chat.subtitle", "دراسات الشبكة والحماية")} •{" "}
                <bdi dir="ltr">Rev: {activeRevision ?? (projectId ? "Active" : "—")}</bdi>
              </p>
            </div>
          </div>

          {/* Project Selector */}
          <div className="min-w-0 max-w-[100px] sm:max-w-[190px] shrink [&_button]:min-h-[44px] [&_button]:max-w-full [&_button]:px-1.5 sm:[&_button]:px-2.5 [&_button]:gap-1 sm:[&_button]:gap-2">
            <ProjectSelector />
          </div>

          {/* Running / Readiness Badge */}
          <span
            className={cn(
              "hidden lg:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border shrink-0 whitespace-nowrap",
              streamStatus === "streaming" || activeJob
                ? "bg-brand-500/15 border-brand-500/30 text-brand-400"
                : "bg-emerald-500/10 border-emerald-500/25 text-emerald-400",
            )}
            data-testid="header-run-status-badge"
          >
            <span
              className={cn(
                "w-2 h-2 rounded-full",
                streamStatus === "streaming" || activeJob
                  ? "bg-brand-400 animate-pulse"
                  : "bg-emerald-400",
              )}
            />
            <span>
              {activeJob
                ? `${t("chat.runningBadge", "قيد التنفيذ")} ${Math.round(activeJob.pct)}%`
                : streamStatus === "streaming"
                  ? t("chat.runningBadge", "قيد التنفيذ")
                  : t("chat.readyBadge", "جاهز")}
            </span>
          </span>

          {/* Tier-1 End Action Cluster (logical ms-auto works identically in RTL & LTR) */}
          <div className="ms-auto flex items-center gap-1 sm:gap-1.5 shrink-0">
            {/* Collapsible Tier-2 Context Strip Toggle (desktop bar; also in More menu on mobile) */}
            <button
              type="button"
              onClick={() => setContextStripOpen((prev) => !prev)}
              className="hidden sm:inline-flex items-center justify-center min-w-[44px] min-h-[44px] p-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              data-testid="toggle-context-strip-btn"
              aria-expanded={contextStripOpen}
              aria-label={t("chat.contextToggle", "Engineering Context Bar")}
              title={t("chat.contextToggle", "Engineering Context Bar")}
            >
              <ChevronDown
                className={cn(
                  "w-4 h-4 transition-transform duration-150",
                  contextStripOpen && "rotate-180",
                )}
              />
            </button>

            {/* Header Approvals Badge */}
            <button
              type="button"
              onClick={() => setMobileFeedOpen(true)}
              className="p-2 min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg border border-[var(--border-primary)] bg-[var(--bg-hover)] text-[var(--text-primary)] relative cursor-pointer"
              data-testid="approvals-header-badge"
              aria-live="polite"
              aria-label={t("chat.approvalsBellLabel", "Pending approvals ({{count}})", {
                count: approvals.length,
              })}
              title={t("chat.approvalsBellLabel", "Pending approvals ({{count}})", {
                count: approvals.length,
              })}
            >
              <Bell className="w-4 h-4" />
              {approvals.length > 0 && (
                <span className="absolute -top-1 -end-1 min-w-[18px] h-[18px] px-1 rounded-full bg-amber-500 text-xs font-bold text-black flex items-center justify-center">
                  {approvals.length}
                </span>
              )}
            </button>

            {/* Emergency Stop (Always visible & >=44x44 at every viewport) */}
            <div className="shrink-0 [&_button]:min-w-[44px] [&_button]:min-h-[44px] max-sm:[&_button]:px-2 max-sm:[&_button]:gap-1 [&_button]:whitespace-nowrap">
              <EmergencyStopButton />
            </div>

            {/* Overflow Menu ("⋯") for Secondary Tools, Drawers, Telemetry & Auth */}
            <div className="relative" ref={moreMenuRef}>
              <button
                type="button"
                onClick={() => setMoreMenuOpen((prev) => !prev)}
                className="min-w-[44px] min-h-[44px] p-2 flex items-center justify-center rounded-lg border border-[var(--border-primary)] bg-[var(--bg-hover)] text-[var(--text-primary)] cursor-pointer"
                data-testid="header-more-menu-btn"
                aria-haspopup="menu"
                aria-expanded={moreMenuOpen}
                aria-label={t("chat.moreMenu", "More actions")}
                title={t("chat.moreMenu", "More actions")}
              >
                <MoreHorizontal className="w-4 h-4" />
              </button>

              {moreMenuOpen && (
                <div
                  role="menu"
                  aria-label={t("chat.moreMenu", "More actions")}
                  className="absolute end-0 top-full mt-1.5 w-72 sm:w-80 max-w-[calc(100vw-1rem)] max-h-[min(75dvh,34rem)] overflow-y-auto rounded-xl border border-[var(--border-primary)] bg-[var(--bg-elevated)] shadow-2xl p-2 space-y-1.5 z-[var(--z-dropdown)]"
                  data-testid="header-more-menu-panel"
                >
                  {/* Mobile / Compact Telemetry & Context Strip Toggle */}
                  <div className="xl:hidden flex flex-col gap-2 p-2 rounded-lg bg-[var(--bg-card)] border border-[var(--border-secondary)]">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <IntegrationStatusPills />
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <TokenBudgetIndicator />
                    </div>
                  </div>

                  {/* Primary Session & Tool Actions (min-h-44px touch targets) */}
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      startNewSession();
                      setMoreMenuOpen(false);
                    }}
                    data-testid="new-session-btn"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center gap-2.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <Plus className="w-4 h-4 shrink-0" />
                    <span>{t("chat.newSession", "New Session")}</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      handleExportChat();
                      setMoreMenuOpen(false);
                    }}
                    data-testid="export-chat-btn"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center gap-2.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <Download className="w-4 h-4 shrink-0" />
                    <span>{t("chat.exportChat", "Export Chat")}</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setParamsOpen(true);
                      setMoreMenuOpen(false);
                    }}
                    data-testid="parameters-drawer-trigger"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center gap-2.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <Sliders className="w-4 h-4 shrink-0" />
                    <span>{t("chat.parameters", "Parameters")}</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setAiModalOpen(true);
                      setMoreMenuOpen(false);
                    }}
                    data-testid="ai-settings-trigger"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center gap-2.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <CogIcon className="w-4 h-4 shrink-0" />
                    <span>{t("chat.aiEngine", "AI Engine")}</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMobileFeedOpen((prev) => !prev);
                      setMoreMenuOpen(false);
                    }}
                    data-testid="toggle-feed-drawer"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center gap-2.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <History className="w-4 h-4 shrink-0" />
                    <span>{t("chat.sessionHistory", "Session History")}</span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMobileActivityOpen((prev) => !prev);
                      setMoreMenuOpen(false);
                    }}
                    data-testid="toggle-activity-drawer"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center justify-between gap-2 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] text-start cursor-pointer"
                  >
                    <span className="flex items-center gap-2.5">
                      <Activity className="w-4 h-4 shrink-0" />
                      <span>{t("chat.sessionActivity", "Session Activity")}</span>
                    </span>
                    {activeJobCount > 0 && (
                      <Badge variant="success" size="sm">
                        {activeJobCount}
                      </Badge>
                    )}
                  </button>

                  {/* Auto-Approve Session Control */}
                  <div className="p-2 rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-card)]">
                    <AutoApproveToggle />
                  </div>

                  {/* Beta Notice & Support */}
                  <div
                    className="flex items-start gap-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/25 text-xs text-amber-400"
                    data-testid="beta-capacity-badge"
                  >
                    <span className="w-2 h-2 mt-1.5 rounded-full bg-amber-400 animate-pulse shrink-0" />
                    <span>{t("chat.betaCapacity", "Controlled Limited Beta — Up to 8 concurrent engineering calculations")}</span>
                  </div>

                  <a
                    href="mailto:ahmdelbaz28@gmail.com"
                    role="menuitem"
                    className="w-full min-h-[44px] px-3 py-2 rounded-lg flex items-center text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
                    data-testid="support-channel-link"
                  >
                    {t("chat.support", "Support")} — <bdi dir="ltr" className="ms-1 font-mono">ahmdelbaz28@gmail.com</bdi>
                  </a>

                  {/* User Profile, Logout & Legacy Exit */}
                  {user && (
                    <div
                      className="pt-1.5 mt-1 border-t border-[var(--border-primary)] space-y-1"
                      data-testid="user-profile-badge"
                    >
                      <div
                        className="px-3 py-1 text-xs font-medium text-[var(--text-tertiary)] truncate"
                        title={user.email}
                      >
                        {user.name || user.email}
                      </div>
                      <Button
                        variant="ghost"
                        size="sm"
                        icon={LogOut}
                        onClick={() => {
                          setMoreMenuOpen(false);
                          void logout();
                        }}
                        className="w-full min-h-[44px] justify-start"
                        data-testid="chat-logout-btn"
                      >
                        {t("auth.logout", "Log out")}
                      </Button>
                    </div>
                  )}

                  {onExitToLegacy && (
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={ArrowLeft}
                      onClick={() => {
                        setMoreMenuOpen(false);
                        onExitToLegacy();
                      }}
                      className="w-full min-h-[44px] justify-start"
                      data-testid="exit-to-legacy"
                    >
                      {t("chat.legacyUi", "Legacy UI")}
                    </Button>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Tier-2: Collapsible Engineering Context Strip (Rev / Standard / Gateway / Session + Desktop Telemetry) */}
        {contextStripOpen && (
          <div
            className="hidden sm:flex items-center justify-between gap-3 px-4 py-0 bg-[var(--bg-input)] border-t border-[var(--border-secondary)] text-xs font-mono text-[var(--text-tertiary)] select-none overflow-hidden"
            data-testid="title-block-strip"
          >
            <div className="flex items-center gap-2.5 min-w-0 truncate">
              <div className="truncate">
                <span className="text-[var(--text-muted)]">{t("chat.project", "PROJECT")}:</span>{" "}
                <bdi dir="ltr" className="text-[var(--text-primary)] font-semibold">
                  {projectId || t("chat.unassigned", "UNASSIGNED")}
                </bdi>
              </div>
              <div className="h-3 w-px bg-[var(--border-primary)] shrink-0" />
              <div className="shrink-0">
                <span className="text-[var(--text-muted)]">{t("chat.revision", "REV")}:</span>{" "}
                <bdi dir="ltr" className="text-[var(--text-primary)]">
                  {activeRevision ?? (projectId ? "Active" : "—")}
                </bdi>
              </div>
              <div className="h-3 w-px bg-[var(--border-primary)] shrink-0 hidden lg:block" />
              <div className="hidden lg:block truncate">
                <span className="text-[var(--text-muted)]">{t("chat.standard", "STANDARD")}:</span>{" "}
                <bdi dir="ltr" className="text-emerald-500 font-semibold">
                  IEC 60909 / IEEE 1584 / IEEE 3002.2
                </bdi>
              </div>
              <div className="h-3 w-px bg-[var(--border-primary)] shrink-0 hidden xl:block" />
              <div className="hidden xl:block shrink-0">
                <span className="text-[var(--text-muted)]">{t("chat.gateway", "GATEWAY")}:</span>{" "}
                <span className="text-cyan-500 font-semibold">
                  {t("chat.dualControlEnforced", "DUAL-CONTROL ENFORCED")}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-2.5 shrink-0">
              {!moreMenuOpen && (
                <div className="hidden xl:flex items-center gap-2">
                  <IntegrationStatusPills />
                  <TokenBudgetIndicator />
                </div>
              )}
              <div className="shrink-0">
                <span className="text-[var(--text-muted)]">{t("chat.session", "SESSION")}:</span>{" "}
                <bdi dir="ltr" className="text-[var(--text-primary)]">
                  {sessionId ? sessionId.slice(0, 10) : "N/A"}…
                </bdi>
              </div>
            </div>
          </div>
        )}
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
              className="px-1.5 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] font-mono text-xs text-[var(--text-secondary)] shrink-0"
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
      <div className="flex flex-1 min-h-0 relative overflow-x-clip">
        {/* Chat Conversation Column (Highest Priority — Single Scroll Container) */}
        <section
          className="flex flex-col flex-1 min-w-0 min-h-0 h-full relative"
          data-testid="chat-conversation-column"
        >
          <MessageList className="flex-1 min-h-0" />
          <div className="shrink-0 bg-[var(--bg-primary)]" data-testid="chat-composer-dock">
            <div className="px-4 pb-1 text-xs text-[var(--text-tertiary)] flex items-center justify-between">
              <div>
                {t("chat.streamLabel", "Stream")}: <bdi dir="ltr" data-testid="stream-status-label" className="font-mono">{streamStatus}</bdi>
              </div>
              {streamStatus === "streaming" && (
                <span className="text-emerald-500 animate-pulse text-xs font-mono">
                  {t("chat.liveStreaming", "● Live Streaming Response…")}
                </span>
              )}
            </div>

            {/* Quick Actions Bar directly above MessageInput */}
            <QuickActionsBar />

            {/* Unified Input */}
            <MessageInput
              attachmentsEnabled={true}
              onOpenApprovalsDrawer={() => setMobileFeedOpen(true)}
            />
          </div>
        </section>

        {/* AutoViewPanel for SCADA, GIS, or SLD Grid Viewer */}
        <ErrorBoundary>
          <AutoViewPanel />
        </ErrorBoundary>

        {/* Static Sidebars for 2xl (>1500px) */}
        <aside className="hidden 2xl:flex flex-col w-72 border-s border-[var(--border-primary)] overflow-y-auto p-3 space-y-3 shrink-0 bg-[var(--bg-card)]">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-[var(--text-tertiary)]">
            {t("chat.sessionActivity", "Session Activity")}
          </h2>
          <SessionFeed testIdPrefix="aside-" />
        </aside>
        <aside className="hidden 2xl:flex flex-col w-80 border-l border-[var(--border-primary)] overflow-y-auto p-3 shrink-0 bg-[var(--bg-card)]">
          <ActivityDrawer />
        </aside>

        {/* Floating / Responsive Approvals & Activity Drawers */}
        <SlideOverDrawer
          open={mobileFeedOpen}
          onClose={() => setMobileFeedOpen(false)}
          title={t("chat.sessionActivity", "Session Activity")}
          closeLabel={t("chat.closePanel", "Close panel")}
          testId="mobile-feed-drawer"
        >
          <SessionFeed testIdPrefix="drawer-" />
        </SlideOverDrawer>

        <SlideOverDrawer
          open={mobileActivityOpen}
          onClose={() => setMobileActivityOpen(false)}
          title={t("chat.sessionStream", "Session Stream & Progress")}
          closeLabel={t("chat.closePanel", "Close panel")}
          testId="mobile-activity-drawer"
          wrapperClassName="2xl:hidden"
        >
          <ActivityDrawer />
        </SlideOverDrawer>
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
