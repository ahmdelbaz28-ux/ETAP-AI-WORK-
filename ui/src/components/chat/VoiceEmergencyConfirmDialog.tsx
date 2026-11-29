import { AlertTriangle } from "lucide-react";
import { useTranslation } from "react-i18next";

export interface VoiceEmergencyConfirmDialogProps {
  readonly open: boolean;
  readonly transcript?: string;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}

/**
 * Confirmation banner/dialog gating voice-triggered EMERGENCY_STOP unless repeated 2x <= 10s (V-05-2).
 */
export function VoiceEmergencyConfirmDialog({
  open,
  transcript,
  onConfirm,
  onCancel,
}: VoiceEmergencyConfirmDialogProps) {
  const { t } = useTranslation();

  if (!open) return null;

  return (
    <div
      role="alertdialog"
      aria-modal="false"
      data-testid="voice-emergency-confirm-dialog"
      className="mx-3 mb-2 px-3 py-2.5 rounded-lg border border-red-500/50 bg-red-500/10 text-xs flex flex-wrap items-center justify-between gap-2 shadow-sm"
    >
      <div className="flex items-center gap-2 min-w-0">
        <AlertTriangle className="w-4 h-4 text-red-500 shrink-0" />
        <div className="min-w-0">
          <p className="font-semibold text-red-700 dark:text-red-300">
            {t("voiceInput.confirmEmergencyTitle", "هل تريد تفعيل قاطع الطوارئ؟")}
          </p>
          <p className="text-[11px] text-red-600/80 dark:text-red-300/80 truncate">
            {t(
              "voiceInput.confirmEmergencyHint",
              "Say the emergency phrase twice within 10s or confirm below to activate the CUA kill switch.",
            )}
            {transcript ? ` — "${transcript}"` : ""}
          </p>
        </div>
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <button
          type="button"
          onClick={onCancel}
          data-testid="cancel-voice-emergency-stop"
          className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] font-medium cursor-pointer"
        >
          {t("common.cancel", "Cancel")}
        </button>
        <button
          type="button"
          onClick={onConfirm}
          data-testid="confirm-voice-emergency-stop"
          className="px-2.5 py-1 rounded bg-red-600 hover:bg-red-500 text-white font-semibold cursor-pointer"
        >
          {t("voiceInput.confirmEmergencyAction", "Activate Emergency Stop")}
        </button>
      </div>
    </div>
  );
}
