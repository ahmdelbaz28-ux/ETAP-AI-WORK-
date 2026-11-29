import { afterEach, describe, expect, it, vi } from "vitest";
import {
  changeMyPassword,
  exportAuditLogsCsv,
  exportSldDxfDirect,
  fetchStudyTaskStatus,
  markAllNotificationsRead,
  runStudyAsync,
} from "../lib/api";

describe("C-01 priority endpoint API bindings", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("calls all 6 Stage 3 C-01 priority endpoints with exact HTTP methods and paths", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method || "GET";
      calls.push({ url, method, body: typeof init?.body === "string" ? init.body : undefined });
      if (url.includes("/export/csv")) {
        return new Response("id,timestamp\n1,2026-11-29T00:00:00Z\n", {
          status: 200,
          headers: { "Content-Type": "text/csv" },
        });
      }
      return new Response(
        JSON.stringify({ id: "u1", username: "eng", message: "ok", updated_count: 1, task_id: "t-1", status: "accepted", study_type: "load_flow" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    await changeMyPassword("OldPass!123", "NewPass!456");
    await markAllNotificationsRead();
    const accepted = await runStudyAsync("cable_sizing", { conductor: "Cu" });
    await fetchStudyTaskStatus(accepted.task_id);
    const csv = await exportAuditLogsCsv({ severity: "critical" });
    await exportSldDxfDirect({ study_run_id: "run-1", buses: [] });

    expect(csv).toContain("id,timestamp");
    expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/api/v1/auth/me/password"))).toBe(true);
    expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/api/v1/notifications/read-all"))).toBe(true);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/studies/run-async"))).toBe(true);
    expect(calls.some((c) => c.method === "GET" && c.url.includes("/api/v1/studies/task_status/t-1"))).toBe(true);
    expect(calls.some((c) => c.method === "GET" && c.url.includes("/api/v1/security/audit-logs/export/csv"))).toBe(true);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/cad-bim/export/sld-dxf"))).toBe(true);
  });
});
