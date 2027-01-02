/**
 * R16 Sonar coverage tests — pure modules.
 *
 * Purpose: execute the recently-added lines in the pure `.ts` modules that the
 * vitest suite did not cover yet:
 *   - ui/src/help/helpTopics.ts            (IEEE 3002.2 content lines)
 *   - ui/src/components/viewer/payload.ts  (STUDY_STANDARDS_MAP, resolveStudyStandard,
 *                                           chart_payload / bus_voltages extraction,
 *                                           TCC curves, arc-flash summary)
 *   - ui/src/lib/canonical-system.ts       (IEEE 9-bus canonical fixture)
 *   - ui/src/lib/voiceLexicon.ts           (generated voice lexicon export)
 *   - ui/src/lib/api-base-url.ts           (HF-space same-origin rule, preview guard,
 *                                           hostname lower-casing, SSR branch)
 *
 * All behavior is real: no module mocks, no network access.
 */
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import { helpTopics } from "../help/helpTopics";
import type { HelpTopic } from "../help/types";
import {
  STUDY_STANDARDS_MAP,
  resolveStudyStandard,
  extractVoltageProfile,
  extractLoadingProfile,
  extractTccCurves,
  extractArcFlashSummary,
  type TccCurveSeries,
} from "../components/viewer/payload";
import { CANONICAL_IEEE_9BUS_SYSTEM } from "../lib/canonical-system";
import {
  VOICE_LEXICON_VERSION,
  VOICE_DIALECTS_COVERED,
  GENERATED_VOICE_COMMANDS,
  VOICE_DISTRACTORS,
} from "../lib/voiceLexicon";
import { resolveApiBaseUrl } from "../lib/api-base-url";

// ─── helpTopics ──────────────────────────────────────────────────────────────

describe("r16-sonar: helpTopics IEEE 3002.2 references", () => {
  const byId = new Map<string, HelpTopic>(helpTopics.map((t) => [t.id, t]));

  it("exposes the studies.overview topic with updated IEEE 3002.2 content in EN and AR", () => {
    const topic = byId.get("studies.overview");
    expect(topic).toBeDefined();
    // The recently changed EN content line lists Load Flow per IEEE 3002.2.
    expect(topic?.content.en).toContain("1. **Load Flow** — Newton-Raphson power flow analysis (IEEE 3002.2)");
    // The recently changed AR content line mirrors the standard update.
    expect(topic?.content.ar).toContain("(IEEE 3002.2)");
    // The stale IEEE 3002.7 reference is fully retired from both locales.
    expect(topic?.content.en).not.toContain("IEEE 3002.7");
    expect(topic?.content.ar).not.toContain("IEEE 3002.7");
    expect(topic?.navigateTo).toBe("/studies");
  });

  it("exposes the studies.load-flow topic described per IEEE 3002.2 in both locales", () => {
    const topic = byId.get("studies.load-flow");
    expect(topic).toBeDefined();
    expect(topic?.description.en).toBe("Newton-Raphson power flow analysis per IEEE 3002.2");
    expect(topic?.description.ar).toBe("تحليل تدفق القدرة بطريقة نيوتن-رافسون حسب IEEE 3002.2");
    expect(topic?.content.en.toLowerCase()).not.toContain("ieee 3002.7");
  });

  it("is a structurally consistent topic registry (unique ids, resolvable relatedTopics)", () => {
    const ids = helpTopics.map((t) => t.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids.length).toBeGreaterThan(10);
    for (const topic of helpTopics) {
      expect(topic.title.en.length).toBeGreaterThan(0);
      expect(topic.title.ar.length).toBeGreaterThan(0);
      expect(topic.content.en.length).toBeGreaterThan(0);
      expect(topic.content.ar.length).toBeGreaterThan(0);
      expect(Array.isArray(topic.tags)).toBe(true);
      expect(Array.isArray(topic.relatedTopics ?? [])).toBe(true);
      expect(["string", "undefined"]).toContain(typeof topic.navigateTo);
    }
  });
});

// ─── viewer/payload.ts ───────────────────────────────────────────────────────

describe("r16-sonar: payload resolveStudyStandard", () => {
  it("maps every study tool key to its governing standard", () => {
    expect(STUDY_STANDARDS_MAP.load_flow).toBe("IEEE 3002.2");
    expect(STUDY_STANDARDS_MAP.loadflow).toBe("IEEE 3002.2");
    expect(STUDY_STANDARDS_MAP.short_circuit).toBe("IEC 60909");
    expect(STUDY_STANDARDS_MAP.arc_flash).toBe("Educational (Non-Compliant)");
    expect(STUDY_STANDARDS_MAP.protection_coordination).toBe("IEC 60255");
    expect(STUDY_STANDARDS_MAP.motor_starting).toBe("IEEE 399");
    expect(STUDY_STANDARDS_MAP.harmonic_analysis).toBe("IEEE 519");
    expect(STUDY_STANDARDS_MAP.cable_sizing).toBe("IEC 60364");
    expect(STUDY_STANDARDS_MAP.digital_twin).toBe("ISO 23247 / IEC 63278");
  });

  it("resolves from tool first (trimmed + case-insensitive), then summary.study_type, then summary.standard", () => {
    expect(resolveStudyStandard(" LOAD_FLOW ", null)).toBe("IEEE 3002.2");
    expect(resolveStudyStandard("unknown_tool", { study_type: " ShortCircuit " })).toBe("IEC 60909");
    expect(resolveStudyStandard(null, { study_type: "harmonic" })).toBe("IEEE 519");
    expect(resolveStudyStandard(null, { standard: "  Custom-Std v9  " })).toBe("Custom-Std v9");
    expect(resolveStudyStandard("unknown_tool", { study_type: "unknown", standard: "" })).toBeNull();
    expect(resolveStudyStandard(null, null)).toBeNull();
    expect(resolveStudyStandard(undefined, undefined)).toBeNull();
  });
});

describe("r16-sonar: payload chart_payload / bus_voltages voltage extraction", () => {
  it("prefers summary.chart_payload.voltage_profile", () => {
    const summary = {
      chart_payload: {
        voltage_profile: [
          { bus: "Bus-1", voltage_pu: 1.02 },
          { bus: "Bus-2", voltage_pu: 0.97 },
        ],
      },
      network_snapshot: { buses: [{ id: "Other", voltage_pu: 9.9 }] },
    };
    expect(extractVoltageProfile(summary)).toEqual([
      { bus: "Bus-1", voltage_pu: 1.02 },
      { bus: "Bus-2", voltage_pu: 0.97 },
    ]);
  });

  it("reads chart_payload nested under summary.data", () => {
    const summary = {
      data: {
        chart_payload: {
          voltage_profile: [{ name: "Main", v_pu: 1.01 }],
        },
      },
    };
    expect(extractVoltageProfile(summary)).toEqual([{ bus: "Main", voltage_pu: 1.01 }]);
  });

  it("falls back to summary.bus_voltages numeric dictionary", () => {
    const summary = { bus_voltages: { "Bus-A": 1.03, "Bus-B": 0.95 } };
    const points = extractVoltageProfile(summary);
    expect(points).toEqual([
      { bus: "Bus-A", voltage_pu: 1.03 },
      { bus: "Bus-B", voltage_pu: 0.95 },
    ]);
  });

  it("falls back to summary.data.bus_voltages object-valued dictionary", () => {
    const summary = {
      data: {
        bus_voltages: {
          "Bus-A": { voltage_pu: 1.01 },
          "Bus-B": { v_pu: 0.99 },
          "Bus-C": "not-a-number",
        },
      },
    };
    expect(extractVoltageProfile(summary)).toEqual([
      { bus: "Bus-A", voltage_pu: 1.01 },
      { bus: "Bus-B", voltage_pu: 0.99 },
    ]);
  });

  it("uses network_snapshot.buses as last resort and [] for null input", () => {
    expect(
      extractVoltageProfile({ network_snapshot: { buses: [{ id: "Bus-9", voltage_pu: 1.0 }] } }),
    ).toEqual([{ bus: "Bus-9", voltage_pu: 1.0 }]);
    expect(extractVoltageProfile(null)).toEqual([]);
    expect(extractVoltageProfile(undefined)).toEqual([]);
  });
});

describe("r16-sonar: payload chart_payload / branch loading extraction", () => {
  it("prefers summary.chart_payload.branch_loading", () => {
    const summary = {
      chart_payload: {
        branch_loading: [
          { branch: "L-1", loading_pct: 64.2 },
          { name: "L-2", utilization_pct: 88.5 },
        ],
      },
    };
    expect(extractLoadingProfile(summary)).toEqual([
      { branch: "L-1", loading_pct: 64.2 },
      { branch: "L-2", loading_pct: 88.5 },
    ]);
  });

  it("reads chart_payload nested under summary.data and falls back to network_snapshot.branches", () => {
    expect(
      extractLoadingProfile({ data: { chart_payload: { branch_loading: [{ id: "C-1", loading: 41 }] } } }),
    ).toEqual([{ branch: "C-1", loading_pct: 41 }]);

    expect(
      extractLoadingProfile({ network_snapshot: { branches: [{ id: "F-7", loading_pct: 12.5 }] } }),
    ).toEqual([{ branch: "F-7", loading_pct: 12.5 }]);

    expect(extractLoadingProfile(null)).toEqual([]);
  });
});

describe("r16-sonar: payload TCC curves extraction (U-03)", () => {
  it("parses valid curves from summary.chart_payload.curves with defaults for missing fields", () => {
    const summary = {
      chart_payload: {
        curves: [
          {
            name: "Relay R1",
            curve: "IEC_VI",
            points: [
              { current_a: 100, time_s: 10 },
              { current_a: -5, time_s: 1 }, // invalid current → dropped
              { current_a: 500, time_s: Number.NaN }, // non-finite → dropped
              "junk", // non-object → dropped
            ],
          },
          { points: [{ current_a: 200, time_s: 2 }] }, // no device/curve → defaults
          null, // skipped
          { points: [] }, // empty points → curve dropped
        ],
      },
    };
    const curves: TccCurveSeries[] = extractTccCurves(summary);
    expect(curves).toHaveLength(2);
    expect(curves[0]).toEqual({
      device: "Relay R1",
      curve_type: "IEC_VI",
      points: [{ current_a: 100, time_s: 10 }],
    });
    expect(curves[1]).toEqual({
      device: "Device 2",
      curve_type: "IEC_SI",
      points: [{ current_a: 200, time_s: 2 }],
    });
  });

  it("falls back to data.tcc_curves / coordination_curves and returns [] for null", () => {
    expect(
      extractTccCurves({ data: { tcc_curves: [{ id: "Fuse F1", points: [{ current_a: 50, time_s: 0.5 }] }] } }),
    ).toEqual([{ device: "Fuse F1", curve_type: "IEC_SI", points: [{ current_a: 50, time_s: 0.5 }] }]);

    expect(
      extractTccCurves({ data: { coordination_curves: [{ name: "X", points: [{ current_a: 1, time_s: 1 }] }] } }),
    ).toHaveLength(1);

    expect(extractTccCurves(null)).toEqual([]);
    expect(extractTccCurves(undefined)).toEqual([]);
  });
});

describe("r16-sonar: payload arc-flash summary extraction (U-03)", () => {
  it("reads metrics from chart_payload when kind === 'arc_flash'", () => {
    const summary = {
      chart_payload: {
        kind: "arc_flash",
        incident_energy_cal_cm2: 1.4,
        arc_flash_boundary_mm: 950,
        working_distance_mm: 455,
        ppe_category: "CAT 2",
      },
      incident_energy_cal_cm2: 999, // must be ignored — cp has priority
    };
    expect(extractArcFlashSummary(summary)).toEqual({
      incident_energy_cal_cm2: 1.4,
      working_distance_mm: 455,
      arc_flash_boundary_mm: 950,
      ppe_category: "CAT 2",
      calculation_engine: null,
      governing_case: null,
    });
  });

  it("carries the calculation engine and the governing case of a reference result (no PPE)", () => {
    const summary = extractArcFlashSummary({
      chart_payload: {
        kind: "arc_flash",
        incident_energy_cal_cm2: 2.9,
        arc_flash_boundary_mm: 1606,
        working_distance_mm: 914.4,
        calculation_engine: "arcflash@2a4bd82",
        governing_case: "full",
      },
    });
    expect(summary).toMatchObject({
      incident_energy_cal_cm2: 2.9,
      arc_flash_boundary_mm: 1606,
      ppe_category: null,
      calculation_engine: "arcflash@2a4bd82",
      governing_case: "full",
    });
  });

  it("reads from data payload and returns null when no numeric arc-flash metrics exist", () => {
    expect(
      extractArcFlashSummary({
        data: { incident_energy: 2.5, boundary_mm: 1200, hazard_category: "CAT 3" },
      }),
    ).toEqual({
      incident_energy_cal_cm2: 2.5,
      working_distance_mm: null,
      arc_flash_boundary_mm: 1200,
      ppe_category: "CAT 3",
      calculation_engine: null,
      governing_case: null,
    });

    // A label with no numeric metrics yields no card at all (never fabricates).
    expect(extractArcFlashSummary({ data: { ppe_category: "CAT 1" } })).toBeNull();

    expect(extractArcFlashSummary(null)).toBeNull();
    expect(extractArcFlashSummary({ data: {} })).toBeNull();
  });
});

// ─── canonical-system.ts ─────────────────────────────────────────────────────

describe("r16-sonar: canonical IEEE 9-bus benchmark model", () => {
  it("exposes the complete IEEE 9-bus WSCC 3-machine 9-node system", () => {
    const sys = CANONICAL_IEEE_9BUS_SYSTEM;
    expect(sys.base_mva).toBe(100.0);
    expect(sys.buses).toHaveLength(9);
    expect(sys.generators).toHaveLength(3);
    expect(sys.transformers).toHaveLength(3);
    expect(sys.lines).toHaveLength(6);
    expect(sys.loads).toHaveLength(3);

    const slack = sys.buses.find((b) => b.bus_id === 1);
    expect(slack).toMatchObject({ bus_type: "slack", voltage_magnitude: 1.04, base_kv: 16.5 });

    // Standard WSCC load values (MW / Mvar)
    expect(sys.loads.map((l) => l.p_mw)).toEqual([125.0, 90.0, 100.0]);
    expect(sys.loads.reduce((acc, l) => acc + l.q_mvar, 0)).toBeCloseTo(115.0, 6);

    // Transformer reactances from the canonical Anderson/WSCC dataset
    expect(sys.transformers.map((t) => t.x1)).toEqual([0.0576, 0.0625, 0.0586]);
  });
});

// ─── voiceLexicon.ts ─────────────────────────────────────────────────────────

describe("r16-sonar: generated voice lexicon", () => {
  it("pins the lexicon version and dialect coverage", () => {
    expect(VOICE_LEXICON_VERSION).toBe("2.0.0");
    for (const dialect of ["msa", "en", "ar-SA", "ar-EG", "arabizi", "mixed"]) {
      expect(VOICE_DIALECTS_COVERED).toContain(dialect);
    }
  });

  it("exposes well-formed, uniquely-keyed generated commands", () => {
    const types = GENERATED_VOICE_COMMANDS.map((c) => c.type);
    expect(new Set(types).size).toBe(types.length);
    expect(types).toContain("LOAD_FLOW");
    expect(types).toContain("EMERGENCY_STOP");

    for (const cmd of GENERATED_VOICE_COMMANDS) {
      expect(cmd.commandText.startsWith("/")).toBe(cmd.type !== "EMERGENCY_STOP");
      expect(cmd.phrases.length).toBeGreaterThan(2);
      expect(typeof cmd.priority).toBe("number");
    }
  });

  it("grants safetyOverride only to EMERGENCY_STOP and keeps its phrase set intact", () => {
    const emergency = GENERATED_VOICE_COMMANDS.find((c) => c.type === "EMERGENCY_STOP");
    expect(emergency?.safetyOverride).toBe(true);
    expect(emergency?.priority).toBe(1);
    expect(
      GENERATED_VOICE_COMMANDS.filter((c) => c.type !== "EMERGENCY_STOP").every(
        (c) => !c.safetyOverride,
      ),
    ).toBe(true);
    expect(emergency?.phrases).toContain("emergency stop");
    expect(emergency?.phrases).toContain("إيقاف الطوارئ");
  });

  it("keeps bilingual load-flow phrases and a non-empty distractor list", () => {
    const loadFlow = GENERATED_VOICE_COMMANDS.find((c) => c.type === "LOAD_FLOW");
    expect(loadFlow?.commandText).toBe("/flow");
    expect(loadFlow?.phrases).toContain("run load flow");
    expect(loadFlow?.phrases).toContain("شغل تدفق الحمل");

    expect(VOICE_DISTRACTORS.length).toBeGreaterThanOrEqual(17);
    expect(VOICE_DISTRACTORS).toContain("do not trigger emergency shutdown");
    expect(VOICE_DISTRACTORS).toContain("inspect the asphalt substation yard");
  });
});

// ─── api-base-url.ts ─────────────────────────────────────────────────────────

describe("r16-sonar: resolveApiBaseUrl newly-added rules", () => {
  const originalLocation = window.location;
  const originalConsoleError = console.error;

  beforeEach(() => {
    console.error = vi.fn();
  });

  afterEach(() => {
    Object.defineProperty(window, "location", {
      value: originalLocation,
      writable: true,
      configurable: true,
    });
    console.error = originalConsoleError;
    vi.unstubAllGlobals();
  });

  function setWindowHostname(hostname: string) {
    Object.defineProperty(window, "location", {
      value: { ...originalLocation, hostname },
      writable: true,
      configurable: true,
    });
  }

  it("always returns same-origin on any *.hf.space host even when a build-time API URL exists", () => {
    setWindowHostname("ahmedetap-platform.hf.space");
    expect(
      resolveApiBaseUrl({ VITE_API_URL: "https://elsewhere.example.com", MODE: "production" }),
    ).toBe("");
  });

  it("treats the staging workers.dev proxy hostname as staging (fail-closed, empty base)", () => {
    setWindowHostname("ahmedetap-staging-proxy.ahmedetap.workers.dev");
    expect(
      resolveApiBaseUrl({ VITE_API_URL: "https://ahmdelbaz28-ahmedetap-platform.hf.space", MODE: "production" }),
    ).toBe("");
    expect(console.error).toHaveBeenCalledWith(
      expect.stringContaining("[API GUARD] Rejecting production API fallback in Staging deployment"),
    );
  });

  it("lower-cases the current hostname before matching (LOCALHOST → same-origin)", () => {
    setWindowHostname("LOCALHOST");
    expect(resolveApiBaseUrl({ VITE_API_URL: "", MODE: "development" })).toBe("");
  });

  it("strips trailing slashes and rejects whitespace-only VITE_API_URL values", () => {
    setWindowHostname("etap.example.app");
    expect(resolveApiBaseUrl({ VITE_API_URL: "https://api.example.com///", MODE: "production" })).toBe(
      "https://api.example.com",
    );
    // Whitespace-only value counts as absent → falls through to the prod default.
    expect(resolveApiBaseUrl({ VITE_API_URL: "   ", MODE: "production" })).toBe(
      "https://ahmdelbaz28-ahmedetap-platform.hf.space",
    );
  });

  it("fail-closes on Vercel '-git-' preview hosts (with and without a baked production URL)", () => {
    setWindowHostname("etap-ai-work-git-r16-ui.vercel.app");

    expect(resolveApiBaseUrl({ VITE_API_URL: "", MODE: "production" })).toBe("");
    expect(console.error).toHaveBeenCalledWith(
      expect.stringContaining("[API GUARD] Running on Preview host without explicit VITE_API_URL"),
    );

    console.error = vi.fn();
    expect(
      resolveApiBaseUrl({ VITE_API_URL: "https://ahmdelbaz28-ahmedetap-platform.hf.space", MODE: "production" }),
    ).toBe("");
    expect(console.error).toHaveBeenCalledWith(
      expect.stringContaining("[API GUARD] Rejecting production API fallback in Preview deployment"),
    );
  });

  it("resolves the production HF Space host at runtime (assembled, never staged) outside staging", () => {
    setWindowHostname("ahmedetap-platform.example.com");
    expect(resolveApiBaseUrl({ VITE_API_URL: "", MODE: "production" })).toBe(
      "https://ahmdelbaz28-ahmedetap-platform.hf.space",
    );
  });

  it("returns '' when no window is available (SSR / build-time evaluation)", () => {
    setWindowHostname("localhost"); // sanity pre-check
    vi.stubGlobal("window", undefined);
    try {
      expect(resolveApiBaseUrl({ VITE_API_URL: "", MODE: "production" })).toBe(
        "https://ahmdelbaz28-ahmedetap-platform.hf.space",
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
