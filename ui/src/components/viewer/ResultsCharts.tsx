import { Activity, AlertTriangle, ShieldAlert, Zap } from "lucide-react";
import { useTranslation } from "react-i18next";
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
  const { t } = useTranslation();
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
        {t("chat.chartEmpty", "No chartable voltage, loading, TCC, or arc-flash series found in this result.")}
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
  // Owner round 4: a result of the IEEE 1584-2018 reference path is shown by the incident
  // energy method — no tabular PPE category is derived from the energy.
  const arcIsReference = Boolean(arcFlash?.calculation_engine?.startsWith("arcflash@"));
  const arcHazard =
    arcFlash && !arcIsReference ? getPpeHazardSeverity(arcFlash.incident_energy_cal_cm2) : null;

  return (
    <div className="space-y-6" data-testid="result-viewer-charts">
      {(voltageData.length > 0 || loadingData.length > 0) && (
        <div
          className="flex flex-wrap items-center gap-3 px-3 py-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-xs text-[var(--text-secondary)]"
          data-testid="charts-status-legend"
        >
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-emerald-500 shrink-0" />
            <span>{t("chat.chartsLegendOk", "Nominal (±2% / <80%)")}</span>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-amber-500 shrink-0" />
            <span>{t("chat.chartsLegendWarn", "Warning (±5% / 80–99%)")}</span>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm bg-red-500 shrink-0" />
            <span>{t("chat.chartsLegendCrit", "Violation (>±5% / ≥100%)")}</span>
          </span>
          <span className="ms-auto font-mono text-xs text-[var(--text-tertiary)]">
            <bdi dir="ltr">p.u. / %</bdi>
          </span>
        </div>
      )}

      <div dir="ltr" className="space-y-6" data-testid="charts-ltr-canvas">
        {voltageData.length > 0 && (
          <div data-testid="voltage-profile-chart">
            <h4 className="text-xs font-semibold text-[var(--text-secondary)] uppercase tracking-wide mb-3 flex items-center gap-1">
              <Zap className="w-3.5 h-3.5" />
              <span>{t("chat.chartVoltageTitle", "Voltage Profile (p.u.)")}</span>
            </h4>
            <ResponsiveContainer width="100%" height={height} minWidth={240} minHeight={160}>
              <BarChart data={voltageData} margin={{ top: 8, right: 16, bottom: 36, left: 4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
                <XAxis
                  dataKey="bus"
                  tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
                  angle={-35}
                  textAnchor="end"
                  interval={0}
                />
                <YAxis
                  domain={[0.85, 1.12]}
                  tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
                  tickFormatter={(v: number) => `${v.toFixed(2)}`}
                  unit=" p.u."
                  width={68}
                />
                <Tooltip
                  cursor={{ fill: "rgba(148,163,184,0.12)" }}
                  contentStyle={{
                    backgroundColor: "var(--bg-elevated)",
                    border: "1px solid var(--border-primary)",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                  formatter={(v) => [
                    typeof v === "number" ? `${v.toFixed(4)} p.u.` : String(v ?? ""),
                    t("chat.chartVoltageLabel", "Voltage (p.u.)"),
                  ]}
                />
                <ReferenceLine
                  y={1.05}
                  stroke="#f59e0b"
                  strokeDasharray="4 4"
                  label={{ value: "+5% (1.05 p.u.)", position: "insideTopRight", fontSize: 11, fill: "#fbbf24" }}
                />
                <ReferenceLine
                  y={0.95}
                  stroke="#f59e0b"
                  strokeDasharray="4 4"
                  label={{ value: "-5% (0.95 p.u.)", position: "insideBottomRight", fontSize: 11, fill: "#fbbf24" }}
                />
                <ReferenceLine
                  y={1.1}
                  stroke="#ef4444"
                  strokeDasharray="2 2"
                  label={{ value: "+10%", position: "insideTopLeft", fontSize: 11, fill: "#f87171" }}
                />
                <ReferenceLine
                  y={0.9}
                  stroke="#ef4444"
                  strokeDasharray="2 2"
                  label={{ value: "-10%", position: "insideBottomLeft", fontSize: 11, fill: "#f87171" }}
                />
                <Bar
                  dataKey="voltage_pu"
                  name={t("chat.chartVoltageLabel", "Voltage (p.u.)")}
                  radius={[3, 3, 0, 0]}
                  isAnimationActive={false}
                >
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
            <h4 className="text-xs font-semibold text-[var(--text-secondary)] uppercase tracking-wide mb-3 flex items-center gap-1">
              <Activity className="w-3.5 h-3.5" />
              <span>{t("chat.chartLoadingTitle", "Branch Loading (%)")}</span>
            </h4>
            <ResponsiveContainer width="100%" height={height} minWidth={240} minHeight={160}>
              <BarChart data={loadingData} margin={{ top: 8, right: 16, bottom: 36, left: 4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
                <XAxis
                  dataKey="branch"
                  tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
                  angle={-35}
                  textAnchor="end"
                  interval={0}
                />
                <YAxis tick={{ fontSize: 12, fill: "var(--text-secondary)" }} unit="%" />
                <Tooltip
                  cursor={{ fill: "rgba(148,163,184,0.12)" }}
                  contentStyle={{
                    backgroundColor: "var(--bg-elevated)",
                    border: "1px solid var(--border-primary)",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                  formatter={(v) => [
                    typeof v === "number" ? `${v.toFixed(1)}%` : String(v ?? ""),
                    t("chat.chartLoadingLabel", "Loading (%)"),
                  ]}
                />
                <ReferenceLine
                  y={80}
                  stroke="#f59e0b"
                  strokeDasharray="4 4"
                  label={{ value: "80%", position: "insideTopRight", fontSize: 11, fill: "#fbbf24" }}
                />
                <ReferenceLine
                  y={100}
                  stroke="#ef4444"
                  strokeDasharray="2 2"
                  label={{ value: "100%", position: "insideTopRight", fontSize: 11, fill: "#f87171" }}
                />
                <Bar
                  dataKey="loading_pct"
                  name={t("chat.chartLoadingLabel", "Loading (%)")}
                  radius={[3, 3, 0, 0]}
                  isAnimationActive={false}
                >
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
            <h4 className="text-xs font-semibold text-[var(--text-secondary)] uppercase tracking-wide mb-3 flex items-center gap-1">
              <Activity className="w-3.5 h-3.5" />
              <span>{t("chat.chartTccTitle", "Protection Coordination TCC Curve")}</span>
            </h4>
            <ResponsiveContainer width="100%" height={height + 20} minWidth={240} minHeight={180}>
              <LineChart data={tccMergedRows} margin={{ top: 8, right: 16, bottom: 20, left: 8 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-primary)" />
                <XAxis
                  dataKey="current_a"
                  type="number"
                  scale="log"
                  domain={["auto", "auto"]}
                  tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
                  unit=" A"
                />
                <YAxis
                  scale="log"
                  domain={[0.01, "auto"]}
                  tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
                  unit=" s"
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: "var(--bg-elevated)",
                    border: "1px solid var(--border-primary)",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                />
                <Legend wrapperStyle={{ fontSize: 12 }} />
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
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      {arcFlash && (arcHazard || arcIsReference) && (
        <div
          className="p-4 rounded-xl border border-amber-500/30 bg-amber-500/5 space-y-3"
          data-testid="arc-flash-visual-card"
          data-arc-flash-method={arcIsReference ? "reference" : "legacy"}
        >
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-semibold text-amber-400 uppercase tracking-wide flex items-center gap-1.5">
              <ShieldAlert className="w-4 h-4" />
              <span>
                {arcIsReference
                  ? t("chat.chartArcTitleReference", "Arc Flash — Incident Energy Method (IEEE 1584-2018)")
                  : t("chat.chartArcTitle", "Arc Flash Distance & PPE Envelope")}
              </span>
            </h4>
            <bdi dir="ltr" className="text-xs font-mono px-2 py-0.5 rounded bg-[var(--bg-elevated)] border border-[var(--border-primary)] text-[var(--text-primary)]">
              {arcIsReference
                ? arcFlash.governing_case
                  ? `${t("chat.chartArcGoverningCase", "governing case")}: ${arcFlash.governing_case}`
                  : t("chat.chartArcReference", "reference")
                : arcFlash.ppe_category
                  ? `PPE Cat ${arcFlash.ppe_category}`
                  : arcHazard?.label}
            </bdi>
          </div>

          <div className="grid grid-cols-3 gap-2 text-xs">
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-secondary)] text-xs">{t("chat.chartArcEnergy", "Incident Energy")}</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                <bdi dir="ltr">
                  {arcFlash.incident_energy_cal_cm2 !== null
                    ? `${arcFlash.incident_energy_cal_cm2.toFixed(2)} cal/cm²`
                    : "N/A"}
                </bdi>
              </div>
            </div>
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-secondary)] text-xs">{t("chat.chartArcDistance", "Working Distance")}</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                <bdi dir="ltr">
                  {arcFlash.working_distance_mm !== null
                    ? `${Math.round(arcFlash.working_distance_mm)} mm`
                    : "495 mm ref"}
                </bdi>
              </div>
            </div>
            <div className="p-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
              <div className="text-[var(--text-secondary)] text-xs">{t("chat.chartArcBoundary", "Arc Flash Boundary")}</div>
              <div className="font-mono font-bold text-[var(--text-primary)]">
                <bdi dir="ltr">
                  {arcFlash.arc_flash_boundary_mm !== null
                    ? `${Math.round(arcFlash.arc_flash_boundary_mm)} mm`
                    : "N/A"}
                </bdi>
              </div>
            </div>
          </div>

          {arcHazard && (
            <div className="space-y-1">
              <div className="flex justify-between text-xs text-[var(--text-secondary)]">
                <bdi dir="ltr">{arcHazard.label}</bdi>
                <bdi dir="ltr" className="font-mono">{arcHazard.pct}% scale</bdi>
              </div>
              <div className="h-2 rounded-full bg-[var(--bg-elevated)] overflow-hidden border border-[var(--border-primary)]">
                <div className={`h-full ${arcHazard.barClass}`} style={{ width: `${arcHazard.pct}%` }} />
              </div>
            </div>
          )}

          <p className="text-xs text-amber-300/90 flex items-center gap-1.5">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
            <span>
              {arcIsReference
                ? t(
                    "chat.chartArcReferenceDisclaimer",
                    "Incident energy method: both arcing-current cases were calculated and the higher incident energy governs. No PPE category is assigned — the arc rating and the label are decided by a protection engineer.",
                  )
                : t(
                    "chat.chartArcDisclaimer",
                    "Working-distance visual reference only — formal field labeling requires PE-stamped IEEE 1584 review.",
                  )}
            </span>
          </p>
        </div>
      )}
    </div>
  );
}

export default ResultsCharts;
