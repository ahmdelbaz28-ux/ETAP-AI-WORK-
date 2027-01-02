// UI components are intentionally complex for feature-rich DX
import { motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowLeft,
  BarChart3,
  CheckCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  FileText,
  FolderKanban,
  Package,
  Play,
  ShieldCheck,
  XCircle,
  Zap,
} from "lucide-react";
import { Suspense, lazy, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useParams, useSearchParams } from "react-router";

const LazyResultsCharts = lazy(() => import("../components/viewer/ResultsCharts"));
import ModalBackdrop from "../components/ModalBackdrop";
import ModalHeader from "../components/ModalHeader";
import {
  Badge,
  Button,
  Card,
  CardHeader,
  TabPanels,
  Tabs,
  Toggle,
  useTabState,
} from "../components/ui";
import { useNotify } from "../context/NotificationContext";
import {
  fetchStudyTaskStatus,
  getProject,
  listProjects,
  runStudy,
  runStudyAsync,
  type Project,
} from "../lib/api";
import { API_BASE_URL } from "../lib/api-config";
import { studyCategories } from "../lib/studyCategories";
import { cn } from "../utils/helpers";

import { ContextHelpButton } from "../components/help/ContextHelpButton";

// Resolve a study status code into a localized user-facing message.
// Extracted to a helper to avoid nested ternaries inline.
function getStudyStatusMessage(status: string, t: (key: string) => string): string {
  if (status === "dry_run") return t("studyRun.dryRunCompleted");
  if (status === "completed") return t("studyRun.completed");
  return `${ t("studyRun.failed") }: ${ status }`;
}

// Select options for study parameters (extracted from StudyRun to reduce
// its cognitive complexity — the chain of conditional option groups now
// lives in a flat lookup map instead of 6 nested conditions).
const STUDY_SELECT_OPTIONS: Record<
  string,
  ReadonlyArray<{ readonly value: string; readonly label: string }>
> = {
  method: [
    { value: "newton-raphson", label: "Newton-Raphson" },
  ],
  standard: [
    { value: "iec60909", label: "IEC 60909" },
    { value: "ieee1584", label: "IEEE 1584" },
  ],
  fault_type: [
    { value: "three_phase", label: "Three-Phase" },
    { value: "line_to_ground", label: "Line-to-Ground" },
    { value: "line_to_line", label: "Line-to-Line" },
    { value: "double_line_to_ground", label: "Double Line-to-Ground" },
  ],
  starting_method: [
    { value: "across_the_line", label: "Across-the-Line" },
    { value: "star_delta", label: "Star-Delta" },
    { value: "vsd", label: "VSD" },
  ],
  objective: [
    { value: "min_cost", label: "Minimize Cost" },
    { value: "min_loss", label: "Minimize Loss" },
    { value: "max_load", label: "Maximize Load" },
  ],
  optimization_type: [
    { value: "placement", label: "Capacitor & DER Placement" },
    { value: "filter_design", label: "Harmonic Filter Design (IEEE 519)" },
    { value: "pso_coordination", label: "Protection Coordination (PSO)" },
    { value: "ac_opf", label: "Continuous AC-OPF" },
    { value: "pareto", label: "Multi-Objective Pareto Exploration" },
  ],
  electrode_config: [
    { value: "VCB", label: "VCB (Vertical Electrodes in Box)" },
    { value: "VCBB", label: "VCBB (Vertical Electrodes with Barrier in Box)" },
    { value: "HCB", label: "HCB (Horizontal Electrodes in Box)" },
    { value: "VOA", label: "VOA (Vertical Electrodes in Open Air)" },
    { value: "HOA", label: "HOA (Horizontal Electrodes in Open Air)" },
  ],
  enclosure_type: [
    { value: "box", label: "Enclosed Box" },
    { value: "open_air", label: "Open Air" },
  ],
};

function renderSelectOptions(paramName: string, defaultValue: unknown): React.ReactNode {
  const options = STUDY_SELECT_OPTIONS[paramName];
  if (options) {
    return options.map((o) => (
      <option key={o.value} value={o.value}>
        {o.label}
      </option>
    ));
  }
  // Fallback for unknown select params: show the default value as the only option
  return <option value={String(defaultValue)}>{String(defaultValue)}</option>;
}

// One-line diagram SVG component for study results visualization
function OneLineDiagram() {
  return (
    <div className="bg-[var(--bg-primary)] rounded-lg p-4 border border-[var(--border-primary)]">
      <div className="flex items-center justify-between mb-3">
        <h4 className="text-sm font-semibold text-[var(--text-secondary)]">
          System One-Line Diagram
        </h4>
        <Badge variant="info" size="sm">
          Simplified View
        </Badge>
      </div>
      <svg
        viewBox="0 0 600 300"
        className="w-full h-auto"
        style={{ minHeight: 200 }}
        role="img"
        aria-label="Study diagram"
      >
        <title>Study diagram</title>
        {/* Grid */}
        <defs>
          <pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse">
            <path
              d="M 20 0 L 0 0 0 20"
              fill="none"
              stroke="var(--border-primary)"
              strokeWidth="0.5"
            />
          </pattern>
        </defs>
        <rect width="600" height="300" fill="url(#grid)" />

        {/* Bus 1 - Slack */}
        <line x1="50" y1="100" x2="250" y2="100" className="one-line-bus" />
        <circle cx="50" cy="100" r="15" className="one-line-generator" />
        <text
          x="50"
          y="104"
          textAnchor="middle"
          fill="var(--text-primary)"
          fontSize="10"
          fontWeight="bold"
        >
          G1
        </text>
        <text x="50" y="130" textAnchor="middle" fill="var(--color-engine-voltage)" fontSize="9">
          1.05 pu
        </text>
        <text x="150" y="90" textAnchor="middle" fill="var(--text-tertiary)" fontSize="9">
          Bus 1 (Slack)
        </text>

        {/* Line 1-2 */}
        <line
          x1="250"
          y1="100"
          x2="400"
          y2="100"
          stroke="var(--color-surface-400)"
          strokeWidth="1.5"
        />
        <text x="325" y="90" textAnchor="middle" fill="var(--text-muted)" fontSize="8">
          L1: R=0.01 X=0.05
        </text>

        {/* Bus 2 - PV */}
        <line x1="400" y1="100" x2="550" y2="100" className="one-line-bus" />
        <circle cx="400" cy="60" r="12" className="one-line-generator" />
        <text
          x="400"
          y="64"
          textAnchor="middle"
          fill="var(--text-primary)"
          fontSize="9"
          fontWeight="bold"
        >
          G2
        </text>
        <line
          x1="400"
          y1="72"
          x2="400"
          y2="100"
          stroke="var(--color-engine-power)"
          strokeWidth="1.5"
        />
        <text x="475" y="90" textAnchor="middle" fill="var(--text-tertiary)" fontSize="9">
          Bus 2 (PV)
        </text>

        {/* Transformer symbol */}
        <circle cx="400" cy="160" r="10" className="one-line-transformer" />
        <circle cx="400" cy="180" r="10" className="one-line-transformer" />
        <line
          x1="400"
          y1="100"
          x2="400"
          y2="150"
          stroke="var(--color-engine-impedance)"
          strokeWidth="1.5"
        />

        {/* Bus 3 - PQ */}
        <line x1="300" y1="200" x2="500" y2="200" className="one-line-bus" />
        <line
          x1="400"
          y1="190"
          x2="400"
          y2="200"
          stroke="var(--color-engine-impedance)"
          strokeWidth="1.5"
        />

        {/* Load symbol */}
        <polygon points="350,230 380,230 365,260" className="one-line-load" />
        <line
          x1="365"
          y1="200"
          x2="365"
          y2="230"
          stroke="var(--color-engine-current)"
          strokeWidth="1.5"
        />
        <text x="365" y="275" textAnchor="middle" fill="var(--color-engine-current)" fontSize="9">
          1.0 + j0.3
        </text>
        <text x="400" y="215" textAnchor="middle" fill="var(--text-tertiary)" fontSize="9">
          Bus 3 (PQ)
        </text>

        {/* Voltage labels */}
        <rect
          x="245"
          y="104"
          width="30"
          height="14"
          rx="3"
          fill="var(--color-engine-voltage)"
          opacity="0.2"
        />
        <text
          x="260"
          y="114"
          textAnchor="middle"
          fill="var(--color-engine-voltage)"
          fontSize="8"
          fontWeight="bold"
        >
          1.05
        </text>
        <rect
          x="395"
          y="104"
          width="30"
          height="14"
          rx="3"
          fill="var(--color-engine-voltage)"
          opacity="0.2"
        />
        <text
          x="410"
          y="114"
          textAnchor="middle"
          fill="var(--color-engine-voltage)"
          fontSize="8"
          fontWeight="bold"
        >
          1.00
        </text>

        {/* Legend */}
        <rect
          x="10"
          y="260"
          width="180"
          height="35"
          rx="4"
          fill="var(--bg-card)"
          stroke="var(--border-primary)"
        />
        <circle cx="25" cy="272" r="4" className="one-line-generator" />
        <text x="33" y="276" fill="var(--text-muted)" fontSize="7">
          Generator
        </text>
        <line x1="80" y1="272" x2="95" y2="272" className="one-line-bus" />
        <text x="100" y="276" fill="var(--text-muted)" fontSize="7">
          Bus
        </text>
        <polygon points="140,268 150,268 145,276" className="one-line-load" />
        <text x="155" y="276" fill="var(--text-muted)" fontSize="7">
          Load
        </text>
        <text x="25" y="290" fill="var(--text-muted)" fontSize="7">
          Voltage in pu
        </text>
      </svg>
    </div>
  );
}

// Helper to download real calculated results as JSON
function downloadResultJson(result: Record<string, unknown>, studyType?: string) {
  const jsonStr = JSON.stringify(result, null, 2);
  const blob = new Blob([jsonStr], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `etap-${ studyType || "study" }-result-${ Date.now() }.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// Helper to download real calculated results as CSV
function downloadResultCsv(result: Record<string, unknown>, studyType?: string) {
  const data = ((result.data || result.results || {}) as Record<string, unknown>);
  const rows: Array<[string, string, string]> = [
    ["Parameter / Metric", "Value", "Units / Context"],
  ];
  for (const [key, val] of Object.entries(data)) {
    if (typeof val === "object" && val !== null) {
      rows.push([key, JSON.stringify(val), "Structured Data"]);
    } else {
      rows.push([key, String(val ?? "N/A"), ""]);
    }
  }
  const csvContent = rows
    .map((r) => r.map((cell) => `"${ cell.replace(/"/g, '""') }"`).join(","))
    .join("\n");
  const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `etap-${ studyType || "study" }-result-${ Date.now() }.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// Helper to format metric values without synthetic fallback numbers
/** Owner round 4: a result of the IEEE 1584-2018 reference path (incident energy method). */
export function isReferenceArcFlash(data: Record<string, unknown>): boolean {
  return (
    data.model_type === "ieee1584_2018_reference" &&
    typeof data.calculation_engine === "string" &&
    data.calculation_engine.startsWith("arcflash@")
  );
}

function formatMetricValue(val: unknown): string {
  if (val === null || val === undefined || val === "") {
    return "Not returned";
  }
  if (typeof val === "number") {
    if (Number.isNaN(val)) return "Not returned";
    return String(val);
  }
  const s = String(val).trim();
  return s.length > 0 ? s : "Not returned";
}

// Enhanced Engineering Result Summary Component
function ResultSummary({
  result,
  studyType,
}: {
  readonly result: Record<string, unknown>;
  readonly studyType?: string;
}) {
  const data = (result.data || result.results || {}) as Record<string, unknown>;
  const capabilityId = String(result.study_type || result.capability_id || studyType || "study");
  const durationMs = result.duration_ms ? Number(result.duration_ms) : null;
  let warnings: string[] = [];
  if (Array.isArray(result.warnings)) {
    warnings = result.warnings as string[];
  } else if (Array.isArray(data.warnings)) {
    warnings = data.warnings as string[];
  }

  const rawEvidence = String(result.evidence_category || data.evidence_category || "");
  const rawCompliance = String(result.compliance_status || data.compliance_status || result.compliance || "");

  let evidenceCategory = rawEvidence;
  if (!evidenceCategory) {
    if (rawCompliance === "REFERENCE_BENCHMARK_MATCH" || rawCompliance.includes("Benchmark")) {
      evidenceCategory = "REFERENCE_BENCHMARK_MATCH";
    } else if (rawCompliance === "SAFETY_LIMITS_CHECK_PASSED") {
      evidenceCategory = "SAFETY_LIMITS_CHECK_PASSED";
    } else if (rawCompliance === "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL") {
      evidenceCategory = "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL";
    } else if (rawCompliance === "ENGINEERING_INVARIANTS_PASS") {
      evidenceCategory = "ENGINEERING_INVARIANTS_PASS";
    } else if (capabilityId === "arc_flash") {
      evidenceCategory = isReferenceArcFlash(data) ? "IEEE_1584_2018_REFERENCE" : "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL";
    } else {
      evidenceCategory = "UNVERIFIED";
    }
  }
  if (capabilityId === "arc_flash" && isReferenceArcFlash(data)) {
    evidenceCategory = "IEEE_1584_2018_REFERENCE";
  }

  const isEducational =
    evidenceCategory === "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" ||
    (rawCompliance.includes("EDUCATIONAL") && !isReferenceArcFlash(data)) ||
    (capabilityId === "arc_flash" && !isReferenceArcFlash(data));

  const isEarthGrid = capabilityId === "earth_grid";

  // Derive key engineering metrics based on study type with NO synthetic fallbacks
  const metrics: Array<{ label: string; value: string; unit: string; icon: typeof Zap }> = [];

  if (capabilityId === "load_flow") {
    const buses = (data.bus_voltages || data.buses || data.bus_results || {}) as Record<string, unknown>;
    const busCount = Object.keys(buses).length > 0 ? Object.keys(buses).length : (data.bus_count as number | undefined);
    const busValue = busCount !== undefined ? String(busCount) : "Not returned";
    const losses = data.losses ?? data.total_losses_mw ?? data.losses_mw;
    const lossesVal = formatMetricValue(losses);
    const solverName = formatMetricValue(data.solver || data.method || "Newton-Raphson");
    metrics.push(
      { label: "Buses Solved", value: busValue, unit: "nodes", icon: Zap },
      { label: "Solver Method", value: solverName, unit: "Full AC", icon: BarChart3 },
      { label: "System Losses", value: lossesVal, unit: "MW", icon: AlertTriangle },
      { label: "Execution Time", value: durationMs !== null ? `${ durationMs }ms` : "Not returned", unit: "elapsed", icon: Clock },
    );
  } else if (capabilityId === "short_circuit") {
    const ik = data.fault_current_ka ?? data.ik_ka ?? data.ik_ss_ka ?? data.ik_ss;
    const ip = data.peak_current_ka ?? data.ip_ka ?? data.ip;
    const standardName = formatMetricValue(data.standard || data.method || "IEC 60909-0");
    metrics.push(
      { label: "Symmetrical Fault Current (Ik'')", value: formatMetricValue(ik), unit: "kA", icon: Zap },
      { label: "Peak Short-Circuit Current (ip)", value: formatMetricValue(ip), unit: "kA", icon: BarChart3 },
      { label: "Standard Method", value: standardName, unit: "Sequence Networks", icon: ShieldCheck },
      { label: "Duration", value: durationMs !== null ? `${ durationMs }ms` : "Not returned", unit: "ms", icon: Clock },
    );
  } else if (capabilityId === "arc_flash") {
    const ie = data.incident_energy_cal_cm2 ?? data.incident_energy;
    const afb = data.arc_flash_boundary_mm ?? data.boundary_mm;
    const wd = data.working_distance_mm ?? data.working_distance;
    metrics.push(
      { label: "Incident Energy", value: formatMetricValue(ie), unit: "cal/cm²", icon: Zap },
      { label: "Arc Flash Boundary", value: formatMetricValue(afb), unit: "mm", icon: AlertTriangle },
      { label: "Working Distance", value: formatMetricValue(wd), unit: "mm", icon: BarChart3 },
      isReferenceArcFlash(data)
        ? {
            label: "Method",
            value: "IEEE 1584-2018 incident energy",
            unit:
              typeof data.governing_case === "string" && data.governing_case
                ? `governing: ${data.governing_case}`
                : "no PPE category",
            icon: Clock,
          }
        : { label: "Hazard Category", value: "Educational Only", unit: "Non-Certified", icon: Clock },
    );
  } else if (capabilityId === "earth_grid") {
    const safety = (data.safety_evaluation || data.safety || {}) as Record<string, unknown>;
    const gridDesign = (data.grid_design || {}) as Record<string, unknown>;
    const mv = (data.mesh_voltage || gridDesign.mesh_voltage || {}) as Record<string, unknown>;
    const tv = (data.touch_voltage || gridDesign.touch_voltage || {}) as Record<string, unknown>;
    const sv = (data.step_voltage || gridDesign.step_voltage || {}) as Record<string, unknown>;

    const eMesh = data.E_mesh_V ?? safety.E_mesh_V ?? mv.E_mesh_V ?? mv.mesh_voltage_v;
    const eTouch = data.E_touch_V ?? safety.E_touch_V ?? tv.E_touch_perimeter_V ?? tv.E_touch_V;
    const eStep = data.E_step_V ?? safety.E_step_V ?? sv.E_step_V ?? sv.step_voltage_v;
    const allowableTouch = data.E_touch_allowable_V ?? safety.E_touch_allowable_V ?? (data.allowable_limits as any)?.E_touch_allowable_V;

    let safetyVal = "NOT_EVALUATED";
    if (data.safety_status === "SAFETY_LIMITS_CHECK_PASSED" || safety.safety_status === "SAFETY_LIMITS_CHECK_PASSED") {
      safetyVal = "LIMITS PASSED";
    } else if (data.safety_status === "UNSAFE_LIMITS_EXCEEDED" || safety.safety_status === "UNSAFE_LIMITS_EXCEEDED") {
      safetyVal = "LIMITS EXCEEDED";
    } else if (data.safety_status || safety.safety_status) {
      safetyVal = String(data.safety_status || safety.safety_status);
    } else if (eMesh !== undefined && allowableTouch !== undefined) {
      safetyVal = "EVALUATED";
    }

    metrics.push(
      { label: "Mesh Voltage (Em)", value: formatMetricValue(eMesh), unit: "V", icon: Zap },
      { label: "Touch Voltage (Et)", value: formatMetricValue(eTouch), unit: "V", icon: BarChart3 },
      { label: "Step Voltage (Es)", value: formatMetricValue(eStep), unit: "V", icon: AlertTriangle },
      { label: "Safety Status", value: safetyVal, unit: "Numerical Limits", icon: ShieldCheck },
    );
  } else {
    // Generic fallback for other capabilities
    metrics.push(
      { label: "Calculation Status", value: formatMetricValue(result.status || "completed"), unit: "status", icon: CheckCircle2 },
      { label: "Capability ID", value: capabilityId, unit: "standard engine", icon: BarChart3 },
      { label: "Compliance Scope", value: rawCompliance ? rawCompliance.slice(0, 18) : "Not returned", unit: "governance", icon: ShieldCheck },
      { label: "Duration", value: durationMs !== null ? `${ durationMs }ms` : "Not returned", unit: "elapsed", icon: Clock },
    );
  }

  // Render badge strictly reflecting validated evidence
  const renderValidationBadge = () => {
    if (evidenceCategory === "REFERENCE_BENCHMARK_MATCH") {
      return (
        <Badge variant="success" dot>
          Benchmark Verified (IEEE/IEC Exact Match)
        </Badge>
      );
    }
    if (
      evidenceCategory === "SAFETY_LIMITS_CHECK_PASSED" ||
      (isEarthGrid &&
        (data.safety_status === "SAFETY_LIMITS_CHECK_PASSED" ||
          (data.safety_evaluation as any)?.safety_status === "SAFETY_LIMITS_CHECK_PASSED"))
    ) {
      return (
        <Badge variant="success" dot>
          SAFETY_LIMITS_CHECK_PASSED
        </Badge>
      );
    }
    if (evidenceCategory === "ENGINEERING_INVARIANTS_PASS") {
      return (
        <Badge variant="info" dot>
          Physical Invariants Verified
        </Badge>
      );
    }
    if (isEducational) {
      return (
        <Badge variant="warning" dot>
          NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL
        </Badge>
      );
    }
    if (
      evidenceCategory === "UNSAFE_LIMITS_EXCEEDED" ||
      (isEarthGrid &&
        (data.safety_status === "UNSAFE_LIMITS_EXCEEDED" ||
          (data.safety_evaluation as any)?.safety_status === "UNSAFE_LIMITS_EXCEEDED"))
    ) {
      return (
        <Badge variant="danger" dot>
          Safety Limits Exceeded
        </Badge>
      );
    }
    if (evidenceCategory === "EXPECTED_POLICY_BLOCK") {
      return (
        <Badge variant="warning" dot>
          Policy Blocked (Governance Gate)
        </Badge>
      );
    }
    return (
      <Badge variant="neutral" dot>
        UNVERIFIED
      </Badge>
    );
  };

  return (
    <div className="flex flex-col gap-4">
      {/* 1. Header Bar: Identity, Method, Validation Category Badge */}
      <div className="flex flex-wrap items-center justify-between gap-2 p-3 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-primary)]">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
            Capability:
          </span>
          <Badge variant="info">{capabilityId}</Badge>
          <span className="text-xs text-[var(--text-tertiary)]">|</span>
          <span className="text-xs text-[var(--text-secondary)]">
            Solver: <span className="font-mono text-[var(--text-primary)] font-semibold">{String(data.solver || data.method || "Deterministic Analytical")}</span>
          </span>
        </div>

        {/* Validation Category Badge */}
        <div className="flex items-center gap-2">
          {renderValidationBadge()}
        </div>
      </div>

      {/* 2. Key Calculated Values Grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {metrics.map((m) => {
          const Icon = m.icon;
          return (
            <div
              key={m.label}
              className="bg-[var(--bg-primary)] rounded-lg p-3 text-center border border-[var(--border-primary)] shadow-xs"
            >
              <Icon className="w-4 h-4 text-brand-400 mx-auto mb-1" />
              <p className="text-base font-bold text-[var(--text-primary)] font-mono truncate" title={m.value}>
                {m.value}
              </p>
              <p className="text-[10px] text-[var(--text-muted)] mt-0.5 truncate" title={`${ m.label } (${ m.unit })`}>
                {m.label} <span className="text-[9px] text-[var(--text-tertiary)] font-mono">({m.unit})</span>
              </p>
            </div>
          );
        })}
      </div>

      {/* 3. Standards & Engineering Disclaimers */}
      {isEducational && (
        <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200 flex items-start gap-2.5">
          <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
          <div className="flex flex-col gap-0.5">
            <p className="font-semibold text-amber-300">
              Mandatory Disclaimer: NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL
            </p>
            <p className="text-amber-200/90 text-[11px] leading-relaxed">
              This arc flash screening implements simplified parametric hazard evaluation. It is strictly prohibited from being used for certified industrial arc flash label printing or NFPA 70E PPE category selection in live facilities without full IEEE 1584-2018 multi-configuration engineering stamp.
            </p>
          </div>
        </div>
      )}

      {isEarthGrid && (
        <div className="p-3 rounded-lg bg-blue-500/10 border border-blue-500/30 text-xs text-blue-200 flex items-start gap-2.5">
          <ShieldCheck className="w-4 h-4 text-blue-400 shrink-0 mt-0.5" />
          <div className="flex flex-col gap-0.5">
            <p className="font-semibold text-blue-300">
              Earth Grid Safety Evaluation Status: {String(data.safety_status || (data.safety_evaluation as any)?.safety_status || rawCompliance || "EVALUATED")}
            </p>
            <p className="text-blue-200/90 text-[11px] leading-relaxed">
              Calculated mesh voltage, step voltage, and touch voltage have been evaluated against explicitly provided numerical thresholds. Passing this numerical safety limits comparison does not constitute formal third-party certification of full IEEE 80 compliance.
            </p>
          </div>
        </div>
      )}

      {/* Warnings & User Review Notice */}
      {warnings.length > 0 && (
        <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300">
          <p className="font-semibold mb-1">Calculation Warnings & Review Notices:</p>
          <ul className="list-disc list-inside space-y-0.5 text-[11px] text-amber-200/90">
            {warnings.map((w, idx) => (
              <li key={idx}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* A-01 Non-mutating Solver Tuning Suggestion (requires explicit user approval) */}
      {typeof data.solver_tuning_suggestion === "object" &&
        data.solver_tuning_suggestion !== null && (
          <div
            className="p-3 rounded-lg bg-sky-500/10 border border-sky-500/25 text-xs text-sky-200"
            data-testid="solver-tuning-suggestion"
          >
            <p className="font-semibold text-sky-300 mb-1">
              Solver Tuning Suggestion ({String((data.solver_tuning_suggestion as Record<string, unknown>).category ?? "profile")}) — Requires User Approval
            </p>
            <p className="text-[11px] font-mono text-sky-100/90">
              Recommended: tol={String(((data.solver_tuning_suggestion as Record<string, Record<string, unknown>>).recommended)?.tolerance ?? "")} | max_iter={String(((data.solver_tuning_suggestion as Record<string, Record<string, unknown>>).recommended)?.max_iterations ?? "")} | damping={String(((data.solver_tuning_suggestion as Record<string, Record<string, unknown>>).recommended)?.damping_factor ?? "")}
            </p>
          </div>
        )}

      {/* 4. Customer-Facing Real Export Actions */}
      <div className="flex items-center justify-between pt-2 border-t border-[var(--border-primary)]">
        <span className="text-[11px] text-[var(--text-tertiary)]">
          Export real persisted calculation results & validation metadata:
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => downloadResultJson(result, capabilityId)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium bg-[var(--bg-elevated)] hover:bg-[var(--bg-input)] text-[var(--text-primary)] border border-[var(--border-primary)] transition-colors cursor-pointer"
            data-testid="export-result-json-btn"
          >
            <Download className="w-3.5 h-3.5 text-brand-400" />
            <span>Download JSON</span>
          </button>
          <button
            type="button"
            onClick={() => downloadResultCsv(result, capabilityId)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium bg-[var(--bg-elevated)] hover:bg-[var(--bg-input)] text-[var(--text-primary)] border border-[var(--border-primary)] transition-colors cursor-pointer"
            data-testid="export-result-csv-btn"
          >
            <FileText className="w-3.5 h-3.5 text-brand-400" />
            <span>Download CSV</span>
          </button>
        </div>
      </div>
    </div>
  );
}

const ARC_FLASH_DEMO_DEFAULTS: Record<string, string | number> = {
  voltage_kv: 0.48,
  bolted_fault_ka: 30,
  clearing_time_s: 0.1,
  working_distance_mm: 610,
  gap_mm: 32,
  enclosure_width_mm: 508,
  enclosure_height_mm: 508,
  enclosure_depth_mm: 508,
};

export default function StudyRun() {
  // NOSONAR(S3776): Study run page — complexity from polling state machine + multi-step form; decomposition tracked as separate refactor
  const { studyType } = useParams<{ studyType: string }>();
  const [searchParams] = useSearchParams();
  const queryProjectId = searchParams.get("projectId") || searchParams.get("project_id");
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { notify } = useNotify();
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [dryRun, setDryRun] = useState(false);
  const [useBenchmark, setUseBenchmark] = useState(false);
  const [showFullResult, setShowFullResult] = useState(false);
  const { activeTab, setActiveTab } = useTabState("diagram");

  const [projects, setProjects] = useState<Project[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string>(queryProjectId || "");
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [loadingProjects, setLoadingProjects] = useState(false);
  const [loadingProject, setLoadingProject] = useState(false);
  const [arcFlashDemoActive, setArcFlashDemoActive] = useState(false);

  const [showComponentPicker, setShowComponentPicker] = useState(false);
  const [libraryComponents, setLibraryComponents] = useState<
    Array<{ id: string; name: string; type: string; category: string; specs?: Record<string, unknown> }>
  >([]);
  const [loadingLibrary, setLoadingLibrary] = useState(false);
  const [selectedComponent, setSelectedComponent] = useState<{
    name: string;
    specs?: Record<string, unknown>;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoadingProjects(true);
    listProjects("active")
      .then((res) => {
        if (!cancelled && res?.projects) {
          setProjects(res.projects);
          if (queryProjectId && res.projects.some((p) => p.id === queryProjectId)) {
            setSelectedProjectId(queryProjectId);
          } else if (!selectedProjectId && res.projects.length > 0) {
            const stored = typeof localStorage !== "undefined" ? localStorage.getItem("etap_last_project_id") : null;
            const targetId = stored && res.projects.some((p) => p.id === stored) ? stored : res.projects[0].id;
            setSelectedProjectId(targetId);
          }
        }
      })
      .catch(() => {
        // Fallback for offline / unauthenticated states
      })
      .finally(() => {
        if (!cancelled) setLoadingProjects(false);
      });
    return () => {
      cancelled = true;
    };
  }, [queryProjectId]);

  useEffect(() => {
    if (!selectedProjectId) {
      setSelectedProject(null);
      return;
    }
    let cancelled = false;
    setLoadingProject(true);
    getProject(selectedProjectId)
      .then((proj) => {
        if (!cancelled) {
          setSelectedProject(proj);
          if (typeof localStorage !== "undefined") {
            localStorage.setItem("etap_last_project_id", proj.id);
          }
        }
      })
      .catch((err) => {
        if (!cancelled) {
          notify("error", `Failed to load project: ${ err instanceof Error ? err.message : "Not found" }`);
          setSelectedProject(null);
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingProject(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedProjectId, notify]);

  const openComponentPicker = async () => {
    setShowComponentPicker(true);
    setLoadingLibrary(true);
    try {
      const res = await fetch(`${ API_BASE_URL }/api/v1/components?verified=true&page_size=50`);
      if (res.ok) {
        const data = await res.json();
        setLibraryComponents(data.components || []);
      }
    } catch {
      notify("error", "Failed to load components from library");
    } finally {
      setLoadingLibrary(false);
    }
  };

  const applyComponent = (comp: { name: string; specs?: Record<string, unknown> }) => {
    setSelectedComponent(comp);
    setShowComponentPicker(false);
    notify("success", `Applied specs from "${ comp.name }" to study!`);
  };

  const normalizedStudyType = studyType?.replaceAll("-", "_");
  const category = studyCategories.find(
    (s) =>
      s.id === studyType ||
      s.id === normalizedStudyType ||
      s.id.replaceAll("_", "-") === studyType,
  );

  const isNetworkDependent = category
    ? [
      "load_flow",
      "short_circuit",
      "fault",
      "harmonic_analysis",
      "optimal_power_flow",
      "transient_stability",
      "motor_starting",
    ].includes(category.id)
    : false;

  const projectNetworkModel = (selectedProject?.system_config as Record<string, unknown> | null) || null;
  const projectBuses = projectNetworkModel?.buses as unknown[] | Record<string, unknown> | undefined;
  let busCount = 0;
  if (Array.isArray(projectBuses)) {
    busCount = projectBuses.length;
  } else if (projectBuses && typeof projectBuses === "object") {
    busCount = Object.keys(projectBuses).length;
  }
  const hasValidProjectModel = Boolean(projectNetworkModel && busCount > 0);
  const canSubmit = !isNetworkDependent || hasValidProjectModel || useBenchmark;

  if (!studyType || !category) {
    return (
      <div className="text-center py-12">
        <p className="text-[var(--text-tertiary)]">{t("common.noData")}</p>
        <button
          onClick={() => navigate("/studies")}
          className="mt-3 text-brand-400 hover:underline text-sm"
          type="button"
        >
          &larr; {t("studyRun.backToStudies")}
        </button>
      </div>
    );
  }

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    if (isNetworkDependent && !hasValidProjectModel && !useBenchmark) {
      notify(
        "error",
        "Network Model Required: Please select a customer project with an imported network model, or enable IEEE 9-Bus Benchmark Demo mode.",
      );
      return;
    }

    setRunning(true);
    const formData = new FormData(e.currentTarget);
    const params: Record<string, unknown> = {};
    formData.forEach((v, k) => {
      const strVal = String(v).trim();
      const numVal = Number(strVal);
      params[k] = !isNaN(numVal) && strVal !== "" ? numVal : v;
    });
    params.use_benchmark = useBenchmark;

    if (selectedProjectId) {
      params.project_id = selectedProjectId;
    }
    if (hasValidProjectModel && !useBenchmark) {
      params.system = projectNetworkModel;
    }

    try {
      const res = await runStudy(category.id, params, dryRun);
      setResult(res as unknown as Record<string, unknown> | null);
      const notifyType =
        res.status === "dry_run" || res.status === "completed" ? "success" : "error";
      const notifyMsg = getStudyStatusMessage(res.status, t);
      notify(notifyType, notifyMsg);
    } catch (err) {
      // On failure, clear the stale result so the empty state is shown
      // (the error is communicated via toast, not the result panel).
      setResult(null);
      notify(
        "error",
        `${ t("studyRun.failed") }: ${ err instanceof Error ? err.message : "Unknown error" }`,
      );
    } finally {
      setRunning(false);
    }
  };

  const handleRunAsync = async () => {
    if (!category || !canSubmit) return;
    setRunning(true);
    const params: Record<string, unknown> = { use_benchmark: useBenchmark };
    if (selectedProjectId) params.project_id = selectedProjectId;
    if (hasValidProjectModel && !useBenchmark) params.system = projectNetworkModel;
    try {
      const accepted = await runStudyAsync(category.id, params, dryRun);
      notify("info", `Queued async task ${ accepted.task_id }`);
      const statusPayload = await fetchStudyTaskStatus(accepted.task_id);
      setResult(statusPayload);
    } catch (err) {
      notify(
        "error",
        err instanceof Error ? err.message : "Async background worker is unavailable in this profile.",
      );
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }}>
        <div className="flex items-center gap-3">
          <Button
            variant="ghost"
            size="icon"
            onClick={() => navigate("/studies")}
            icon={ArrowLeft}
          />
          <div className="p-2.5 rounded-xl bg-brand-500/10 border border-brand-500/20">
            <span className="text-2xl">{category.icon}</span>
          </div>
          <div className="flex-1">
            <h2 className="text-2xl font-bold text-[var(--text-primary)]">{category.name}</h2>
            <div className="flex items-center gap-2">
              <p className="text-[var(--text-tertiary)] text-sm">{category.description}</p>
              <ContextHelpButton contextId="studies.overview" />
            </div>
          </div>
          {category.standard && <Badge variant="brand">{category.standard}</Badge>}
        </div>
      </motion.div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Form */}
        <Card padding="lg">
          <div className="flex items-center justify-between mb-2">
            <CardHeader
              title="Parameters"
              subtitle="Configure the study execution"
              icon={<Zap className="w-4 h-4" />}
            />
            <Button
              variant="secondary"
              size="sm"
              icon={Package}
              type="button"
              onClick={openComponentPicker}
            >
              From Library
            </Button>
          </div>

          {selectedComponent && (
            <div className="flex items-center justify-between p-3 rounded-xl bg-brand-500/10 border border-brand-500/20 text-xs mb-4">
              <div className="flex items-center gap-2">
                <Package className="w-4 h-4 text-brand-400" />
                <span>
                  Using component specs: <strong>{selectedComponent.name}</strong>
                </span>
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setSelectedComponent(null)}
              >
                Reset
              </Button>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-5">
            {/* Customer Project & Network Model Selector */}
            <div className="space-y-3 p-4 rounded-xl bg-[var(--bg-primary)] border border-[var(--border-primary)]">
              <div className="flex items-center justify-between">
                <label
                  htmlFor="project-select"
                  className="text-xs font-semibold text-[var(--text-secondary)] uppercase tracking-wider flex items-center gap-1.5"
                >
                  <FolderKanban className="w-3.5 h-3.5 text-brand-400" />
                  Target Customer Project
                </label>
                {selectedProject && (
                  <Badge variant={hasValidProjectModel ? "success" : "warning"} size="sm">
                    {hasValidProjectModel ? `${ busCount } Buses Loaded` : "No Model Saved"}
                  </Badge>
                )}
              </div>
              <select
                id="project-select"
                value={selectedProjectId}
                onChange={(e) => setSelectedProjectId(e.target.value)}
                disabled={loadingProjects || loadingProject}
                className="w-full px-3 py-2 bg-[var(--bg-input)] border border-[var(--border-primary)] rounded-lg text-sm text-[var(--text-primary)] focus:border-brand-500 outline-none"
              >
                <option value="">-- No Project Selected (Unbound) --</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} {p.system_config ? "(Network Model Available)" : "(No Model)"}
                  </option>
                ))}
              </select>

              {selectedProject && hasValidProjectModel && !useBenchmark && (
                <div className="text-xs text-green-400/90 flex items-center gap-1.5 pt-1">
                  <CheckCircle className="w-3.5 h-3.5 text-green-400 shrink-0" />
                  <span>
                    Bound to customer project <strong>{selectedProject.name}</strong> network model.
                  </span>
                </div>
              )}

              {selectedProject && !hasValidProjectModel && !useBenchmark && (
                <div className="text-xs text-amber-300/90 flex items-center gap-1.5 pt-1">
                  <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                  <span>
                    Selected project has no saved network model. Please import or configure a network model, or toggle Benchmark Demo mode.
                  </span>
                </div>
              )}

              {isNetworkDependent && !hasValidProjectModel && !useBenchmark && (
                <div className="p-2.5 rounded-lg bg-red-500/10 border border-red-500/20 text-xs text-red-300 flex items-center gap-2">
                  <XCircle className="w-4 h-4 text-red-400 shrink-0" />
                  <span>
                    <strong>STUDY BLOCKED:</strong> {category.name} requires an electrical network topology. Select a project with a model or enable IEEE 9-Bus Benchmark Demo mode below.
                  </span>
                </div>
              )}
            </div>

            <Toggle
              checked={dryRun}
              onChange={setDryRun}
              label={t("studyRun.dryRun")}
              description="Validate inputs without computation"
            />

            <Toggle
              checked={useBenchmark}
              onChange={setUseBenchmark}
              label="IEEE 9-Bus Benchmark Model"
              description="Explicitly run study with IEEE 9-bus benchmark system (Demo Mode)"
            />

            {useBenchmark && (
              <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300 flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
                <span>
                  <strong>BENCHMARK DEMO MODE:</strong> Running calculation using IEEE 9-bus reference benchmark network (NOT customer facility data).
                </span>
              </div>
            )}

            {category.id === "arc_flash" && (
              <div className="p-3.5 rounded-xl bg-red-500/10 border border-red-500/30 text-xs space-y-2">
                <div className="flex items-center gap-2 text-red-400 font-bold tracking-wide">
                  <AlertTriangle className="w-4 h-4 text-red-400 shrink-0" />
                  <span>NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL</span>
                </div>
                <p className="text-red-200/90 leading-relaxed">
                  Arc Flash calculation uses a simplified empirical screening equation. It is <strong>NOT</strong> compliant with IEEE 1584-2018. It must <strong>NOT</strong> be used for certified PPE selection, equipment labeling, or production safety authorization.
                </p>
                <div className="flex items-center gap-2 pt-1">
                  <Button
                    variant="secondary"
                    size="sm"
                    type="button"
                    onClick={() => setArcFlashDemoActive(!arcFlashDemoActive)}
                  >
                    {arcFlashDemoActive ? "Clear Demo Values (Require Explicit Input)" : "Load Educational Demo Parameters"}
                  </Button>
                  {arcFlashDemoActive && (
                    <Badge variant="warning" size="sm">
                      Demo Mode Active
                    </Badge>
                  )}
                </div>
              </div>
            )}

            <hr className="border-[var(--border-primary)]" />

            {/* Parameters */}
            <div className="grid grid-cols-1 gap-4">
              {category.params.map((p) => {
                const effectiveDefault =
                  category.id === "arc_flash" && arcFlashDemoActive
                    ? (ARC_FLASH_DEMO_DEFAULTS[p.name] ?? p.default)
                    : p.default;

                return (
                  <div key={`${ p.name }-${ arcFlashDemoActive }`}>
                    <label
                      htmlFor={p.name}
                      className="block text-sm font-medium text-[var(--text-secondary)] mb-1.5 capitalize"
                    >
                      {p.label || p.name.replaceAll("_", " ")}
                    </label>
                    {p.type === "select" ? (
                      <select
                        id={p.name}
                        name={p.name}
                        defaultValue={effectiveDefault}
                        className="w-full px-3 py-2.5 bg-[var(--bg-input)] border border-[var(--border-primary)] rounded-lg text-[var(--text-primary)] text-sm focus:border-brand-500 focus:ring-1 focus:ring-brand-500/30 outline-none transition-colors"
                      >
                        {renderSelectOptions(p.name, effectiveDefault)}
                      </select>
                    ) : (
                      <input
                        id={p.name}
                        type={p.type}
                        name={p.name}
                        defaultValue={effectiveDefault}
                        placeholder={p.default === "" ? "Required explicit value" : undefined}
                        className="w-full px-3 py-2.5 bg-[var(--bg-input)] border border-[var(--border-primary)] rounded-lg text-[var(--text-primary)] text-sm focus:border-brand-500 focus:ring-1 focus:ring-brand-500/30 outline-none transition-colors mono-engineering"
                      />
                    )}
                  </div>
                );
              })}
            </div>

            {/* Submit */}
            <div className="flex flex-col gap-2">
              <Button
                type="submit"
                variant="primary"
                size="lg"
                loading={running}
                disabled={!canSubmit}
                icon={Play}
                className="w-full"
                data-testid="run-study-button"
              >
                {dryRun ? t("studyRun.validateStudy") : t("studyRun.runStudy")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                loading={running}
                disabled={!canSubmit}
                onClick={handleRunAsync}
                data-testid="run-study-async-button"
              >
                Queue Background Task (Async)
              </Button>
            </div>
          </form>
        </Card>

        {/* Visualization / Results */}
        <div className="space-y-4">
          {result ? (
            <>
              {/* Dim overlay when re-running so user sees stale data is being replaced */}
              <div className={cn(running && "opacity-50 pointer-events-none transition-opacity")}>
                {/* Result Status */}
                <Card
                  padding="md"
                  data-testid="study-result-card"
                  className={cn(
                    result.status === "completed" || result.status === "dry_run"
                      ? "border-green-500/30 bg-green-500/5"
                      : "border-red-500/30 bg-red-500/5",
                  )}
                >
                  <div className="flex items-center gap-2 mb-3">
                    {result.status === "completed" || result.status === "dry_run" ? (
                      <CheckCircle className="text-green-400 w-5 h-5" />
                    ) : (
                      <XCircle className="text-red-400 w-5 h-5" />
                    )}
                    <h3 className="text-base font-semibold text-[var(--text-primary)]">
                      {t("studyRun.studyResult")}
                    </h3>
                    <div className="flex items-center gap-2 ml-auto">
                      {!!(result as Record<string, unknown>)?.data &&
                        !!(result.data as Record<string, unknown>)?.risk_score && (
                          <span
                            className={cn(
                              "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-semibold uppercase tracking-wider",
                              (result.data as Record<string, unknown>).risk_score === "low" &&
                              "bg-green-500/20 text-green-400 border border-green-500/30",
                              (result.data as Record<string, unknown>).risk_score === "medium" &&
                              "bg-yellow-500/20 text-yellow-400 border border-yellow-500/30",
                              (result.data as Record<string, unknown>).risk_score === "high" &&
                              "bg-orange-500/20 text-orange-400 border border-orange-500/30",
                              (result.data as Record<string, unknown>).risk_score === "critical" &&
                              "bg-red-500/20 text-red-400 border border-red-500/30",
                            )}
                          >
                            <span
                              className={cn(
                                "w-1.5 h-1.5 rounded-full",
                                (result.data as Record<string, unknown>).risk_score === "low" &&
                                "bg-green-400",
                                (result.data as Record<string, unknown>).risk_score === "medium" &&
                                "bg-yellow-400",
                                (result.data as Record<string, unknown>).risk_score === "high" &&
                                "bg-orange-400",
                                (result.data as Record<string, unknown>).risk_score ===
                                "critical" && "bg-red-400",
                              )}
                            />
                            {(result.data as Record<string, unknown>).risk_score as string}
                          </span>
                        )}
                      <Badge
                        variant={
                          result.status === "completed" || result.status === "dry_run"
                            ? "success"
                            : "danger"
                        }
                      >
                        {String(result.status)}
                      </Badge>
                      {Boolean(result.resultId || result.result_id) && (
                        <span
                          className="text-xs text-[var(--text-muted)] font-mono hidden sm:inline"
                          data-testid="result-id-badge"
                        >
                          ID: {String(result.resultId || result.result_id)}
                        </span>
                      )}
                    </div>
                  </div>
                  <ResultSummary result={result} studyType={studyType} />
                  {result.persistence_status === "failed" && (
                    <div
                      className="mt-3 p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs flex items-start gap-2"
                      data-testid="persistence-failure-banner"
                    >
                      <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                      <div>
                        <p className="font-semibold">Result Not Persisted</p>
                        <p className="text-amber-200/90 mt-0.5">
                          Calculation output is available, but the durable history record could not be saved
                          {result.persistence_error ? `: ${ String(result.persistence_error) }` : "."}
                        </p>
                      </div>
                    </div>
                  )}
                  {Boolean(
                    (result as Record<string, unknown>).compliance_disclaimer ||
                    ((result as Record<string, unknown>).data as Record<string, unknown> | undefined)?.compliance_disclaimer,
                  ) && (
                      <div
                        className="mt-3 p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs flex items-start gap-2"
                        data-testid="compliance-disclaimer-banner"
                      >
                        <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                        <div>
                          <p className="font-semibold">
                            {String(
                              (result as Record<string, unknown>).compliance_status ||
                              ((result as Record<string, unknown>).data as Record<string, unknown> | undefined)?.compliance_status ||
                              "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
                            )}
                          </p>
                          <p className="text-amber-200/90 mt-0.5">
                            {String(
                              (result as Record<string, unknown>).compliance_disclaimer ||
                              ((result as Record<string, unknown>).data as Record<string, unknown> | undefined)?.compliance_disclaimer,
                            )}
                          </p>
                        </div>
                      </div>
                    )}
                </Card>

                {/* Tabs for different views */}
                <Card padding="md">
                  <Tabs
                    tabs={[
                      { id: "diagram", label: "One-Line Diagram" },
                      { id: "charts", label: "Charts & Curves" },
                      { id: "data", label: "Raw Data" },
                    ]}
                    activeTab={activeTab}
                    onChange={setActiveTab}
                  />
                  <TabPanels>
                    {activeTab === "diagram" && <OneLineDiagram />}
                    {activeTab === "charts" && (
                      <Suspense
                        fallback={
                          <div className="text-xs text-[var(--text-muted)] py-4">
                            Loading charts...
                          </div>
                        }
                      >
                        <LazyResultsCharts summary={result as Record<string, unknown>} />
                      </Suspense>
                    )}
                    {activeTab === "data" && (
                      <div className="relative">
                        <button
                          onClick={() => setShowFullResult(!showFullResult)}
                          className="absolute top-2 right-2 p-1.5 rounded-md hover:bg-[var(--bg-elevated)] text-[var(--text-muted)] hover:text-[var(--text-primary)] transition-colors"
                          type="button"
                        >
                          {showFullResult ? (
                            <ChevronUp className="w-4 h-4" />
                          ) : (
                            <ChevronDown className="w-4 h-4" />
                          )}
                        </button>
                        <pre
                          className={cn(
                            "text-xs text-[var(--text-secondary)] overflow-x-auto bg-[var(--bg-primary)] rounded-lg p-4 font-mono leading-relaxed border border-[var(--border-primary)]",
                            !showFullResult && "max-h-96 overflow-y-auto",
                          )}
                        >
                          {JSON.stringify(result, null, 2)}
                        </pre>
                      </div>
                    )}
                  </TabPanels>
                </Card>
              </div>
            </>
          ) : (
            <Card padding="lg">
              <div className="text-center py-12">
                <div className="w-16 h-16 rounded-full bg-[var(--bg-elevated)] flex items-center justify-center mx-auto mb-4">
                  <Zap className="w-8 h-8 text-[var(--text-muted)]" />
                </div>
                <h3 className="text-base font-medium text-[var(--text-secondary)]">Ready to Run</h3>
                <p className="text-sm text-[var(--text-muted)] mt-1 max-w-xs mx-auto">
                  Configure the parameters and click Run Study to see results and visualizations
                  here.
                </p>
              </div>
            </Card>
          )}
        </div>
      </div>

      {showComponentPicker && (
        <ModalBackdrop onClose={() => setShowComponentPicker(false)}>
          <div className="bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded-2xl max-w-lg w-full max-h-[80vh] overflow-y-auto shadow-2xl p-6">
            <ModalHeader
              title="Select Standard Component"
              icon={Package}
              onClose={() => setShowComponentPicker(false)}
            />
            <p className="text-xs text-[var(--text-muted)] -mt-2 mb-4">
              Choose a verified standard cable, transformer, or breaker to populate study parameters
            </p>

            {loadingLibrary && (
              <p className="text-xs text-[var(--text-muted)] text-center py-6">
                Loading library components...
              </p>
            )}
            {!loadingLibrary && libraryComponents.length === 0 && (
              <p className="text-xs text-[var(--text-muted)] text-center py-6">
                No verified components found in library.
              </p>
            )}
            {!loadingLibrary && libraryComponents.length > 0 && (
              <div className="space-y-2 max-h-96 overflow-y-auto">
                {libraryComponents.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => applyComponent(c)}
                    className="w-full text-left p-3 rounded-xl bg-[var(--bg-primary)] border border-[var(--border-primary)] hover:border-brand-500/50 hover:bg-[var(--bg-hover)] transition-all flex items-center justify-between"
                  >
                    <div>
                      <span className="text-[10px] uppercase font-bold text-brand-400">
                        {c.type} • {c.category}
                      </span>
                      <p className="text-xs font-semibold text-[var(--text-primary)]">{c.name}</p>
                    </div>
                    <span className="text-xs text-brand-400 font-medium">Select &rarr;</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </ModalBackdrop>
      )}
    </div>
  );
}
