import { Activity, Globe, RefreshCw, Server } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { request } from "../../lib/api";
import { cn } from "../../utils/helpers";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Modal } from "../ui/Modal";

export type HealthStatus = "online" | "degraded" | "offline" | "checking";

const STALE_TTL_MS = 30_000;

interface IntegrationState {
  status: HealthStatus;
  latencyMs: number;
  lastChecked: string | null;
  lastCheckedAt: number | null;
  details: Record<string, unknown>;
}

const INITIAL_STATE: IntegrationState = {
  status: "checking",
  latencyMs: 0,
  lastChecked: null,
  lastCheckedAt: null,
  details: {},
};

function formatTime24(ts: number): string {
  return new Date(ts).toLocaleTimeString("en-GB", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function classifyHealthResponse(res: Record<string, unknown> | null | undefined): HealthStatus {
  if (!res) return "online";
  if (res.ok === false || res.status === "offline" || res.status === "error") return "offline";
  if (res.status === "degraded") return "degraded";
  return "online";
}

export function IntegrationStatusPills() {
  const { t } = useTranslation();
  const [scada, setScada] = useState<IntegrationState>(INITIAL_STATE);
  const [etap, setEtap] = useState<IntegrationState>(INITIAL_STATE);
  const [gis, setGis] = useState<IntegrationState>(INITIAL_STATE);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [activeModal, setActiveModal] = useState<"scada" | "etap" | "gis" | null>(null);

  const probeEndpoint = useCallback(
    async (
      endpoint: string,
      subsystem: string,
      setter: React.Dispatch<React.SetStateAction<IntegrationState>>,
    ) => {
      const t0 = performance.now();
      try {
        const res = await request<Record<string, unknown>>(endpoint);
        const latency = Math.round(performance.now() - t0);
        const now = Date.now();
        const status = classifyHealthResponse(res);
        setNowMs(now);
        setter({
          status,
          latencyMs: latency,
          lastChecked: formatTime24(now),
          lastCheckedAt: now,
          details: res && Object.keys(res).length > 0 ? res : { endpoint, state: status },
        });
      } catch (err) {
        const latency = Math.round(performance.now() - t0);
        const now = Date.now();
        setNowMs(now);
        const errMsg = err instanceof Error && err.message ? err.message : "Unreachable (offline)";
        setter((prev) => ({
          status: "offline",
          latencyMs: latency,
          lastChecked: prev.lastChecked,
          lastCheckedAt: prev.lastCheckedAt,
          details: {
            subsystem,
            endpoint,
            state: errMsg,
            last_successful_check: prev.lastChecked || "None",
          },
        }));
      }
    },
    [],
  );

  const checkScada = useCallback(
    () => probeEndpoint("/api/v1/scada/live", "SCADA Subsystem", setScada),
    [probeEndpoint],
  );
  const checkEtap = useCallback(
    () => probeEndpoint("/api/v1/etap-gui/health", "ETAP Engine", setEtap),
    [probeEndpoint],
  );
  const checkGis = useCallback(
    () => probeEndpoint("/api/v1/gis/status", "GIS Gateway", setGis),
    [probeEndpoint],
  );

  const refreshAll = useCallback(() => {
    void checkScada();
    void checkEtap();
    void checkGis();
  }, [checkScada, checkEtap, checkGis]);

  useEffect(() => {
    refreshAll();
    const pollInterval = setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      refreshAll();
    }, 15_000);
    const stalenessTick = setInterval(() => {
      setNowMs(Date.now());
    }, 5_000);
    const onVisChange = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        setNowMs(Date.now());
        refreshAll();
      }
    };
    document.addEventListener("visibilitychange", onVisChange);
    return () => {
      clearInterval(pollInterval);
      clearInterval(stalenessTick);
      document.removeEventListener("visibilitychange", onVisChange);
    };
  }, [refreshAll]);

  const isEntryStale = (entry: IntegrationState) =>
    entry.lastCheckedAt !== null && nowMs - entry.lastCheckedAt >= STALE_TTL_MS;

  const anyStale = isEntryStale(scada) || isEntryStale(etap) || isEntryStale(gis);

  const getStatusColor = (status: HealthStatus, stale: boolean) => {
    if (stale && status === "online") {
      return "bg-amber-500 shadow-[0_0_8px_rgba(245,158,11,0.6)]";
    }
    switch (status) {
      case "online":
        return "bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.6)]";
      case "degraded":
        return "bg-amber-500 shadow-[0_0_8px_rgba(245,158,11,0.6)]";
      case "offline":
        return "bg-rose-500 shadow-[0_0_8px_rgba(244,63,94,0.6)]";
      default:
        return "bg-slate-400 animate-pulse";
    }
  };

  const getBadgeVariant = (status: HealthStatus): "success" | "warning" | "danger" | "default" => {
    switch (status) {
      case "online":
        return "success";
      case "degraded":
        return "warning";
      case "offline":
        return "danger";
      default:
        return "default";
    }
  };

  const statusLabel = (status: HealthStatus): string => {
    switch (status) {
      case "online":
        return t("chat.statusOnline", "Online");
      case "degraded":
        return t("chat.statusDegraded", "Degraded");
      case "offline":
        return t("chat.statusOffline", "Offline");
      default:
        return t("chat.statusChecking", "Checking");
    }
  };

  let activeEntry = gis;
  if (activeModal === "scada") {
    activeEntry = scada;
  } else if (activeModal === "etap") {
    activeEntry = etap;
  }
  const activeStale = activeModal ? isEntryStale(activeEntry) : false;

  return (
    <div
      className="flex items-center gap-1.5"
      data-testid="integration-status-pills"
      data-stale={anyStale ? "true" : "false"}
    >
      {/* SCADA Pill */}
      <button
        type="button"
        onClick={() => setActiveModal("scada")}
        className={cn(
          "flex items-center gap-1.5 px-2.5 py-1.5 min-h-[44px] min-w-[44px] rounded-md text-xs font-mono transition-all whitespace-nowrap cursor-pointer",
          "bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-slate-300",
          "hover:border-slate-500 hover:bg-[var(--bg-muted)] active:scale-[0.98]",
        )}
        data-testid="status-pill-scada"
        title={
          scada.lastChecked
            ? `SCADA • ${ statusLabel(scada.status) } (${ scada.lastChecked })`
            : "SCADA Telemetry"
        }
      >
        <Activity className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
        <span className="font-semibold">SCADA</span>
        <span
          className={cn("w-2 h-2 rounded-full inline-block shrink-0", getStatusColor(scada.status, isEntryStale(scada)))}
        />
      </button>

      {/* ETAP Pill */}
      <button
        type="button"
        onClick={() => setActiveModal("etap")}
        className={cn(
          "flex items-center gap-1.5 px-2.5 py-1.5 min-h-[44px] min-w-[44px] rounded-md text-xs font-mono transition-all whitespace-nowrap cursor-pointer",
          "bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-slate-300",
          "hover:border-slate-500 hover:bg-[var(--bg-muted)] active:scale-[0.98]",
        )}
        data-testid="status-pill-etap"
        title={
          etap.lastChecked
            ? `ETAP • ${ statusLabel(etap.status) } (${ etap.lastChecked })`
            : "ETAP Calculation Engine"
        }
      >
        <Server className="w-3.5 h-3.5 text-brand-400 shrink-0" />
        <span className="font-semibold">ETAP</span>
        <span
          className={cn("w-2 h-2 rounded-full inline-block shrink-0", getStatusColor(etap.status, isEntryStale(etap)))}
        />
      </button>

      {/* GIS Pill */}
      <button
        type="button"
        onClick={() => setActiveModal("gis")}
        className={cn(
          "flex items-center gap-1.5 px-2.5 py-1.5 min-h-[44px] min-w-[44px] rounded-md text-xs font-mono transition-all whitespace-nowrap cursor-pointer",
          "bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-slate-300",
          "hover:border-slate-500 hover:bg-[var(--bg-muted)] active:scale-[0.98]",
        )}
        data-testid="status-pill-gis"
        title={
          gis.lastChecked
            ? `GIS • ${ statusLabel(gis.status) } (${ gis.lastChecked })`
            : "GIS Geospatial Gateway"
        }
      >
        <Globe className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
        <span className="font-semibold">GIS</span>
        <span
          className={cn("w-2 h-2 rounded-full inline-block shrink-0", getStatusColor(gis.status, isEntryStale(gis)))}
        />
      </button>

      {anyStale && (
        <Badge variant="warning" size="sm" data-testid="telemetry-stale-badge">
          {t("chat.staleBadge", "Stale Telemetry (TTL > 30s)")}
        </Badge>
      )}

      {/* Detail Modal via accessible Portal */}
      <Modal
        open={Boolean(activeModal)}
        onClose={() => setActiveModal(null)}
        title={`${ (activeModal ?? "").toUpperCase() } — ${ t("chat.subsystemTelemetry", "Subsystem Telemetry") }`}
        size="md"
        footer={
          <div className="w-full flex items-center justify-between gap-2">
            <Button
              variant="outline"
              size="sm"
              className="min-h-[44px]"
              icon={RefreshCw}
              onClick={() => {
                if (activeModal === "scada") void checkScada();
                if (activeModal === "etap") void checkEtap();
                if (activeModal === "gis") void checkGis();
              }}
            >
              {t("chat.recheckProbe", "Re-check Probe")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              className="min-h-[44px]"
              onClick={() => setActiveModal(null)}
            >
              {t("chat.dismiss", "Dismiss")}
            </Button>
          </div>
        }
      >
        <div className="space-y-4 text-xs" data-testid="integration-detail-modal">
          <div className="flex items-center justify-between p-3 rounded-lg bg-[var(--bg-hover)] border border-[var(--border-primary)]">
            <div className="space-y-1">
              <div className="text-xs uppercase text-[var(--text-tertiary)] font-mono">
                {t("chat.channelStatus", "Channel Status")}
              </div>
              <div className="flex items-center gap-2">
                <span
                  className={cn(
                    "w-2.5 h-2.5 rounded-full",
                    getStatusColor(activeEntry.status, activeStale),
                  )}
                />
                <span className="font-semibold text-[var(--text-primary)]">
                  {statusLabel(activeEntry.status)}
                </span>
                {activeStale && (
                  <Badge variant="warning" size="sm">
                    {t("chat.staleBadge", "Stale Telemetry (TTL > 30s)")}
                  </Badge>
                )}
              </div>
            </div>
            <Badge variant={getBadgeVariant(activeEntry.status)} size="sm">
              <bdi dir="ltr">{activeEntry.latencyMs} ms</bdi>
            </Badge>
          </div>

          <div className="space-y-2">
            <div className="text-xs uppercase text-[var(--text-tertiary)] font-mono">
              {t("chat.subsystemParams", "Subsystem Parameters")}
            </div>
            <div className="p-3 bg-[var(--bg-input)] rounded-lg border border-[var(--border-primary)] font-mono text-xs space-y-1.5 text-[var(--text-primary)]">
              {Object.entries(activeEntry.details).map(([key, val]) => (
                <div key={key} className="flex justify-between items-center gap-2">
                  <span className="text-[var(--text-tertiary)]">{key}:</span>
                  <bdi dir="ltr" className="text-[var(--text-primary)] truncate">
                    {typeof val === "object" && val !== null
                      ? JSON.stringify(val)
                      : String(val)}
                  </bdi>
                </div>
              ))}
              <div className="flex justify-between items-center pt-1.5 border-t border-[var(--border-primary)]">
                <span className="text-[var(--text-muted)]">
                  {t("chat.lastVerified", "Last verified")}:
                </span>
                <bdi dir="ltr" className="text-[var(--text-tertiary)]">
                  {activeEntry.lastChecked || t("chat.noChecksYet", "Not checked yet")}
                </bdi>
              </div>
            </div>
          </div>
        </div>
      </Modal>
    </div>
  );
}

export default IntegrationStatusPills;
