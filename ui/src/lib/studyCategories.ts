/**
 * Ahmed etap Platform — Study Categories & Parameter Definitions
 */

export interface StudyParam {
  name: string;
  type: "number" | "text" | "select";
  default: string | number;
  label?: string;
  description?: string;
}

export interface StudyCategory {
  id: string;
  name: string;
  icon: string;
  lucideIcon: string;
  description: string;
  standard?: string;
  params: StudyParam[];
}

export const studyCategories: StudyCategory[] = [
  {
    id: "load_flow",
    name: "Load Flow Analysis",
    icon: "⚡",
    lucideIcon: "Zap",
    description:
      "Newton-Raphson power flow solver with voltage regulation and power loss analysis.",
    standard: "IEEE",
    params: [
      { name: "method", type: "select", default: "newton-raphson", label: "Solution Method" },
      { name: "base_mva", type: "number", default: 100, label: "Base MVA" },
      { name: "tolerance", type: "number", default: 0.0001, label: "Convergence Tolerance" },
      { name: "max_iterations", type: "number", default: 50, label: "Max Iterations" },
    ],
  },
  {
    id: "short_circuit",
    name: "Short Circuit Analysis",
    icon: "⚠️",
    lucideIcon: "AlertTriangle",
    description: "IEC 60909 compliant fault current analysis for all fault types.",
    standard: "IEC 60909",
    params: [
      { name: "fault_type", type: "select", default: "three_phase", label: "Fault Type" },
      { name: "fault_bus", type: "number", default: 2, label: "Fault Bus ID" },
      { name: "standard", type: "select", default: "iec60909", label: "Calculation Standard" },
    ],
  },
  {
    id: "arc_flash",
    name: "Arc Flash Analysis (Simplified Model)",
    icon: "🔥",
    lucideIcon: "Flame",
    description: "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL: Educational screening tool. Uses simplified empirical equations for preliminary scoping. Not certified to IEEE 1584-2018; do not use for certified PPE selection or industrial arc flash safety labels.",
    standard: "Educational (Non-Compliant)",
    params: [
      { name: "voltage_kv", type: "number", default: "", label: "Voltage (kV) — Required" },
      { name: "bolted_fault_ka", type: "number", default: "", label: "Bolted Fault Current (kA) — Required" },
      { name: "clearing_time_s", type: "number", default: "", label: "Clearing Time / Arc Duration (s) — Required" },
      { name: "working_distance_mm", type: "number", default: "", label: "Working Distance (mm) — Required" },
      { name: "gap_mm", type: "number", default: "", label: "Electrode Gap (mm) — Required" },
      { name: "electrode_config", type: "select", default: "VCB", label: "Electrode Configuration" },
      { name: "enclosure_type", type: "select", default: "box", label: "Enclosure Type" },
      { name: "enclosure_width_mm", type: "number", default: "", label: "Enclosure Width (mm) — Required for Box" },
      { name: "enclosure_height_mm", type: "number", default: "", label: "Enclosure Height (mm) — Required for Box" },
      { name: "enclosure_depth_mm", type: "number", default: "", label: "Enclosure Depth (mm) — Required for Box" },
      { name: "standard", type: "select", default: "ieee1584", label: "Standard" },
    ],
  },
  {
    id: "harmonic_analysis",
    name: "Harmonic Analysis",
    icon: "📊",
    lucideIcon: "BarChart3",
    description: "THD/TDD compliance analysis per IEEE 519-2022 standards.",
    standard: "IEEE 519-2022",
    params: [
      { name: "base_mva", type: "number", default: 100, label: "Base MVA" },
      { name: "max_harmonic_order", type: "number", default: 50, label: "Max Harmonic Order" },
      { name: "thd_limit_pct", type: "number", default: 5, label: "THD Limit (%)" },
    ],
  },
  {
    id: "protection_coordination",
    name: "Protection Coordination",
    icon: "🛡️",
    lucideIcon: "Shield",
    description: "IEC 60255 relay curve coordination and selectivity analysis.",
    standard: "IEC 60255",
    params: [
      // Launch-audit R16 (user-journey finding): the execution orchestrator
      // fail-closes protection_coordination without the two relay references
      // (required_params=("upstream_relay_id", "downstream_relay_id")) — the
      // form previously sent only TMS/pickup tuning values, so every submit
      // returned 422 SCHEMA_VALIDATION_FAILED. Relay IDs must reference relay
      // elements in the selected network model (the IEEE 9-bus benchmark has
      // none, so benchmark demo mode legitimately requires a real model with
      // relays for this study). No fabricated defaults — fail-closed.
      { name: "upstream_relay_id", type: "text", default: "", label: "Upstream Relay ID (from model) — Required" },
      { name: "downstream_relay_id", type: "text", default: "", label: "Downstream Relay ID (from model) — Required" },
      { name: "upstream_relay_tms", type: "number", default: 0.1, label: "Upstream TMS" },
      { name: "downstream_relay_tms", type: "number", default: 0.2, label: "Downstream TMS" },
      { name: "pickup_current", type: "number", default: 1.0, label: "Pickup Current (pu)" }, // NOSONAR — S7748: number literal trailing zero; cosmetic
    ],
  },
  {
    id: "motor_starting",
    name: "Motor Starting Analysis",
    icon: "⚙️",
    lucideIcon: "Cog",
    description: "Motor starting voltage drop and torque analysis.",
    standard: "IEEE",
    params: [
      { name: "motor_hp", type: "number", default: 500, label: "Motor HP" },
      {
        name: "starting_method",
        type: "select",
        default: "across_the_line",
        label: "Starting Method",
      },
      {
        name: "voltage_drop_limit_pct",
        type: "number",
        default: 15,
        label: "Voltage Drop Limit (%)",
      },
    ],
  },
  {
    id: "optimal_power_flow",
    name: "Optimal Power Flow",
    icon: "📈",
    lucideIcon: "TrendingUp",
    description: "AC/DC optimal power flow with economic dispatch.",
    params: [
      { name: "objective", type: "select", default: "min_cost", label: "Objective Function" },
      { name: "base_mva", type: "number", default: 100, label: "Base MVA" },
      { name: "max_iterations", type: "number", default: 100, label: "Max Iterations" },
    ],
  },
  {
    id: "transient_stability",
    name: "Transient Stability",
    icon: "🔄",
    lucideIcon: "RefreshCw",
    description: "Time-domain simulation of power system dynamic response.",
    params: [
      { name: "simulation_time_s", type: "number", default: 5, label: "Simulation Time (s)" },
      { name: "time_step_ms", type: "number", default: 10, label: "Time Step (ms)" },
      {
        name: "fault_clearing_time_ms",
        type: "number",
        default: 100,
        label: "Fault Clearing Time (ms)",
      },
    ],
  },
  {
    id: "optimization",
    name: "AI Optimization Suite",
    icon: "🧬",
    lucideIcon: "Sparkles",
    description:
      "Swarm-intelligence optimization: PSO coordination, OPF, capacitor placement, harmonic filter design, and Pareto exploration.",
    standard: "PSO / IEEE 519 / IEC 60255",
    params: [
      {
        name: "optimization_type",
        type: "select",
        default: "placement",
        label: "Optimization Type",
      },
      { name: "swarm_size", type: "number", default: 40, label: "Swarm Size" },
      { name: "max_iterations", type: "number", default: 70, label: "Max Iterations" },
    ],
  },
];

