/**
 * AhmedETAP Canonical IEEE 9-Bus Benchmark Power System Model
 * Conforming to IEEE 3002.7 & canonical test fixtures.
 */
export const CANONICAL_IEEE_9BUS_SYSTEM = {
  base_mva: 100.0,
  buses: [
    { bus_id: 1, voltage_magnitude: 1.04, voltage_angle: 0.0, bus_type: "slack", base_kv: 16.5 },
    { bus_id: 2, voltage_magnitude: 1.025, voltage_angle: 0.0, bus_type: "pv", base_kv: 18.0, q_min: -50.0, q_max: 150.0 },
    { bus_id: 3, voltage_magnitude: 1.025, voltage_angle: 0.0, bus_type: "pv", base_kv: 13.8, q_min: -50.0, q_max: 150.0 },
    { bus_id: 4, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
    { bus_id: 5, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
    { bus_id: 6, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
    { bus_id: 7, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
    { bus_id: 8, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
    { bus_id: 9, voltage_magnitude: 1.0, voltage_angle: 0.0, bus_type: "pq", base_kv: 230.0 },
  ],
  generators: [
    { generator_id: 1, bus_id: 1, power_real: 100.0, power_reactive: 0.0 },
    { generator_id: 2, bus_id: 2, power_real: 163.0, power_reactive: 0.0 },
    { generator_id: 3, bus_id: 3, power_real: 85.0, power_reactive: 0.0 },
  ],
  transformers: [
    { transformer_id: 1, from_bus_id: 1, to_bus_id: 4, r1: 0.0, x1: 0.0576, tap_ratio: 1.0 },
    { transformer_id: 2, from_bus_id: 2, to_bus_id: 7, r1: 0.0, x1: 0.0625, tap_ratio: 1.0 },
    { transformer_id: 3, from_bus_id: 3, to_bus_id: 9, r1: 0.0, x1: 0.0586, tap_ratio: 1.0 },
  ],
  lines: [
    { line_id: 1, from_bus_id: 4, to_bus_id: 5, r1: 0.01, x1: 0.085, bshunt1: 0.176 },
    { line_id: 2, from_bus_id: 5, to_bus_id: 7, r1: 0.032, x1: 0.161, bshunt1: 0.306 },
    { line_id: 3, from_bus_id: 7, to_bus_id: 8, r1: 0.0085, x1: 0.072, bshunt1: 0.149 },
    { line_id: 4, from_bus_id: 8, to_bus_id: 9, r1: 0.0119, x1: 0.1008, bshunt1: 0.209 },
    { line_id: 5, from_bus_id: 9, to_bus_id: 6, r1: 0.039, x1: 0.17, bshunt1: 0.358 },
    { line_id: 6, from_bus_id: 6, to_bus_id: 4, r1: 0.017, x1: 0.092, bshunt1: 0.158 },
  ],
  loads: [
    { load_id: 1, bus_id: 5, p_mw: 125.0, q_mvar: 50.0 },
    { load_id: 2, bus_id: 6, p_mw: 90.0, q_mvar: 30.0 },
    { load_id: 3, bus_id: 8, p_mw: 100.0, q_mvar: 35.0 },
  ],
};
