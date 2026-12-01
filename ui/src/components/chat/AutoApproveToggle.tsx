/**
 * AutoApproveToggle — per-session auto-approval reflector.
 *
 * The UI NEVER grants approval itself. This toggle only mirrors the backend
 * decision (PUT /api/v1/session/auto-approve) and demands an explicit
 * confirmation before changing state. A disabled state while the backend
 * request is in flight prevents stale/local flips.
 */
import { AlertTriangle, Loader2, ShieldAlert } from "lucide-react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { useChatStore } from "../../store/chatStore";
import { Button } from "../ui/Button";
import { Modal } from "../ui/Modal";
import { Toggle } from "../ui/Toggle";

export function AutoApproveToggle() {
  const { t } = useTranslation();
  const { enabled, loading, error } = useChatStore((s) => s.autoApprove);
  const setAutoApprove = useChatStore((s) => s.setAutoApprove);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [pendingValue, setPendingValue] = useState(false);

  const requestChange = useCallback(
    (next: boolean) => {
      setPendingValue(next);
      setConfirmOpen(true);
    },
    [],
  );

  const confirm = useCallback(async () => {
    setConfirmOpen(false);
    await setAutoApprove(pendingValue);
  }, [pendingValue, setAutoApprove]);

  return (
    <div className="flex flex-col gap-1.5" data-testid="auto-approve-toggle">
      <div className="flex items-center gap-2">
        <Toggle
          checked={enabled}
          onChange={requestChange}
          disabled={loading}
          label={t("chat.autoApproveLabel", "Auto-approve read actions")}
          description={
            enabled
              ? t(
                "chat.autoApproveEnabledDesc",
                "Applies only to read and advisory tools; control actions always require explicit confirmation.",
              )
              : t("chat.autoApproveDisabledDesc", "Each action requires explicit approval.")
          }
        />
        {loading && (
          <Loader2
            className="w-4 h-4 animate-spin text-[var(--text-muted)]"
            aria-label={t("chat.autoApproveUpdating", "Updating")}
          />
        )}
      </div>

      {error && (
        <p className="text-xs text-red-400 inline-flex items-center gap-1">
          <AlertTriangle className="w-3.5 h-3.5" />
          {error}
        </p>
      )}

      <Modal
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        title={t("chat.autoApproveConfirmTitle", "Confirm auto-approve change")}
        subtitle={
          pendingValue
            ? t("chat.autoApproveEnabling", "Enabling")
            : t("chat.autoApproveDisabling", "Disabling")
        }
        footer={
          <>
            <Button
              variant="secondary"
              className="min-h-[44px]"
              onClick={() => setConfirmOpen(false)}
            >
              {t("common.cancel", "Cancel")}
            </Button>
            <Button
              variant={pendingValue ? "danger" : "secondary"}
              className="min-h-[44px]"
              icon={ShieldAlert}
              onClick={confirm}
              data-testid="confirm-auto-approve"
            >
              {t("chat.autoApproveConfirmBtn", "Confirm")}
            </Button>
          </>
        }
      >
        <p className="text-sm text-[var(--text-secondary)]">
          {pendingValue
            ? t(
              "chat.autoApproveEnableWarning",
              "Enabling auto-approve applies only to eligible read and advisory tools; SCADA/CUA control actions never execute silently and require explicit self-confirmation.",
            )
            : t(
              "chat.autoApproveDisableNote",
              "Disabling auto-approve means every action will require explicit approval again.",
            )}
        </p>
      </Modal>
    </div>
  );
}