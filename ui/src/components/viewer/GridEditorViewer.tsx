import { ChevronDown, Database, Network } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { EmptyState } from "../ui/EmptyState";
import { toRedactedJson } from "./payload";

export interface GridEditorViewerProps {
  readonly snapshot: unknown;
  readonly loading?: boolean;
  readonly error?: string | null;
  readonly className?: string;
  readonly "data-testid"?: string;
}

interface ParsedBusRow {
  readonly id: string;
  readonly name: string;
  readonly nominalKv: number | null;
  readonly voltagePu: number | null;
}

interface ParsedBranchRow {
  readonly id: string;
  readonly from: string;
  readonly to: string;
  readonly loadingPct: number | null;
}

function parseNumber(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

function parseSnapshotTables(snapshot: unknown): {
  buses: ParsedBusRow[];
  branches: ParsedBranchRow[];
  scalars: Array<[string, string]>;
} {
  if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) {
    return { buses: [], branches: [], scalars: [] };
  }
  const rec = snapshot as Record<string, unknown>;
  const rawBuses = Array.isArray(rec.buses) ? rec.buses : [];
  const rawBranches = Array.isArray(rec.branches) ? rec.branches : [];

  const buses: ParsedBusRow[] = rawBuses
    .filter((b): b is Record<string, unknown> => Boolean(b && typeof b === "object"))
    .map((b, i) => ({
      id: String(b.id ?? b.bus_id ?? `Bus-${i + 1}`),
      name: String(b.name ?? b.id ?? b.bus_id ?? `Bus-${i + 1}`),
      nominalKv: parseNumber(b.nominal_kv ?? b.base_kv ?? b.kv),
      voltagePu: parseNumber(b.voltage_pu ?? b.v_pu ?? b.vm_pu),
    }));

  const branches: ParsedBranchRow[] = rawBranches
    .filter((br): br is Record<string, unknown> => Boolean(br && typeof br === "object"))
    .map((br, i) => ({
      id: String(br.id ?? br.branch_id ?? br.name ?? `Branch-${i + 1}`),
      from: String(br.from_bus ?? br.from ?? "—"),
      to: String(br.to_bus ?? br.to ?? "—"),
      loadingPct: parseNumber(br.loading_pct ?? br.loading_percent ?? br.loading),
    }));

  const scalars: Array<[string, string]> = [];
  for (const [k, v] of Object.entries(rec)) {
    if (k === "buses" || k === "branches") continue;
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      scalars.push([k, String(v)]);
    }
  }

  return { buses, branches, scalars };
}

/**
 * Read-only structured viewer for a `network_snapshot` document when the session payload
 * actually contains one.
 *
 * SAFETY: this viewer never invents a schema, performs no mutations, and falls back
 * cleanly to toggleable redacted JSON only when structured buses/branches aren't present.
 */
export function GridEditorViewer({
  snapshot,
  loading,
  error,
  className,
  "data-testid": testId,
}: GridEditorViewerProps) {
  const { t } = useTranslation();
  const [rawOpen, setRawOpen] = useState(false);

  if (loading) {
    return (
      <div className={className} data-testid={testId ?? "grid-editor-viewer"}>
        <div className="space-y-2" data-testid="grid-editor-viewer-loading">
          <div className="h-4 rounded bg-[var(--bg-elevated)] animate-pulse" />
          <div className="h-4 rounded bg-[var(--bg-elevated)] animate-pulse" />
          <div className="h-24 rounded bg-[var(--bg-elevated)] animate-pulse" />
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className={className} data-testid={testId ?? "grid-editor-viewer"}>
        <EmptyState
          icon={<Network className="w-8 h-8" />}
          title="Network snapshot failed to load"
          description={error}
        />
      </div>
    );
  }

  const hasSnapshot =
    snapshot !== null &&
    snapshot !== undefined &&
    (typeof snapshot !== "object" || Object.keys(snapshot as Record<string, unknown>).length > 0);

  if (!hasSnapshot) {
    return (
      <div className={className} data-testid={testId ?? "grid-editor-viewer"}>
        <EmptyState
          icon={<Network className="w-8 h-8" />}
          title="No network snapshot available"
          description="The current session payload does not contain a network_snapshot document. No snapshot wire contract exists at this stage, so this viewer stays read-only rather than inventing one."
        />
      </div>
    );
  }

  const { buses, branches, scalars } = parseSnapshotTables(snapshot);
  const hasStructuredRows = buses.length > 0 || branches.length > 0 || scalars.length > 0;

  return (
    <div className={className} data-testid={testId ?? "grid-editor-viewer"}>
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3 px-1">
        <div className="flex items-center gap-2 text-xs text-[var(--text-tertiary)]">
          <Database className="w-4 h-4 text-[var(--text-muted)] shrink-0" />
          <span>{t("chat.networkSnapshotTitle", "Network Snapshot")}</span>
          {buses.length > 0 && (
            <span className="px-2 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] font-mono text-[var(--text-primary)]">
              <bdi dir="ltr">{buses.length}</bdi> {t("chat.busesLabel", "Buses")}
            </span>
          )}
          {branches.length > 0 && (
            <span className="px-2 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] font-mono text-[var(--text-primary)]">
              <bdi dir="ltr">{branches.length}</bdi> {t("chat.branchesLabel", "Branches")}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={() => setRawOpen((prev) => !prev)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 min-h-[44px] rounded-md border border-[var(--border-primary)] bg-[var(--bg-elevated)] text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          data-testid="grid-raw-json-toggle"
        >
          <span>{rawOpen ? t("chat.hideRawJson", "Hide Raw JSON") : t("chat.showRawJson", "Show Raw JSON")}</span>
          <ChevronDown className={`w-3.5 h-3.5 transition-transform ${rawOpen ? "rotate-180" : ""}`} />
        </button>
      </div>

      {hasStructuredRows && !rawOpen && (
        <div className="space-y-3" data-testid="grid-structured-table">
          {buses.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-[var(--border-primary)] bg-[var(--bg-elevated)]">
              <table className="w-full text-xs text-start font-mono">
                <thead className="border-b border-[var(--border-primary)] text-[var(--text-tertiary)] bg-[var(--bg-input)]">
                  <tr>
                    <th className="px-3 py-2">{t("chat.busesLabel", "Bus")}</th>
                    <th className="px-3 py-2">kV</th>
                    <th className="px-3 py-2">Voltage (p.u.)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-primary)] text-[var(--text-primary)]">
                  {buses.slice(0, 12).map((b) => (
                    <tr key={b.id}>
                      <td className="px-3 py-2 font-semibold">
                        <bdi dir="ltr">{b.name !== b.id ? `${b.id} (${b.name})` : b.id}</bdi>
                      </td>
                      <td className="px-3 py-2">
                        <bdi dir="ltr">{b.nominalKv !== null ? `${b.nominalKv} kV` : "—"}</bdi>
                      </td>
                      <td className="px-3 py-2">
                        <bdi dir="ltr">{b.voltagePu !== null ? `${b.voltagePu.toFixed(3)} p.u.` : "—"}</bdi>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {branches.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-[var(--border-primary)] bg-[var(--bg-elevated)]">
              <table className="w-full text-xs text-start font-mono">
                <thead className="border-b border-[var(--border-primary)] text-[var(--text-tertiary)] bg-[var(--bg-input)]">
                  <tr>
                    <th className="px-3 py-2">{t("chat.branchesLabel", "Branch")}</th>
                    <th className="px-3 py-2">From → To</th>
                    <th className="px-3 py-2">Loading (%)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-primary)] text-[var(--text-primary)]">
                  {branches.slice(0, 12).map((br) => (
                    <tr key={br.id}>
                      <td className="px-3 py-2 font-semibold"><bdi dir="ltr">{br.id}</bdi></td>
                      <td className="px-3 py-2"><bdi dir="ltr">{br.from} → {br.to}</bdi></td>
                      <td className="px-3 py-2">
                        <bdi dir="ltr">{br.loadingPct !== null ? `${br.loadingPct.toFixed(1)}%` : "—"}</bdi>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {buses.length === 0 && branches.length === 0 && scalars.length > 0 && (
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
              {scalars.map(([k, v]) => (
                <div key={k} className="p-2.5 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-xs">
                  <div className="text-[var(--text-tertiary)] truncate">{k}</div>
                  <div className="font-mono font-semibold text-[var(--text-primary)] truncate">
                    <bdi dir="ltr">{v}</bdi>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {(rawOpen || !hasStructuredRows) && (
        <pre
          data-testid="grid-raw-json-pre"
          dir="ltr"
          className="text-xs font-mono bg-[var(--bg-elevated)] border border-[var(--border-primary)] rounded-lg p-3 overflow-auto max-h-96 text-start"
        >
          {toRedactedJson(snapshot)}
        </pre>
      )}
    </div>
  );
}
