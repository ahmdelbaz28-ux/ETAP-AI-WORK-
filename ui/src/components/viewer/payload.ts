/**
 * Payload display helpers for P6 viewers.
 *
 * We never invent wire schemas. These helpers only format whatever data the
 * backend actually delivered — redacting values whose key looks secret so a
 * raw JSON pane can never leak API keys, tokens, or passwords.
 */

import { isSecretKey, redactSecrets } from "../../lib/llm-utils";
export { isSecretKey, redactSecrets };

export const STUDY_STANDARDS_MAP: Record<string, string> = {
  load_flow: "IEEE 3002.2",
  loadflow: "IEEE 3002.2",
  short_circuit: "IEC 60909",
  shortcircuit: "IEC 60909",
  fault: "IEC 60909",
  arc_flash: "Educational (Non-Compliant)",
  arcflash: "Educational (Non-Compliant)",
  protection: "IEC 60255",
  protection_coordination: "IEC 60255",
  coordination: "IEC 60255",
  motor_starting: "IEEE 399",
  harmonic: "IEEE 519",
  harmonic_analysis: "IEEE 519",
  stability: "IEEE 399",
  transient_stability: "IEEE 399",
  cable_sizing: "IEC 60364",
  earth_grid: "IEEE 80",
  renewable: "IEEE 1547",
  bess: "IEC 62933",
  battery_storage: "IEC 62933",
  scada: "IEC 61850",
  digital_twin: "ISO 23247 / IEC 63278",
  data_import: "IEC 61850",
};

/** Resolve single authoritative standard from tool / summary.study_type cleanly. */
export function resolveStudyStandard(
  tool?: string | null,
  summary?: Record<string, unknown> | null,
): string | null {
  const rawTool = tool ? tool.trim().toLowerCase() : null;
  if (rawTool && STUDY_STANDARDS_MAP[rawTool]) {
    return STUDY_STANDARDS_MAP[rawTool];
  }
  const rawStudyType =
    summary && typeof summary.study_type === "string"
      ? summary.study_type.trim().toLowerCase()
      : null;
  if (rawStudyType && STUDY_STANDARDS_MAP[rawStudyType]) {
    return STUDY_STANDARDS_MAP[rawStudyType];
  }
  if (summary && typeof summary.standard === "string" && summary.standard.trim() !== "") {
    return summary.standard.trim();
  }
  return null;
}

export function toRedactedJson(value: unknown): string {
  try {
    return JSON.stringify(redactSecrets(value), null, 2);
  } catch {
    return String(value);
  }
}

// ─── Primitive extractor helpers (avoids S3358, S6551, reduces S3776) ───────

function getFieldString(record: Record<string, unknown>, keys: readonly string[]): string | null {
  for (const k of keys) {
    const val = record[k];
    if (typeof val === "string" && val.trim() !== "") {
      return val;
    }
    if (typeof val === "number" && !Number.isNaN(val)) {
      return String(val);
    }
  }
  return null;
}

function getFieldNumber(record: Record<string, unknown>, keys: readonly string[]): number | null {
  for (const k of keys) {
    const val = record[k];
    if (typeof val === "number" && !Number.isNaN(val)) {
      return val;
    }
  }
  return null;
}

// ─── Table row extraction helpers ──────────────────────────────────────────

/** A flat row for the Table tab – keys are column names, values are primitives. */
export type TableRow = Record<string, string | number | boolean | null>;

function toRows(arr: unknown): TableRow[] | null {
  if (!Array.isArray(arr)) return null;
  const rows: TableRow[] = arr
    .filter((item) => item !== null && typeof item === "object" && !Array.isArray(item))
    .map((item) => flattenObject(item as Record<string, unknown>));
  return rows.length > 0 ? rows : null;
}

function extractSnapshotRows(snap: unknown): TableRow[] | null {
  if (!snap || typeof snap !== "object") return null;
  if (Array.isArray(snap)) return toRows(snap);
  const snapRecord = snap as Record<string, unknown>;
  return toRows(snapRecord.buses) ?? toRows(snapRecord.branches);
}

function extractScalarRow(summary: Record<string, unknown>): TableRow {
  const scalarRow: TableRow = {};
  for (const [k, v] of Object.entries(summary)) {
    if (v === null || typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      scalarRow[k] = isSecretKey(k) ? "[REDACTED]" : v;
    }
  }
  return scalarRow;
}

function buildResult(rows: TableRow[]): { rows: TableRow[]; columns: string[] } {
  const columnSet = new Set<string>();
  for (const row of rows) {
    for (const k of Object.keys(row)) {
      columnSet.add(k);
    }
  }
  return { rows, columns: Array.from(columnSet) };
}

/**
 * Attempt to extract tabular rows from a result summary.
 *
 * Strategy (in priority order — never invents data):
 * 1. summary.results (array of objects)
 * 2. summary.network_snapshot.buses or branches
 * 3. summary.network_snapshot (if array)
 * 4. Flatten scalar top-level summary keys into a single row.
 */
export function extractTableData(summary: Record<string, unknown> | null | undefined): {
  rows: TableRow[];
  columns: string[];
} {
  if (!summary) return { rows: [], columns: [] };

  const fromResults = toRows(summary.results);
  if (fromResults) return buildResult(fromResults);

  const fromSnap = extractSnapshotRows(summary.network_snapshot);
  if (fromSnap) return buildResult(fromSnap);

  const scalarRow = extractScalarRow(summary);
  if (Object.keys(scalarRow).length > 0) return buildResult([scalarRow]);

  return { rows: [], columns: [] };
}

/** Flatten one level deep (nested objects become "parent.child" keys). */
function flattenObject(obj: Record<string, unknown>, prefix = ""): TableRow {
  const result: TableRow = {};
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (isSecretKey(k)) {
      result[key] = "[REDACTED]";
    } else if (v !== null && typeof v === "object" && !Array.isArray(v)) {
      Object.assign(result, flattenObject(v as Record<string, unknown>, key));
    } else if (
      typeof v === "string" ||
      typeof v === "number" ||
      typeof v === "boolean" ||
      v === null
    ) {
      result[key] = v;
    }
  }
  return result;
}

// ─── Chart data extraction ──────────────────────────────────────────────────

export interface VoltagePoint {
  bus: string;
  voltage_pu: number;
}

export interface LoadingPoint {
  branch: string;
  loading_pct: number;
}

const BUS_KEYS = ["bus", "name", "id"] as const;
const VOLTAGE_KEYS = ["voltage_pu", "v_pu", "voltage"] as const;
const BRANCH_KEYS = ["branch", "name", "id"] as const;
const LOADING_KEYS = ["loading_pct", "loading", "utilization_pct"] as const;

function parseVoltagePoint(item: unknown): VoltagePoint | null {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  const r = item as Record<string, unknown>;
  const bus = getFieldString(r, BUS_KEYS);
  const v = getFieldNumber(r, VOLTAGE_KEYS);
  if (bus !== null && v !== null) {
    return { bus, voltage_pu: v };
  }
  return null;
}

function extractVoltageFromArray(arr: unknown): VoltagePoint[] {
  if (!Array.isArray(arr)) return [];
  const points: VoltagePoint[] = [];
  for (const item of arr) {
    const pt = parseVoltagePoint(item);
    if (pt) points.push(pt);
  }
  return points;
}

/**
 * Extract voltage profile data from summary.
 * Reads `results` array or `network_snapshot.buses` — never invents values.
 */
export function extractVoltageProfile(
  summary: Record<string, unknown> | null | undefined,
): VoltagePoint[] {
  if (!summary) return [];

  const cp = (summary.chart_payload ?? (summary.data as Record<string, unknown> | undefined)?.chart_payload) as
    | Record<string, unknown>
    | undefined;
  if (cp && Array.isArray(cp.voltage_profile)) {
    const fromCp = extractVoltageFromArray(cp.voltage_profile);
    if (fromCp.length > 0) return fromCp;
  }

  const fromResults = extractVoltageFromArray(summary.results);
  if (fromResults.length > 0) return fromResults;

  const rawBusDict =
    summary.bus_voltages ??
    (summary.data as Record<string, unknown> | undefined)?.bus_voltages;
  if (rawBusDict && typeof rawBusDict === "object" && !Array.isArray(rawBusDict)) {
    const fromDict: VoltagePoint[] = [];
    for (const [bus, val] of Object.entries(rawBusDict as Record<string, unknown>)) {
      const n =
        typeof val === "number"
          ? val
          : val && typeof val === "object"
            ? getFieldNumber(val as Record<string, unknown>, VOLTAGE_KEYS)
            : null;
      if (n !== null) fromDict.push({ bus, voltage_pu: n });
    }
    if (fromDict.length > 0) return fromDict;
  }

  const snap = summary.network_snapshot;
  if (snap && typeof snap === "object" && !Array.isArray(snap)) {
    return extractVoltageFromArray((snap as Record<string, unknown>).buses);
  }
  return [];
}

function parseLoadingPoint(item: unknown): LoadingPoint | null {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  const r = item as Record<string, unknown>;
  const branch = getFieldString(r, BRANCH_KEYS);
  const pct = getFieldNumber(r, LOADING_KEYS);
  if (branch !== null && pct !== null) {
    return { branch, loading_pct: pct };
  }
  return null;
}

function extractLoadingFromArray(arr: unknown): LoadingPoint[] {
  if (!Array.isArray(arr)) return [];
  const points: LoadingPoint[] = [];
  for (const item of arr) {
    const pt = parseLoadingPoint(item);
    if (pt) points.push(pt);
  }
  return points;
}

/**
 * Extract branch loading data from summary.
 */
export function extractLoadingProfile(
  summary: Record<string, unknown> | null | undefined,
): LoadingPoint[] {
  if (!summary) return [];

  const cp = (summary.chart_payload ?? (summary.data as Record<string, unknown> | undefined)?.chart_payload) as
    | Record<string, unknown>
    | undefined;
  if (cp && Array.isArray(cp.branch_loading)) {
    const fromCp = extractLoadingFromArray(cp.branch_loading);
    if (fromCp.length > 0) return fromCp;
  }

  const fromResults = extractLoadingFromArray(summary.results);
  if (fromResults.length > 0) return fromResults;

  const snap = summary.network_snapshot;
  if (snap && typeof snap === "object" && !Array.isArray(snap)) {
    return extractLoadingFromArray((snap as Record<string, unknown>).branches);
  }
  return [];
}

// ─── TCC Curves & Arc Flash Visual Extractions (U-03) ──────────────────────

export interface TccPoint {
  readonly current_a: number;
  readonly time_s: number;
}

export interface TccCurveSeries {
  readonly device: string;
  readonly curve_type: string;
  readonly points: readonly TccPoint[];
}

export interface ArcFlashVisualSummary {
  readonly incident_energy_cal_cm2: number | null;
  readonly working_distance_mm: number | null;
  readonly arc_flash_boundary_mm: number | null;
  readonly ppe_category: string | null;
  /** Owner round 4: set for a result of the IEEE 1584-2018 reference path (incident energy
   * method): no PPE category is shown, the governing case is. */
  readonly calculation_engine: string | null;
  readonly governing_case: string | null;
}

function parseTccSeries(raw: unknown): TccCurveSeries[] {
  if (!Array.isArray(raw)) return [];
  const curves: TccCurveSeries[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const item = raw[i];
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const r = item as Record<string, unknown>;
    const device = getFieldString(r, ["device", "name", "id"]) ?? `Device ${i + 1}`;
    const curveType = getFieldString(r, ["curve_type", "curve"]) ?? "IEC_SI";
    const ptsRaw = Array.isArray(r.points) ? r.points : [];
    const pts: TccPoint[] = [];
    for (const p of ptsRaw) {
      if (!p || typeof p !== "object" || Array.isArray(p)) continue;
      const pr = p as Record<string, unknown>;
      const ia = typeof pr.current_a === "number" && Number.isFinite(pr.current_a) && pr.current_a > 0 ? pr.current_a : null;
      const ts = typeof pr.time_s === "number" && Number.isFinite(pr.time_s) && pr.time_s > 0 ? pr.time_s : null;
      if (ia !== null && ts !== null) pts.push({ current_a: ia, time_s: ts });
    }
    if (pts.length > 0) {
      curves.push({ device, curve_type: curveType, points: pts });
    }
  }
  return curves;
}

/** Extract Protection Coordination TCC curves without fabricating missing curves (U-03). */
export function extractTccCurves(
  summary: Record<string, unknown> | null | undefined,
): TccCurveSeries[] {
  if (!summary) return [];
  const data =
    summary.data && typeof summary.data === "object" && !Array.isArray(summary.data)
      ? (summary.data as Record<string, unknown>)
      : summary;
  const cp = (summary.chart_payload ?? data.chart_payload) as Record<string, unknown> | undefined;
  if (cp && Array.isArray(cp.curves)) {
    const parsed = parseTccSeries(cp.curves);
    if (parsed.length > 0) return parsed;
  }
  return parseTccSeries(data.tcc_curves ?? summary.tcc_curves ?? data.coordination_curves);
}

/** Extract Arc Flash IEEE 1584 / educational card summary metrics cleanly (U-03). */
export function extractArcFlashSummary(
  summary: Record<string, unknown> | null | undefined,
): ArcFlashVisualSummary | null {
  if (!summary) return null;
  const data =
    summary.data && typeof summary.data === "object" && !Array.isArray(summary.data)
      ? (summary.data as Record<string, unknown>)
      : summary;
  const cp = (summary.chart_payload ?? data.chart_payload) as Record<string, unknown> | undefined;
  const src = cp && cp.kind === "arc_flash" ? cp : data;

  const ie = getFieldNumber(src, ["incident_energy_cal_cm2", "incident_energy"]);
  const afb = getFieldNumber(src, ["arc_flash_boundary_mm", "boundary_mm"]);
  const wd = getFieldNumber(src, ["working_distance_mm", "working_distance"]);
  const ppe = getFieldString(src, ["ppe_category", "hazard_category"]);

  if (ie === null && afb === null && wd === null) {
    return null;
  }
  return {
    incident_energy_cal_cm2: ie,
    working_distance_mm: wd,
    arc_flash_boundary_mm: afb,
    ppe_category: ppe,
    calculation_engine: getFieldString(src, ["calculation_engine"]),
    governing_case: getFieldString(src, ["governing_case"]),
  };
}

// ─── Diagram node/edge extraction ──────────────────────────────────────────

export interface DiagramNode {
  id: string;
  type: "bus" | "gen" | "load";
  label: string;
  voltage_pu?: number;
}

export interface DiagramEdge {
  id: string;
  from: string;
  to: string;
  label?: string;
}

const ID_NAME_KEYS = ["id", "name"] as const;
const NAME_ID_KEYS = ["name", "id"] as const;
const FROM_KEYS = ["from_bus", "from"] as const;
const TO_KEYS = ["to_bus", "to"] as const;

function parseDiagramNodes(buses: unknown): DiagramNode[] {
  if (!Array.isArray(buses)) return [];
  const nodes: DiagramNode[] = [];
  for (const bus of buses) {
    if (!bus || typeof bus !== "object" || Array.isArray(bus)) continue;
    const r = bus as Record<string, unknown>;
    const id = getFieldString(r, ID_NAME_KEYS);
    if (!id) continue;
    const label = getFieldString(r, NAME_ID_KEYS) ?? id;
    const v = getFieldNumber(r, ["voltage_pu"]);
    nodes.push({
      id,
      type: "bus",
      label,
      voltage_pu: v ?? undefined,
    });
  }
  return nodes;
}

function parseDiagramEdges(branches: unknown): DiagramEdge[] {
  if (!Array.isArray(branches)) return [];
  const edges: DiagramEdge[] = [];
  for (const br of branches) {
    if (!br || typeof br !== "object" || Array.isArray(br)) continue;
    const r = br as Record<string, unknown>;
    const from = getFieldString(r, FROM_KEYS);
    const to = getFieldString(r, TO_KEYS);
    if (!from || !to) continue;
    const id = getFieldString(r, ID_NAME_KEYS) ?? `${from}-${to}`;
    const label = getFieldString(r, NAME_ID_KEYS) ?? undefined;
    edges.push({ id, from, to, label });
  }
  return edges;
}

/** Extract simplified one-line diagram nodes + edges from network_snapshot. */
export function extractDiagram(summary: Record<string, unknown> | null | undefined): {
  nodes: DiagramNode[];
  edges: DiagramEdge[];
} {
  if (!summary) return { nodes: [], edges: [] };

  const snap = summary.network_snapshot;
  if (!snap || typeof snap !== "object" || Array.isArray(snap)) return { nodes: [], edges: [] };

  const snapRecord = snap as Record<string, unknown>;
  return {
    nodes: parseDiagramNodes(snapRecord.buses),
    edges: parseDiagramEdges(snapRecord.branches),
  };
}
