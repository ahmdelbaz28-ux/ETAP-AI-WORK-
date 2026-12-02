import { AlertTriangle, CheckCircle2, Lock, RotateCcw, Save, Sliders, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useDialogA11y } from "../../hooks/useDialogA11y";
import { request } from "../../lib/api";
import { useChatStore } from "../../store/chatStore";
import { cn } from "../../utils/helpers";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";

export interface SolverParams {
  convergence_tolerance: number;
  max_iterations: number;
  [key: string]: unknown;
}

const DEFAULTS: SolverParams = {
  convergence_tolerance: 1e-5,
  max_iterations: 50,
};

interface ParametersDrawerProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly projectId?: string | null;
}

export function ParametersDrawer({ open, onClose, projectId: propProjectId }: ParametersDrawerProps) {
  const { t } = useTranslation();
  const storeProjectId = useChatStore((s) => s.projectId);
  const streamStatus = useChatStore((s) => s.streamStatus);
  const isExecuting = streamStatus === "streaming" || streamStatus === "connecting";
  const targetProject = propProjectId ?? storeProjectId ?? "";

  const [params, setParams] = useState<SolverParams>(DEFAULTS);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedSuccess, setSavedSuccess] = useState(false);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [usingDefaults, setUsingDefaults] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);

  useDialogA11y({ open, onClose, dialogRef });

  const fetchParams = useCallback(async () => {
    setLoading(true);
    setFetchError(null);
    try {
      const url = targetProject
        ? `/api/v1/studies/parameters/${ encodeURIComponent(targetProject) }`
        : "/api/v1/studies/parameters";
      const res = await request<SolverParams>(url);
      if (res) {
        setParams({
          ...res,
          convergence_tolerance: res.convergence_tolerance ?? DEFAULTS.convergence_tolerance,
          max_iterations: res.max_iterations ?? DEFAULTS.max_iterations,
        });
        setUsingDefaults(false);
      }
    } catch (err) {
      const msg = err instanceof Error && err.message ? err.message : String(err);
      setParams(DEFAULTS);
      setUsingDefaults(true);
      setFetchError(msg || "Failed to load saved project parameters");
    } finally {
      setLoading(false);
    }
  }, [targetProject]);

  useEffect(() => {
    if (!open) return;
    void fetchParams();
  }, [open, fetchParams]);

  const handleSave = async () => {
    if (isExecuting) return;
    setSaving(true);
    setError(null);
    setSavedSuccess(false);
    try {
      const url = targetProject
        ? `/api/v1/studies/parameters/${ encodeURIComponent(targetProject) }`
        : "/api/v1/studies/parameters";
      await request<SolverParams>(url, {
        method: "PUT",
        body: JSON.stringify(params),
      });
      setSavedSuccess(true);
      setTimeout(() => setSavedSuccess(false), 3000);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (msg.includes("422") || msg.includes("acceleration_factor")) {
        setError("معامل ملغي — acceleration_factor محذوف من النظام (Deprecated parameter)");
      } else {
        setError(msg || "Failed to update solver parameters");
      }
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    if (isExecuting) return;
    setParams(DEFAULTS);
  };

  if (!open) return null;

  const drawerContent = (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      data-testid="parameters-drawer-overlay"
    >
      <button
        type="button"
        aria-label={t("chat.closePanel", "Close panel")}
        onClick={onClose}
        className="fixed inset-0 bg-black/50 backdrop-blur-xs cursor-default border-0 p-0"
      />
      <dialog
        ref={dialogRef}
        open
        aria-modal="true"
        aria-labelledby="parameters-drawer-title"
        tabIndex={-1}
        className={cn(
          "relative z-10 w-full max-w-md h-full bg-[var(--bg-card)] border-0 border-s border-[var(--border-primary)] shadow-2xl flex flex-col m-0 p-0 text-[var(--text-primary)] focus:outline-none",
        )}
        data-testid="parameters-drawer"
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-[var(--border-primary)] bg-[var(--bg-elevated)]">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-brand-500/10 border border-brand-500/30 text-brand-400 flex items-center justify-center">
              <Sliders className="w-4 h-4" />
            </div>
            <div>
              <h2 id="parameters-drawer-title" className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-2">
                {t("chat.solverParamsTitle", "Solver Parameters")}
                <Badge variant="info" size="sm">
                  Newton-Raphson
                </Badge>
                {isExecuting && (
                  <Badge variant="warning" size="sm" className="flex items-center gap-1">
                    <Lock className="w-3 h-3" /> Locked
                  </Badge>
                )}
              </h2>
              <p className="text-xs text-[var(--text-tertiary)]">
                Project: <bdi dir="ltr" className="font-mono text-[var(--text-primary)]">{targetProject || "UNASSIGNED"}</bdi> • Power-Flow Convergence Settings
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--text-tertiary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
            data-testid="parameters-drawer-close"
            aria-label={t("chat.closePanel", "Close panel")}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-5 space-y-6">
          {fetchError && (
            <div
              className="p-3 rounded-lg bg-rose-950/40 border border-rose-500/40 text-rose-200 text-xs flex items-start justify-between gap-2"
              data-testid="parameters-fetch-error"
              role="alert"
            >
              <div className="flex items-start gap-2 min-w-0">
                <AlertTriangle className="w-4 h-4 shrink-0 text-rose-400 mt-0.5" />
                <div className="space-y-1">
                  <div className="font-semibold">{t("chat.paramsLoadError", "Failed to load saved project parameters")}</div>
                  <div className="text-rose-300 font-mono break-words"><bdi dir="ltr">{fetchError}</bdi></div>
                </div>
              </div>
              <Button
                variant="outline"
                size="sm"
                className="min-h-[44px] shrink-0"
                onClick={() => void fetchParams()}
                disabled={loading}
                data-testid="parameters-retry-btn"
              >
                {t("chat.paramsRetry", "Retry")}
              </Button>
            </div>
          )}

          {isExecuting && (
            <div
              className="p-3 rounded-lg bg-amber-950/40 border border-amber-500/40 text-amber-300 text-xs flex items-center gap-2"
              data-testid="parameters-locked-banner"
            >
              <Lock className="w-4 h-4 shrink-0 text-amber-400" />
              <span>Parameters are locked while a simulation is running to guarantee reproducibility.</span>
            </div>
          )}
          {savedSuccess && (
            <div
              className="p-3 rounded-lg bg-emerald-950/40 border border-emerald-500/40 text-emerald-300 text-xs flex items-center gap-2"
              data-testid="parameters-saved-alert"
            >
              <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-400" />
              <span>Parameters applied — subsequent study runs will use these values.</span>
            </div>
          )}

          {error && (
            <div className="p-3 rounded-lg bg-rose-950/40 border border-rose-500/40 text-rose-300 text-xs">
              {error}
            </div>
          )}

          {/* Convergence Tolerance */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-1.5">
                <label htmlFor="convergence-tolerance" className="font-medium text-[var(--text-primary)]">
                  Convergence Tolerance (ε)
                </label>
                {usingDefaults && (
                  <Badge variant="warning" size="sm" data-testid="parameters-default-badge">
                    {t("chat.paramsDefaultBadge", "Default")}
                  </Badge>
                )}
              </div>
              <bdi dir="ltr" className="font-mono text-brand-400 bg-brand-950/50 px-2 py-0.5 rounded border border-brand-500/30 text-xs">
                {params.convergence_tolerance.toExponential(1)}
              </bdi>
            </div>
            <input
              id="convergence-tolerance"
              type="range"
              min="0.000001"
              max="0.001"
              step="0.000001"
              value={params.convergence_tolerance}
              disabled={isExecuting}
              onChange={(e) => {
                setUsingDefaults(false);
                setParams((prev) => ({
                  ...prev,
                  convergence_tolerance: Number.parseFloat(e.target.value),
                }));
              }}
              className="w-full accent-brand-500 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              data-testid="input-tolerance"
            />
            <div className="flex justify-between text-xs text-[var(--text-muted)] font-mono">
              <span>1e-6 (Precision)</span>
              <span>1e-4</span>
              <span>1e-3 (Fast)</span>
            </div>
            <p className="text-xs text-[var(--text-tertiary)] leading-relaxed">
              Mismatches in MW and Mvar must be less than this tolerance for convergence.
            </p>
          </div>

          {/* Max Iterations */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-1.5">
                <label htmlFor="max-iterations" className="font-medium text-[var(--text-primary)]">
                  Maximum Iterations
                </label>
                {usingDefaults && (
                  <Badge variant="warning" size="sm" data-testid="parameters-default-badge">
                    {t("chat.paramsDefaultBadge", "Default")}
                  </Badge>
                )}
              </div>
              <bdi dir="ltr" className="font-mono text-brand-400 bg-brand-950/50 px-2 py-0.5 rounded border border-brand-500/30 text-xs">
                {params.max_iterations}
              </bdi>
            </div>
            <input
              id="max-iterations"
              type="range"
              min="10"
              max="200"
              step="5"
              value={params.max_iterations}
              disabled={isExecuting}
              onChange={(e) => {
                setUsingDefaults(false);
                setParams((prev) => ({
                  ...prev,
                  max_iterations: Number.parseInt(e.target.value, 10),
                }));
              }}
              className="w-full accent-brand-500 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              data-testid="input-iterations"
            />
            <div className="flex justify-between text-xs text-[var(--text-muted)] font-mono">
              <span>10 iters</span>
              <span>100</span>
              <span>200 iters</span>
            </div>
            <p className="text-xs text-[var(--text-tertiary)] leading-relaxed">
              Cutoff limit before declaring non-convergence or voltage collapse.
            </p>
          </div>

          {/* Additional API parameters if returned */}
          {Object.entries(params)
            .filter(([k]) => k !== "convergence_tolerance" && k !== "max_iterations")
            .length > 0 && (
              <div className="p-3 rounded-lg bg-[var(--bg-input)] border border-[var(--border-primary)] text-xs space-y-1 font-mono">
                {Object.entries(params)
                  .filter(([k]) => k !== "convergence_tolerance" && k !== "max_iterations")
                  .map(([k, v]) => (
                    <div key={k} className="flex justify-between gap-2">
                      <span className="text-[var(--text-tertiary)]">{k}:</span>
                      <bdi dir="ltr" className="text-[var(--text-primary)]">{String(v)}</bdi>
                    </div>
                  ))}
              </div>
            )}

          {/* Title Block Reference Note */}
          <div className="p-3 rounded-lg bg-[var(--bg-input)] border border-[var(--border-primary)] text-xs text-[var(--text-primary)] font-mono">
            <div className="text-[var(--text-tertiary)] font-semibold mb-1">COMPLIANCE SPECIFICATION:</div>
            <div>STANDARD: IEEE 3002.7 (Industrial Power Systems Load Flow)</div>
            <div>FORMULATION: Full Newton-Raphson with Polar Coordinates</div>
          </div>
        </div>

        {/* Footer */}
        <div className="p-4 border-t border-[var(--border-primary)] bg-[var(--bg-elevated)] flex items-center justify-between">
          <Button
            variant="ghost"
            size="sm"
            className="min-h-[44px]"
            icon={RotateCcw}
            onClick={handleReset}
            disabled={loading || saving || isExecuting}
            data-testid="parameters-reset-btn"
          >
            {t("chat.defaultsBtn", "Defaults")}
          </Button>
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" className="min-h-[44px]" onClick={onClose} disabled={saving}>
              {t("common.cancel", "Cancel")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              className="min-h-[44px]"
              icon={saving ? undefined : Save}
              loading={saving}
              disabled={saving || isExecuting}
              onClick={() => void handleSave()}
              data-testid="parameters-save-btn"
            >
              {t("chat.saveParamsBtn", "Save Parameters")}
            </Button>
          </div>
        </div>
      </dialog>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(drawerContent, document.body) : drawerContent;
}

export default ParametersDrawer;
