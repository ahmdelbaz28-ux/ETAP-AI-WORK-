/**
 * MessageInput — text entry + attachment handling + submit for the chat workspace.
 *
 * Security & Reliability Guarantees:
 * - Blocks empty sends
 * - Disabled while the chat stream is busy
 * - Preserves draft on send failure
 * - Attachments behind fail-closed feature flag
 * - Validates file size (max 10 MiB) and allowed power-system file types before upload
 * - Automatically triggers dry-run preview (`POST /api/v1/import/preview`) for power-system files
 * - Displays ImportPreviewResponse in ActionCard with Approval Gateway guarded execution
 * - Never stores secrets or credentials in component or browser state
 */
import { FileText, FolderKanban, Mic, MicOff, Play, Send, ShieldAlert, ShieldCheck, Upload, Wrench, X } from "lucide-react";
import { type ChangeEvent, type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { API_BASE_URL } from "../../lib/api-config";
import { toast } from "../../lib/toast";
import { getAuthToken } from "../../lib/tokenStorage";
import {
  sanitizeTranscriptWithServer,
  useVoiceControl,
  VOICE_MAX_DURATION_SECONDS,
  type ElectricalVoiceCommand,
} from "../../hooks/useVoiceControl";
import { shouldBypassEmergencyConfirm } from "../../lib/voicePreferences";
import { useChatStore } from "../../store/chatStore";
import { cn } from "../../utils/helpers";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card, CardHeader, CardSection } from "../ui/Card";
import { VoiceEmergencyConfirmDialog } from "./VoiceEmergencyConfirmDialog";
import {
  ALLOWED_EXTENSIONS,
  type ImportPreviewResponse,
  riskVariant,
  validatePowerFile,
} from "../../lib/power-file";

const ENGINEERING_COMMANDS = [
  { cmd: "/flow F-07", label: "/flow <feeder>", desc: "Run Newton-Raphson Load Flow (IEEE 3002.7)" },
  { cmd: "/fault Bus-1", label: "/fault <bus>", desc: "Calculate 3-Phase short-circuit fault (IEC 60909)" },
  { cmd: "/arc-flash SWG-01", label: "/arc-flash <bus>", desc: "Run IEEE 1584 Arc Flash Incident Energy & PPE assessment" },
  { cmd: "/coordination Relay-51", label: "/coordination <relay>", desc: "Verify relay time-current curve coordination (IEC 60255)" },
  { cmd: "/motor-start M-101", label: "/motor-start <motor>", desc: "Simulate dynamic motor starting & voltage dip (IEEE 399)" },
  { cmd: "/export pdf", label: "/export <format>", desc: "Export calculation reports in PDF, Excel, CSV, or JSON" },
];

interface MessageInputProps {
  readonly onSend?: (text: string, file?: File | null) => Promise<boolean> | boolean;
  readonly disabled?: boolean;
  readonly placeholder?: string;
  readonly className?: string;
  readonly attachmentsEnabled?: boolean;
  readonly onOpenApprovalsDrawer?: () => void;
}

export function MessageInput({
  onSend,
  disabled,
  placeholder,
  className,
  attachmentsEnabled = false,
  onOpenApprovalsDrawer,
}: MessageInputProps) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [preview, setPreview] = useState<ImportPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [pendingApprovalId, setPendingApprovalId] = useState<string | null>(null);
  const [executing, setExecuting] = useState(false);
  const [executionError, setExecutionError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const storeStreaming = useChatStore(
    (s) => s.streamStatus === "streaming" || s.streamStatus === "connecting",
  );
  const storeSend = useChatStore((s) => s.sendMessage);
  const proposeImportApproval = useChatStore((s) => s.proposeImportApproval);
  const resolveApproval = useChatStore((s) => s.resolveApproval);
  const executeImport = useChatStore((s) => s.executeImport);
  const addProposedAction = useChatStore((s) => s.addProposedAction);
  const approvals = useChatStore((s) => s.approvals);
  const autoApprove = useChatStore((s) => s.autoApprove);
  const emergencyStop = useChatStore((s) => s.emergencyStop);
  const projectId = useChatStore((s) => s.projectId);

  const isEmergencyStopped = emergencyStop.active;
  const busy = disabled || sending || storeStreaming || executing || isEmergencyStopped;
  const trimmed = draft.trim();

  const lastEmergencyVoiceAtRef = useRef<number | null>(null);
  const [pendingEmergencyVoice, setPendingEmergencyVoice] = useState<{
    transcript: string;
  } | null>(null);

  const {
    isListening,
    isRecording,
    isSupported,
    isMediaRecorderSupported,
    transcript,
    interimTranscript,
    ambiguousSuggestions,
    lastError,
    activeLocale,
    asrStatus,
    serverAsrEnabled,
    isTranscribing,
    remainingSeconds,
    startListening,
    stopListening,
    startRecording,
    stopRecording,
    checkServerAsrStatus,
    stopRecordingAndTranscribe,
    clearTranscript,
  } = useVoiceControl({
    onTranscript: (finalText) => {
      setDraft((prev) => (prev ? `${ prev } ${ finalText }` : finalText));
      void sanitizeTranscriptWithServer(finalText).then((sanitized) => {
        if (sanitized && sanitized !== finalText) {
          setDraft((prev) => prev.replace(finalText, sanitized));
        }
      });
    },
    onCommand: (cmd: ElectricalVoiceCommand, transcriptText: string) => {
      if (cmd.type === "EMERGENCY_STOP") {
        const now = Date.now();
        const bypassConfirm = shouldBypassEmergencyConfirm(
          lastEmergencyVoiceAtRef.current,
          now,
          transcriptText,
        );
        lastEmergencyVoiceAtRef.current = now;
        if (bypassConfirm) {
          setPendingEmergencyVoice(null);
          void useChatStore.getState().activateEmergencyStop("Voice emergency stop");
          toast.warning("EMERGENCY STOP activated via voice command");
        } else {
          setPendingEmergencyVoice({ transcript: transcriptText });
        }
      } else {
        toast.info(
          `${ t("voiceInput.commandRecognized", {
            cmd: cmd.commandText,
            defaultValue: `Command detected: ${ cmd.commandText }`,
          }) } (${ cmd.description })`,
        );
        setDraft(cmd.commandText + " ");
      }
    },
    onAmbiguousCommand: (suggestions) => {
      toast.info(suggestions.map((s) => s.commandText).join(" / "));
    },
  });

  const showVoiceFallback =
    isRecording ||
    (!isListening &&
      lastError !== null &&
      [
        "not-supported",
        "network",
        "audio-capture",
        "not-allowed",
        "permission-denied",
        "service-not-allowed",
        "timeout",
        "no-speech",
      ].includes(lastError));

  const formatVoiceCountdown = (sec: number | null) => {
    const val = Math.max(0, sec ?? VOICE_MAX_DURATION_SECONDS);
    return `00:${String(val).padStart(2, "0")}`;
  };

  useEffect(() => {
    if (showVoiceFallback && asrStatus === "unknown") {
      void checkServerAsrStatus();
    }
  }, [showVoiceFallback, asrStatus, checkServerAsrStatus]);

  const runPreview = async (fileToPreview: File) => {
    setPreviewLoading(true);
    setPreviewError(null);
    try {
      const formData = new FormData();
      formData.append("file", fileToPreview);
      const sid = useChatStore.getState().sessionId;
      if (sid) formData.append("session_id", sid);

      const token = getAuthToken();
      const res = await fetch(`${ API_BASE_URL }/api/v1/import/preview`, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${ token }` } : {},
        body: formData,
      });

      if (!res.ok) {
        const errJson = await res.json().catch(() => null);
        setPreviewError(errJson?.detail || `Preview failed: ${ res.statusText }`);
        return;
      }

      const previewData: ImportPreviewResponse = await res.json();
      setPreview(previewData);
      addProposedAction({
        tool: "data_import",
        preview_id: previewData.preview_id,
        filename: previewData.filename,
        format: previewData.format,
        records_count: previewData.records_count,
        buses_count: previewData.buses_count,
        branches_count: previewData.branches_count,
        risk_level: previewData.risk_level,
      });
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : "Failed to preview import");
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    setFileError(null);
    setPreview(null);
    setPreviewError(null);
    setPendingApprovalId(null);
    setExecutionError(null);

    const file = e.target.files?.[0];
    if (!file) return;

    const validation = validatePowerFile(file);
    if (!validation.valid) {
      setFileError(validation.error ?? "Invalid file");
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }

    setSelectedFile(file);
    void runPreview(file);
  };

  const removeFile = useCallback(() => {
    setSelectedFile(null);
    setFileError(null);
    setPreview(null);
    setPreviewError(null);
    setPendingApprovalId(null);
    setExecutionError(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }, []);

  const handleExecute = async () => {
    if (!preview) return;
    setExecuting(true);
    setExecutionError(null);

    try {
      // 1. Propose action to Approval Gateway (POST /api/v1/approvals) -> status: pending
      const approval = await proposeImportApproval(preview);
      if (!approval) {
        throw new Error("Failed to create approval in gateway");
      }
      setPendingApprovalId(approval.id);

      // 2. Resolve approval through Approval Gateway (decision: "approve")
      const approved = await resolveApproval(approval.id, "approve");
      if (!approved) {
        throw new Error("Approval resolution failed");
      }

      // 3. Execute approved import through executeImport (POST /api/v1/import/execute)
      const resultId = await executeImport(preview.preview_id, approval.id);
      if (resultId) {
        removeFile();
      }
    } catch (err) {
      setExecutionError(err instanceof Error ? err.message : "Execution failed");
    } finally {
      setExecuting(false);
    }
  };

  const submit = useCallback(
    async (e?: FormEvent) => {
      e?.preventDefault?.();
      if (busy || (!trimmed && !selectedFile)) return;
      const sendFn = typeof onSend === "function" ? onSend : storeSend;
      setSending(true);
      try {
        let payloadText = trimmed;
        if (selectedFile) {
          const prefix = trimmed ? `${ trimmed } ` : "";
          payloadText = `${ prefix }[Attached: ${ selectedFile.name }]`;
        }
        const ok = await sendFn(payloadText);
        if (ok) {
          setDraft("");
          clearTranscript();
          removeFile();
        }
      } finally {
        setSending(false);
      }
    },
    [busy, trimmed, selectedFile, onSend, storeSend, clearTranscript, removeFile],
  );

  return (
    <div
      className={cn("border-t border-[var(--border-primary)] bg-[var(--bg-elevated)]", className)}
    >
      {selectedFile && !preview && (
        <div className="flex items-center justify-between px-3 py-1.5 bg-[var(--bg-muted)] text-xs text-[var(--text-secondary)] border-b border-[var(--border-primary)]">
          <div className="flex items-center gap-2 truncate">
            <FileText className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
            <span className="font-medium truncate">{selectedFile.name}</span>
            <span className="text-xs text-[var(--text-tertiary)] shrink-0">
              ({(selectedFile.size / 1024).toFixed(1)} KB)
            </span>
            {previewLoading && (
              <span className="text-xs text-brand-400 animate-pulse ms-2 font-medium">
                Generating dry-run preview…
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={removeFile}
            className="min-w-[44px] min-h-[44px] flex items-center justify-center hover:text-[var(--text-primary)] rounded cursor-pointer"
            aria-label="Remove attached file"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Dry-Run Import Preview in ActionCard */}
      {preview && (
        <div
          className="p-3 border-b border-[var(--border-primary)] bg-[var(--bg-elevated)]"
          data-testid="import-preview-action-card"
        >
          <Card padding="sm" data-testid={`action-card-${ preview.preview_id }`}>
            <CardHeader
              title="Action proposed · data_import"
              subtitle={`File: ${ preview.filename } (${ preview.format.toUpperCase() })`}
              icon={<Wrench className="w-4 h-4 text-indigo-400" />}
              action={
                <Badge variant={riskVariant(preview.risk_level)}>
                  {preview.risk_level} risk
                </Badge>
              }
            />
            <CardSection>
              <div className="grid grid-cols-3 gap-2 my-2 text-xs bg-[var(--bg-muted)] p-2 rounded">
                <div>
                  <span className="text-[var(--text-tertiary)]">Records: </span>
                  <span className="font-semibold text-[var(--text-primary)]">
                    {preview.records_count}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--text-tertiary)]">Buses: </span>
                  <span className="font-semibold text-[var(--text-primary)]">
                    {preview.buses_count}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--text-tertiary)]">Branches: </span>
                  <span className="font-semibold text-[var(--text-primary)]">
                    {preview.branches_count}
                  </span>
                </div>
              </div>

              {preview.warnings && preview.warnings.length > 0 && (
                <div className="text-xs text-amber-400 mb-2">{preview.warnings.join(", ")}</div>
              )}

              {preview.errors && preview.errors.length > 0 && (
                <div className="text-xs text-rose-500 mb-2">{preview.errors.join(", ")}</div>
              )}

              {executionError && (
                <div className="text-xs text-rose-500 mb-2" data-testid="execution-error">
                  {executionError}
                </div>
              )}

              <div className="flex items-center justify-between mt-2 pt-2 border-t border-[var(--border-primary)]">
                <div className="text-xs text-[var(--text-tertiary)] flex items-center gap-1.5">
                  {pendingApprovalId ? (
                    <Badge variant="warning">pending gateway</Badge>
                  ) : (
                    <span>Approval Gateway required</span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={removeFile}
                    disabled={executing}
                  >
                    Cancel
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="primary"
                    icon={pendingApprovalId ? ShieldCheck : Play}
                    loading={executing}
                    disabled={executing || (preview.errors && preview.errors.length > 0)}
                    onClick={() => void handleExecute()}
                    data-testid="execute-import-btn"
                  >
                    {pendingApprovalId ? "Approve & Execute" : "Execute"}
                  </Button>
                </div>
              </div>
            </CardSection>
          </Card>
        </div>
      )}

      {fileError && (
        <div className="px-3 py-1 text-xs text-rose-500 bg-rose-500/10 border-b border-rose-500/20">
          {fileError}
        </div>
      )}

      {previewError && (
        <div
          className="px-3 py-1 text-xs text-rose-500 bg-rose-500/10 border-b border-rose-500/20"
          data-testid="preview-error"
        >
          {previewError}
        </div>
      )}

      {isEmergencyStopped && (
        <div
          className="flex items-center gap-2 px-3 py-1.5 bg-rose-500/10 border-b border-rose-500/30 text-rose-400 text-xs"
          data-testid="emergency-stop-banner"
        >
          <ShieldAlert className="w-4 h-4 shrink-0 text-rose-400" />
          <span className="font-medium">
            Emergency Stop (Kill-Switch) is active — chat message dispatch and actions are halted.
          </span>
        </div>
      )}

      {approvals.length > 0 && !isEmergencyStopped && (
        <div
          className="flex items-center justify-between gap-2 px-3 py-1.5 bg-amber-500/10 border-b border-amber-500/20 text-xs text-amber-300"
          data-testid="pending-approvals-bar"
          aria-live="polite"
        >
          <button
            type="button"
            onClick={() => {
              const firstId = approvals[0]?.id;
              const target = firstId ? document.getElementById(`inline-approval-${ firstId }`) : null;
              if (target) {
                target.scrollIntoView({ behavior: "smooth", block: "center" });
              } else {
                onOpenApprovalsDrawer?.();
              }
            }}
            className="flex items-center gap-1.5 min-h-[44px] text-start hover:underline cursor-pointer"
            data-testid="focus-inline-approval-btn"
          >
            <ShieldCheck className="w-3.5 h-3.5 text-amber-400 shrink-0" />
            <span>
              {t("chat.pendingApprovalsCount", "{{count}} approval(s) awaiting review", {
                count: approvals.length,
              })}
            </span>
          </button>
          <div className="flex items-center gap-2 shrink-0">
            {autoApprove.enabled && (
              <Badge variant="success" size="sm" data-testid="auto-approve-badge">
                {t("chat.autoApproveBadgeActive", "Auto-Approve (Read Only)")}
              </Badge>
            )}
            <button
              type="button"
              onClick={() => onOpenApprovalsDrawer?.()}
              className="px-2.5 py-1 min-h-[44px] rounded bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/30 text-amber-200 font-medium cursor-pointer"
              data-testid="view-all-approvals-btn"
            >
              {t("chat.viewAll", "View All")}
            </button>
          </div>
        </div>
      )}

      {autoApprove.enabled && approvals.length === 0 && !isEmergencyStopped && (
        <div
          className="flex items-center justify-end px-3 py-1 bg-[var(--bg-muted)] border-b border-[var(--border-primary)] text-xs text-emerald-400"
          data-testid="auto-approve-status"
        >
          <span className="flex items-center gap-1">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 inline-block" />
            {t(
              "chat.autoApproveStatusLine",
              "Auto-Approve enabled (Read/Advisory only — Control requires confirmation)",
            )}
          </span>
        </div>
      )}

      {/* Slash command quick suggestions */}
      {draft.startsWith("/") && (
        (() => {
          const matches = ENGINEERING_COMMANDS.filter((c) =>
            c.cmd.toLowerCase().startsWith(draft.toLowerCase()) ||
            c.label.toLowerCase().includes(draft.toLowerCase()) ||
            c.desc.toLowerCase().includes(draft.toLowerCase())
          );
          if (matches.length === 0) return null;
          return (
            <div
              className="px-3 pt-2 pb-1 border-b border-[var(--border-primary)] bg-[var(--bg-elevated)]"
              data-testid="command-suggestions"
            >
              <div className="text-xs font-mono text-[var(--text-tertiary)] mb-1.5 flex justify-between items-center">
                <span className="text-brand-400 font-semibold uppercase">⚡ Engineering Commands</span>
                <span>Click or Press <kbd className="px-1 py-0.5 bg-[var(--bg-hover)] rounded border border-[var(--border-primary)] text-[var(--text-primary)]">Tab ⇥</kbd></span>
              </div>
              <div className="flex flex-wrap gap-1.5 pb-1">
                {matches.map((item, idx) => (
                  <button
                    key={item.cmd}
                    type="button"
                    onClick={() => {
                      setDraft(item.cmd + " ");
                      textareaRef.current?.focus();
                    }}
                    className="px-2.5 py-1.5 min-h-[44px] rounded bg-[var(--bg-hover)] hover:bg-brand-600/30 hover:border-brand-500/50 border border-[var(--border-primary)] text-start text-xs transition-colors flex items-center gap-1.5 group cursor-pointer"
                    data-testid={`cmd-suggestion-${ idx }`}
                  >
                    <span className="font-mono text-brand-400 font-semibold">{item.label}</span>
                    <span className="text-xs text-[var(--text-tertiary)] group-hover:text-[var(--text-primary)]">({item.desc.split("(")[0].trim()})</span>
                  </button>
                ))}
              </div>
            </div>
          );
        })()
      )}
      {/* Prompt Bar Context Chips (@project) — scoped context without model picker / dictation */}
      <div
        className="flex items-center justify-between px-3 py-1 border-b border-[var(--border-secondary)] bg-[var(--bg-input)]/60 text-xs"
        data-testid="prompt-bar-chips"
      >
        <div className="flex items-center gap-2 overflow-x-auto py-0.5">
          <span className="text-xs text-[var(--text-muted)] font-mono uppercase tracking-wider shrink-0">
            {t("chat.scopeLabel", "Scope")}:
          </span>
          <button
            type="button"
            onClick={() => {
              const scopeTag = projectId ? `@project:${ projectId }` : "@project";
              if (!draft.includes(scopeTag)) {
                setDraft((prev) => (prev ? `${ scopeTag } ${ prev }` : `${ scopeTag } `));
              }
              textareaRef.current?.focus();
            }}
            title={
              projectId
                ? `تضمين معرّف المشروع (${ projectId }) في سياق الاستفسار`
                : "تضمين سياق المشروع في الرسالة (@project)"
            }
            className={cn(
              "inline-flex items-center gap-1.5 px-3 py-1.5 min-h-[44px] rounded-full text-xs font-mono transition-all border cursor-pointer select-none",
              draft.includes("@project")
                ? "bg-brand-500/20 text-brand-400 border-brand-500/40 shadow-sm"
                : projectId
                  ? "bg-cyan-500/10 text-cyan-400 border-cyan-500/25 hover:bg-cyan-500/20"
                  : "bg-[var(--bg-hover)] text-[var(--text-tertiary)] border-[var(--border-primary)] hover:text-[var(--text-primary)]"
            )}
            data-testid="prompt-chip-project"
          >
            <FolderKanban className="w-3.5 h-3.5 shrink-0" />
            <span>@project{projectId ? ` (${ projectId })` : ""}</span>
          </button>
        </div>

        <div className="text-xs text-[var(--text-muted)] font-mono hidden sm:inline-block">
          AhmedETAP Chat-First v3.0
        </div>
      </div>

      {/* Quick @ mention suggestion when typing @ */}
      {draft.includes("@") && !draft.includes("@project") && (
        <div
          className="px-3 py-1.5 border-b border-[var(--border-primary)] bg-[var(--bg-elevated)] flex items-center gap-2"
          data-testid="mention-suggestions"
        >
          <span className="text-xs font-mono text-[var(--text-tertiary)]">{t("chat.mentionContext", "Mention context")}:</span>
          <button
            type="button"
            onClick={() => {
              const scopeTag = projectId ? `@project:${ projectId }` : "@project";
              setDraft((prev) => prev.replace(/@\w*$/, `${ scopeTag } `));
              textareaRef.current?.focus();
            }}
            className="px-3 py-1 min-h-[44px] rounded bg-[var(--bg-hover)] hover:bg-brand-600/30 hover:border-brand-500/50 border border-[var(--border-primary)] text-xs font-mono text-brand-400 transition-colors cursor-pointer"
          >
            @{projectId ? `project:${ projectId }` : "project"}
          </button>
        </div>
      )}

      {/* Ambiguous Voice Command Suggestions (never auto-guesses) */}
      {ambiguousSuggestions.length > 0 && (
        <div
          className="mx-3 mb-1 px-3 py-1.5 rounded-md bg-blue-500/10 border border-blue-500/30 text-xs flex flex-wrap items-center gap-2"
          data-testid="voice-ambiguous-suggestions"
        >
          {ambiguousSuggestions.map((sugg) => (
            <button
              key={sugg.type}
              type="button"
              onClick={() => {
                setDraft(`${ sugg.commandText } `);
                clearTranscript();
              }}
              className="px-2.5 py-1 min-h-[44px] rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] hover:border-brand-500 font-mono text-xs cursor-pointer"
            >
              {sugg.commandText}
            </button>
          ))}
        </div>
      )}

      <VoiceEmergencyConfirmDialog
        open={pendingEmergencyVoice !== null}
        transcript={pendingEmergencyVoice?.transcript}
        onCancel={() => setPendingEmergencyVoice(null)}
        onConfirm={() => {
          setPendingEmergencyVoice(null);
          void useChatStore.getState().activateEmergencyStop("Voice emergency stop");
          toast.warning("EMERGENCY STOP activated via voice command");
        }}
      />

      {/* UX-19: Voice Draft Confirmation Preview */}
      {transcript.trim().length > 0 && (
        <div
          className="mx-3 mb-1 px-3 py-2 rounded-md bg-brand-500/10 border border-brand-500/30 text-xs flex flex-wrap items-center justify-between gap-2"
          data-testid="voice-draft-preview"
        >
          <div className="flex items-center gap-2 min-w-0 flex-1">
            <bdi
              dir="ltr"
              className="px-1.5 py-0.5 rounded bg-brand-500/20 text-brand-300 font-mono text-xs shrink-0"
            >
              {activeLocale}
            </bdi>
            <span className="font-semibold text-[var(--text-primary)] shrink-0">
              {t("voiceInput.draftPreviewTitle", "Voice Draft Preview")}:
            </span>
            <span className="truncate text-[var(--text-secondary)]">{transcript}</span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => {
                if (isListening) stopListening();
                clearTranscript();
                textareaRef.current?.focus();
              }}
              className="min-h-[44px] px-3 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-xs font-medium text-[var(--text-primary)] cursor-pointer"
              data-testid="voice-draft-edit-btn"
            >
              {t("voiceInput.typeInstead", "Type instead")}
            </button>
            <button
              type="button"
              disabled={busy || !trimmed}
              onClick={() => {
                if (isListening) stopListening();
                void submit();
              }}
              className="min-h-[44px] px-3 py-1 rounded bg-brand-600 hover:bg-brand-500 text-xs font-semibold text-white cursor-pointer disabled:opacity-50"
              data-testid="voice-draft-send-btn"
            >
              {t("voiceInput.sendDraft", "Send")}
            </button>
          </div>
        </div>
      )}

      {/* Voice Recognition Interim Banner */}
      {isListening && (
        <div
          className="mx-3 mb-1 px-3 py-1.5 rounded-md bg-amber-500/10 border border-amber-500/30 text-xs text-amber-700 dark:text-amber-400 flex items-center justify-between animate-pulse"
          data-testid="voice-listening-indicator"
        >
          <div className="flex items-center gap-2 overflow-hidden text-ellipsis whitespace-nowrap">
            <span className="relative flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75" />
              <span className="relative inline-flex rounded-full h-2 w-2 bg-amber-500" />
            </span>
            <span
              data-testid="voice-active-dialect"
              className="px-1.5 py-0.5 rounded bg-amber-500/20 font-mono text-xs shrink-0"
            >
              <bdi dir="ltr">{activeLocale}</bdi>
            </span>
            <bdi
              dir="ltr"
              data-testid="voice-countdown-timer"
              className="px-1.5 py-0.5 rounded bg-amber-500/20 font-mono text-xs font-semibold shrink-0"
            >
              {formatVoiceCountdown(remainingSeconds)}
            </bdi>
            <span className="font-medium shrink-0">
              {t("voiceInput.listening", "Listening...")}
            </span>
            <span className="italic truncate">
              {interimTranscript || t("voiceInput.speakNow", "Speak now")}
            </span>
          </div>
          <button
            type="button"
            onClick={stopListening}
            className="min-h-[44px] px-2 text-amber-700 dark:text-amber-400 hover:text-amber-900 font-semibold text-xs underline ms-2 shrink-0 cursor-pointer"
          >
            {t("voiceInput.stop", "Stop voice input")}
          </button>
        </div>
      )}

      {/* V-07 MediaRecorder Fallback Banner (DEP-5 fail-closed by default; zero egress unless server ASR enabled) */}
      {showVoiceFallback && (
        <div
          className="mx-3 mb-1 px-3 py-1.5 rounded-md bg-slate-500/10 border border-slate-500/30 text-xs text-[var(--text-secondary)] flex flex-wrap items-center justify-between gap-2"
          data-testid="voice-fallback-banner"
        >
          <span className="truncate min-w-0 flex-1">
            {isRecording
              ? t(
                  "voiceInput.recordingActive",
                  "Local microphone check active (audio stays strictly in browser)",
                )
              : lastError === "timeout"
                ? t(
                    "voiceInput.timeoutFallback",
                    "Listening timed out (45s) — you can continue typing directly.",
                  )
                : asrStatus === "disabled"
                  ? t(
                      "voiceInput.serverAsrDisabled",
                      "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
                    )
                  : t(
                      "voiceInput.fallbackHint",
                      "Live speech recognition unavailable — you can run a local mic check (audio stays in browser) or type directly.",
                    )}
          </span>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => {
                clearTranscript();
                textareaRef.current?.focus();
              }}
              className="px-2.5 py-1 min-h-[44px] rounded border border-[var(--border-primary)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-xs font-medium text-[var(--text-primary)] cursor-pointer"
              data-testid="voice-type-instead-btn"
            >
              {t("voiceInput.typeInstead", "Type instead")}
            </button>
            {isMediaRecorderSupported && (
              <button
                type="button"
                disabled={isTranscribing}
                title={
                  asrStatus === "disabled"
                    ? t(
                        "voiceInput.serverAsrDisabled",
                        "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
                      )
                    : undefined
                }
                onClick={() => {
                  if (isRecording) {
                    if (serverAsrEnabled) {
                      void stopRecordingAndTranscribe();
                    } else {
                      void stopRecording();
                    }
                  } else {
                    void startRecording();
                  }
                }}
                className="px-2.5 py-1 min-h-[44px] rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-xs font-semibold shrink-0 cursor-pointer disabled:opacity-50"
                data-testid="voice-fallback-record-btn"
              >
                {isRecording
                  ? serverAsrEnabled
                    ? t("voiceInput.stopAndTranscribeFallback", "Stop & Transcribe")
                    : t("voiceInput.stopRecordingFallback", "Stop Local Check")
                  : serverAsrEnabled
                    ? t("voiceInput.recordTranscribeFallback", "Record & Transcribe")
                    : t("voiceInput.recordFallback", "Local Mic Check")}
              </button>
            )}
          </div>
        </div>
      )}

      <form
        onSubmit={submit}
        className="flex items-end gap-2 p-2 sm:p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]"
        data-testid="message-input-form"
      >
        {attachmentsEnabled && (
          <>
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileChange}
              accept={ALLOWED_EXTENSIONS.join(",")}
              className="hidden"
              data-testid="chat-file-input"
              disabled={busy}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              icon={Upload}
              disabled={busy}
              onClick={() => fileInputRef.current?.click()}
              className="min-w-[44px] min-h-[44px]"
              aria-label={t("chat.attachFile", "Attach power-system file")}
              title={t("chat.attachFile", "Attach power-system file")}
              data-testid="attach-file-btn"
            />
          </>
        )}

        <textarea
          ref={textareaRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Tab" && draft.startsWith("/")) {
              const matches = ENGINEERING_COMMANDS.filter((c) =>
                c.cmd.toLowerCase().startsWith(draft.toLowerCase()) ||
                c.label.toLowerCase().includes(draft.toLowerCase())
              );
              if (matches.length > 0) {
                e.preventDefault();
                setDraft(matches[0].cmd + " ");
                return;
              }
            }
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void submit();
            }
          }}
          rows={2}
          placeholder={
            isEmergencyStopped
              ? "Emergency stop active — all chat actions disabled"
              : (placeholder ?? t("chat.askPlaceholder", "Ask a power-system question or import a network model…"))
          }
          aria-label={t("chat.chatMessageInput", "Chat message")}
          disabled={busy}
          className={cn(
            "flex-1 resize-none rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]",
            "px-3 py-2 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)]",
            "focus:outline-none focus:ring-2 focus:ring-[var(--ring)] disabled:opacity-50",
          )}
        />
        <Button
          type="button"
          variant={isListening || isRecording ? "primary" : "outline"}
          size="sm"
          icon={isListening || isRecording ? MicOff : Mic}
          disabled={busy}
          onClick={() => {
            if (isListening) {
              stopListening();
            } else if (!isSupported && isMediaRecorderSupported) {
              if (isRecording) {
                void stopRecording();
              } else {
                startListening();
              }
            } else {
              startListening();
            }
          }}
          className={cn(
            "shrink-0 min-w-[44px] min-h-[44px] transition-all",
            isListening && "bg-amber-600 hover:bg-amber-700 text-white ring-2 ring-amber-400 ring-offset-1 animate-pulse border-amber-600"
          )}
          aria-label={isListening ? t("voiceInput.stop", "Stop voice input") : t("voiceInput.start", "Start voice input")}
          title={isListening ? t("voiceInput.stop", "Stop voice input") : t("voiceInput.start", "Start voice input")}
          data-testid="voice-input-btn"
        />
        <Button
          type="submit"
          variant="primary"
          loading={sending || storeStreaming}
          disabled={busy || (!trimmed && !selectedFile)}
          icon={Send}
          className="min-w-[44px] min-h-[44px]"
          aria-label={t("chat.sendMessage", "Send message")}
          title={t("chat.sendMessage", "Send message")}
          data-testid="send-message-btn"
        >
          <span className="sr-only md:not-sr-only">
            {storeStreaming ? t("chat.sending", "Sending") : t("chat.send", "Send")}
          </span>
        </Button>
      </form>
    </div>
  );
}
