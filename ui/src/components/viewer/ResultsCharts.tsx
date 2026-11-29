import { Activity, AlertTriangle, ShieldAlert, Zap } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  extractArcFlashSummary,
  extractLoadingProfile,
  extractTccCurves,
  extractVoltageProfile,
} from "./payload";

const NOMINAL_VOLTAGE = 1.0;
export const VOLTAGE_LOW = 0.95;
export const VOLTAGE_HIGH = 1.05;
const LOADING_WARN = 80;
const LOADING_CRIT = 100;
const TCC_PALETTE = ["#22c55e", "#f59e0b", "#3b82f6", "#ec4899", "#06b6d4"];

function getVoltageCellColor(voltage: number): string {
  if (voltage < VOLTAGE_LOW || voltage > VOLTAGE_HIGH) {
    return "var(--color-danger, #ef4444)";
  }
  if (Math.abs(voltage - NOMINAL_VOLTAGE) < 0.02) {
    return "var(--color-success, #22c55e)";
  }
  return "var(--color-warning, #f59e0b)";
}

function getLoadingCellColor(loading: number): string {
  if (loading >= LOADING_CRIT) {
    return "var(--color-danger, #ef4444)";
  }
  if (loading >= LOADING_WARN) {
    return "var(--color-warning, #f59e0b)";
  }
  return "var(--color-success, #22c55e)";
}

function getPpeHazardSeverity(ie: number | null): {
  readonly label: string;
  readonly pct: number;
  readonly barClass: string;
} {
  if (ie === null) {
    return { label: "Not Evaluated", pct: 0, barClass: "bg-slate-500" };
  }
  if (ie <= 1.2) {
    return { label: "CAT 0 / Low (<= 1.2 cal/cm²)", pct: 20, barClass: "bg-emerald-500" };
  }
  if (ie <= 4.0) {
    return { label: "CAT 1 (<= 4 cal/cm²)", pct: 40, barClass: "bg-lime-500" };
  }
  if (ie <= 8.0) {
    return { label: "CAT 2 (<= 8 cal/cm²)", pct: 60, barClass: "bg-amber-500" };
  }
  if (ie <= 25.0) {
    return { label: "CAT 3 (<= 25 cal/cm²)", pct: 80, barClass: "bg-orange-500" };
  }
  if (ie <= 40.0) {
    return { label: "CAT 4 (<= 40 cal/cm²)", pct: 95, barClass: "bg-red-500" };
  }
  return { label: "EXTREME DANGER (> 40 cal/cm²)", pct: 100, barClass: "bg-rose-600" };
}

export interface ResultsChartsProps {
  readonly summary: Record<string, unknown> | null | undefined;
  readonly compact?: boolean;
}

/**
 * Shared Recharts engineering visualization suite (U-03):
 * - Voltage Profile BarChart with ±5% / ±10% IEEE bounds
 * - Branch Loading BarChart
 * - Logarithmic Protection Coordination TCC Curve Chart
 * - Arc Flash 495mm / Boundary / PPE Visual Severity Card
 */
export function ResultsCharts({ summary, compact = false }: ResultsChartsProps) {
  const voltageData = extractVoltageProfile(summary);
  const loadingData = extractLoadingProfile(summary);
  const tccCurves = extractTccCurves(summary);
  const arcFlash = extractArcFlashSummary(summary);

  const hasCharts =
    voltageData.length > 0 ||
    loadingData.length > 0 ||
    tccCurves.length > 0 ||
    arcFlash !== null;

  if (!hasCharts) {
    return (
      <p
        className="text-xs text-[var(--text-tertiary)] py-4"
        data-testid="result-viewer-charts-empty"
      >
        No chartable voltage, loading, TCC, or arc-flash series found in this result.
      </p>
    );
  }

  // Merge sorted current_a samples across TCC curves for unified Recharts LineChart domain
  const tccMergedRows: Array<Record<string, number>> = [];
  if (tccCurves.length > 0) {
    const currents = Array.from(
      new Set(tccCurves.flatMap((c) => c.points.map((p) => p.current_a))),
    ).sort((a, b) => a - b);
    for (const cur of currents) {
      const row: Record<string, number> = { current_a: cur };
      for (const curve of tccCurves) {
        const hit = curve.points.find((p) => p.current_a === cur);
        if (hit) {
          row[curve.device] = hit.time_s;
        }
      }
      tccMergedRows.push(row);
    }
  }

  const height = compact ? 180 : 220;
  const arcHazard = arcFlash ? getPpeHazardSeverity(arcFlash.incident_energy_cal_cm2) : null;

  return (
    <div className="space-y-6" data-testid="result-viewer-charts">
      {voltageData.length > 0 && (
        <div data-testid="voltage-profile-chart">
          <h4 className="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wide mb-3 flex items-center gap-1">
            <Zap className="w-3.5 h-3.5" />
            Voltage Profile (p.u.)
          </h4>
          <ResponsiveContainer width="100%" height={height} minWidth={240} minHeight={160}>
            <BarChart data={voltageData} margin={{ top: 8, right: 8, bottom: 36, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
              <XAxis
                dataKey="bus"
                tick={{ fontSize: 10, fill: "var(--text-tertiary)" }}
                angle={-35}
                textAnchor="end"
                interval={0}
              />
              <YAxis
                domain={[0.85, 1.12]}
                tick={{ fontSize: 10, fill: "var(--text-tertiary)" }}
                tickFormatter={(v: number) => v.toFixed(2)}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: "var(--bg-elevated)",
                  border: "1px solid var(--border-primary)",
                  borderRadius: 8,
                  fontSize: 11,
                }}
                formatter={(v) => [
                  typeof v === "number" ? `${v.toFixed(4)} p.u.` : String(v ?? ""),
                  "Voltage",
                ]}
              />
              <ReferenceLine y={1.05} stroke="#f59e0b" strokeDasharray="4 4" label={{ value: "+5%", fontSize: 9, fill: "#f59e0b" }} />
              <ReferenceLine y={0.95} stroke="#f59e0b" strokeDasharray="4 4" label={{ value: "-5%", fontSize: 9, fill: "#f59e0b" }} />
              <ReferenceLine y={1.1} stroke="#ef4444" strokeDasharray="2 2" />
              <ReferenceLine y={0.9} stroke="#ef4444" strokeDasharray="2 2" />
              <Bar dataKey="voltage_pu" name="Voltage (p.u.)" radius={[3, 3, 0, 0]}>
                {voltageData.map((entry) => (
                  <Cell key={entry.bus} fill={getVoltageCellColor(entry.voltage_pu)} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}

      {loadingData.length > 0 && (
        <div data-testid="branch-loading-chart">
          <h4 className="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wide mb-3 flex items-center gap-1">
            <Activity className="w-3.5 h-3.5" />
            Branch Loading (%)
          </h4>
          <ResponsiveContainer width="100%" height={height} minWidth={240} minHeight={160}>
            <BarChart data={loadingData} margin={{ top: 8, right: 8, bottom: 36, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
              <XAxis
                dataKey="branch"
                tick={{ fontSize: 10, fill: "var(--text-tertiary)" }}
                angle={-35}
                textAnchor="end"
                interval={0}
              />
              <YAxis tick={{ fontSize: 10, fill: "var(--text-tertiary)" }} unit="%" />
              <Tooltip
                contentStyle={{
                  backgroundColor: "var(--bg-elevated)",
                  border: "1px solid var(--border-primary)",
                  borderRadius: 8,
                  fontSize: 11,
                }}
                formatter={(v) => [
                  typeof v === "number" ? `${v.toFixed(1)}%` : String(v ?? ""),
                  "Loading",
                ]}
              />
              <ReferenceLine y={80} stroke="#f59e0b" strokeDasharray="4 4" />
              <ReferenceLine y={100} stroke="#ef4444" strokeDasharray="2 2" />
              <Bar dataKey="loading_pct" name="Loading (%)" radius={[3, 3, 0, 0]}>
                {loadingData.map((entry) => (
                  <Cell key={entry.branch} fill={getLoadingCellColor(entry.loading_pct)} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}

      {tccCurves.length > 0 && tccMergedRows.length > 0 && (
        <div data-testid="tcc-log-chart">
          <h4 className="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wide mb-3 flex items-center gap-1">
            <Activity className="w-3.5 h-3.5" />
            Protection Coordination TCC Curve (Logarithmic Current vs Time)
          </h4>
          <ResponsiveContainer width="100%" height={height + 20} minWidth={240} minHeight={180}>
            <LineChart data={tccMergedRows} margin={{ top: 8, right: 16, bottom: 20, left: 8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
              <XAxis
                dataKey="current_a"
                type="number"
                scale="log"
                domain={["auto", "auto"]}
                tick={{ fontSize: 10, fill: "var(--text-tertiary)" }}
                unit=" A"
              />
              <YAxis
                scale="log"
                domain={[0.01, "auto"]}
                tick={{ fontSize: 10, fill: "var(--text-tertiary)" }}
                unit=" s"
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: "var(--bg-elevated)",
                  border: "1px solid var(--border-primary)",
                  borderRadius: 8,
                  fontSize: 11,
                }}
              />
              <Legend wrapperStyle={{ fontSize: 11 }} />
              {tccCurves.map((curve, idx) => (
                <Line
                  key={curve.device}
                  type="monotone"
                  dataKey={curve.device}
                  name={`${curve.device} (${curve.curve_type})`}
                  stroke={TCC_PALETTE[idx % TCC_PALETTE.length]}
                  strokeWidth={2}
                  dot={{ r: 2.5 }}
                  connectNulls
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}

      {arcFlash && arcHazard && (
        <div
          className="p-4 rounded-xl border border-amber-500/30 bg-amber-500/5 space-y-3"
          data-testid="arc-flash-visual-card"
        >
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-semibold text-amber-400 uppercase tracking-wide flex items-center gap-1.5">
              <ShieldAlert className="w-4 h-4" />
              Arc Flash Distance &amp; PPE Envelope
            </h4>
            <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-[var(--text-primary)]">
              {arcFlash.ppe_category ? `PPE Cat ${arcFlash.ppe_category}` : arcHazard.label}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-2 text-xs">
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-muted)] text-[10px]">Incident Energy</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                {arcFlash.incident_energy_cal_cm2 !== null
                  ? `${arcFlash.incident_energy_cal_cm2.toFixed(2)} cal/cm²`
                  : "N/A"}
              </div>
            </div>
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-muted)] text-[10px]">Working Distance</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                {arcFlash.working_distance_mm !== null
                  ? `${Math.round(arcFlash.working_distance_mm)} mm`
                  : "495 mm ref"}
              </div>
            </div>
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-muted)] text-[10px]">Arc Flash Boundary</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                {arcFlash.arc_flash_boundary_mm !== null
                  ? `${Math.round(arcFlash.arc_flash_boundary_mm)} mm`
                  : "N/A"}
              </div>
            </div>
          </div>

          <div className="space-y-1">
            <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
              <span>{arcHazard.label}</span>
              <span className="font-mono">{arcHazard.pct}% scale</span>
            </div>
            <div className="h-2 rounded-full bg-[var(--bg-elevated)] overflow-hidden border border-[var(--border-primary)]">
              <div className={`h-full ${arcHazard.barClass}`} style={{ width: `${arcHazard.pct}%` }} />
            </div>
          </div>

          <p className="text-[11px] text-amber-300/90 flex items-center gap-1.5">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
            <span>Working-distance visual reference only — formal field labeling requires PE-stamped IEEE 1584 review.</span>
          </p>
        </div>
      )}
    </div>
  );
}

export default ResultsCharts;
