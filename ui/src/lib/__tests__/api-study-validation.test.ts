import { describe, it, expect, vi, beforeEach } from "vitest";
import { runStudy } from "../api";
import { CANONICAL_IEEE_9BUS_SYSTEM } from "../canonical-system";

// Mock fetch globally for testing API requests
const mockFetch = vi.fn();
global.fetch = mockFetch;

describe("Engineering Integrity: runStudy input validation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("rejects ordinary customer Load Flow calculation when network model is missing", async () => {
    await expect(
      runStudy("load_flow", { method: "newton-raphson" })
    ).rejects.toThrow("Missing mandatory network model for calculation");

    // Fetch must NOT have been called
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("rejects short_circuit study when network model is missing", async () => {
    await expect(
      runStudy("short_circuit", { fault_bus: 2, fault_type: "three_phase" })
    ).rejects.toThrow("Missing mandatory network model for calculation");

    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("allows calculation when benchmark network is explicitly selected and marks is_benchmark true", async () => {
    let studyCallBody: Record<string, unknown> | null = null;
    mockFetch.mockImplementation(async (url, init) => {
      if (String(url).includes("/csrf/token")) {
        return { ok: true, json: async () => ({ csrf_token: "test-csrf" }) };
      }
      studyCallBody = JSON.parse(init.body);
      return {
        ok: true,
        json: async () => ({
          status: "completed",
          study_type: "load_flow",
          data: { converged: true },
        }),
      };
    });

    const result = await runStudy("load_flow", {
      method: "newton-raphson",
      use_benchmark: true,
    });

    expect(result.status).toBe("completed");
    expect(studyCallBody).not.toBeNull();
    expect(studyCallBody?.is_benchmark).toBe(true);
    expect(studyCallBody?.system).toEqual(CANONICAL_IEEE_9BUS_SYSTEM);
  });

  it("sends actual customer-supplied network model without replacing it with benchmark", async () => {
    const customSystem = {
      base_mva: 50.0,
      buses: [{ bus_id: 101, bus_type: "slack", base_kv: 11.0 }],
      lines: [],
      generators: [],
      loads: [],
      transformers: [],
    };

    let studyCallBody: Record<string, unknown> | null = null;
    mockFetch.mockImplementation(async (url, init) => {
      if (String(url).includes("/csrf/token")) {
        return { ok: true, json: async () => ({ csrf_token: "test-csrf" }) };
      }
      studyCallBody = JSON.parse(init.body);
      return {
        ok: true,
        json: async () => ({
          status: "completed",
          study_type: "load_flow",
          data: { custom: true },
        }),
      };
    });

    await runStudy("load_flow", {
      method: "newton-raphson",
      system: customSystem,
    });

    expect(studyCallBody).not.toBeNull();
    expect(studyCallBody?.system).toEqual(customSystem);
    expect(studyCallBody?.system).not.toEqual(CANONICAL_IEEE_9BUS_SYSTEM);
    expect(studyCallBody?.is_benchmark).toBe(false);
  });

  it("rejects Arc Flash when mandatory parameters are missing without injecting hidden defaults", async () => {
    // Missing clearing_time_s, electrode_config, enclosure_type, etc.
    await expect(
      runStudy("arc_flash", {
        voltage_kv: 0.48,
        bolted_fault_ka: 25.0,
      })
    ).rejects.toThrow("Missing mandatory Arc Flash parameter(s)");
  });

  it("rejects Arc Flash when enclosure dimensions are missing for enclosed box", async () => {
    await expect(
      runStudy("arc_flash", {
        voltage_kv: 0.48,
        bolted_fault_ka: 25.0,
        clearing_time_s: 0.1,
        working_distance_mm: 610,
        gap_mm: 32,
        electrode_config: "VCB",
        enclosure_type: "box",
        // Missing enclosure_width_mm, etc.
      })
    ).rejects.toThrow("enclosure_width_mm");
  });

  it("passes supplied Arc Flash parameters unchanged to the backend", async () => {
    let studyCallBody: Record<string, unknown> | null = null;
    mockFetch.mockImplementation(async (url, init) => {
      if (String(url).includes("/csrf/token")) {
        return { ok: true, json: async () => ({ csrf_token: "test-csrf" }) };
      }
      studyCallBody = JSON.parse(init.body);
      return {
        ok: true,
        json: async () => ({
          status: "completed",
          study_type: "arc_flash",
          data: { incident_energy: 3.5 },
        }),
      };
    });

    const afParams = {
      voltage_kv: 0.48,
      bolted_fault_ka: 25.0,
      clearing_time_s: 0.15,
      working_distance_mm: 457.0,
      gap_mm: 25.0,
      electrode_config: "VCBB",
      enclosure_type: "box",
      enclosure_width_mm: 600.0,
      enclosure_height_mm: 600.0,
      enclosure_depth_mm: 400.0,
    };

    const result = await runStudy("arc_flash", afParams);
    expect(result.status).toBe("completed");

    expect(studyCallBody).not.toBeNull();
    const params = (studyCallBody?.parameters as Record<string, unknown>);
    expect(studyCallBody?.study_type).toBe("arc_flash");
    expect(params.voltage_kv).toBe(0.48);
    expect(params.bolted_fault_current_ka).toBe(25.0);
    expect(params.arc_duration_sec).toBe(0.15);
    expect(params.working_distance_mm).toBe(457.0);
    expect(params.arc_gap_mm).toBe(25.0);
    expect(params.electrode_config).toBe("VCBB");
    expect(params.enclosure_type).toBe("box");
    expect(params.enclosure_width_mm).toBe(600.0);
    expect(params.enclosure_height_mm).toBe(600.0);
    expect(params.enclosure_depth_mm).toBe(400.0);
  });

  it("preserves CSRF token and skips retry on business 403 (PILOT_FEATURE_FLAG_DISABLED)", async () => {
    sessionStorage.setItem("csrfToken", "valid-session-csrf");
    let studyPostCount = 0;
    mockFetch.mockImplementation(async (url) => {
      if (String(url).includes("/csrf/token")) {
        throw new Error("Should not refetch CSRF token on non-CSRF 403");
      }
      studyPostCount += 1;
      return {
        ok: false,
        status: 403,
        clone: () => ({
          text: async () => JSON.stringify({ detail: "PILOT_FEATURE_FLAG_DISABLED" }),
        }),
        json: async () => ({ detail: "PILOT_FEATURE_FLAG_DISABLED" }),
      };
    });

    await expect(
      runStudy("load_flow", { method: "newton-raphson", use_benchmark: true })
    ).rejects.toThrow("API 403: PILOT_FEATURE_FLAG_DISABLED");

    expect(studyPostCount).toBe(1);
    expect(sessionStorage.getItem("csrfToken")).toBe("valid-session-csrf");
    sessionStorage.removeItem("csrfToken");
  });

  it("refreshes CSRF token and retries once when 403 explicitly indicates CSRF failure", async () => {
    sessionStorage.setItem("csrfToken", "stale-csrf");
    let studyPostCount = 0;
    mockFetch.mockImplementation(async (url) => {
      if (String(url).includes("/csrf/token")) {
        return { ok: true, json: async () => ({ csrf_token: "fresh-csrf" }) };
      }
      studyPostCount += 1;
      if (studyPostCount === 1) {
        return {
          ok: false,
          status: 403,
          clone: () => ({
            text: async () => JSON.stringify({ detail: "CSRF token missing or invalid" }),
          }),
          json: async () => ({ detail: "CSRF token missing or invalid" }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ status: "completed", study_type: "load_flow", data: { converged: true } }),
      };
    });

    const result = await runStudy("load_flow", { method: "newton-raphson", use_benchmark: true });
    expect(result.status).toBe("completed");
    expect(studyPostCount).toBe(2);
    expect(sessionStorage.getItem("csrfToken")).toBe("fresh-csrf");
    sessionStorage.removeItem("csrfToken");
  });
});
