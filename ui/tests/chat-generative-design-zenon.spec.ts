import { expect, test } from "@playwright/test";
import { mockAuthenticatedSession } from "./fixtures/auth";

test.describe("Unified Chat Integration — Generative Design & Zenon/SCADA", () => {
  test.beforeEach(async ({ page }) => {
    await mockAuthenticatedSession(page);

    // Enable chat_first_ui + generative_design + zenon/etap flags via feature-flags mock
    await page.route("**/api/v1/feature-flags*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          success: true,
          data: [
            { key: "chat_first_ui", enabled: true, effective_enabled: true, status: "ga" },
            { key: "generative_design", enabled: true, effective_enabled: true, status: "ga" },
            { key: "zenon_import", enabled: true, effective_enabled: true, status: "ga" },
            { key: "zenon_live_values", enabled: true, effective_enabled: true, status: "ga" },
            { key: "etap_rest_draw", enabled: true, effective_enabled: true, status: "ga" },
            { key: "etap_draw_full_network", enabled: true, effective_enabled: true, status: "ga" },
          ],
        }),
      }),
    );

    await page.route("**/api/v1/projects*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          success: true,
          projects: [
            {
              id: "SUBSTATION_001",
              name: "SUBSTATION_001",
              status: "active",
            },
          ],
          total: 1,
        }),
      }),
    );

    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({ status: 404, body: JSON.stringify({ detail: "not_needed_in_mock" }) }),
    );
    await page.route("**/api/v1/approvals/pending*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ pending: [] }) }),
    );
    await page.route("**/api/v1/chat/runs/current*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ success: true, data: null }) }),
    );
    await page.route("**/api/v1/session/auto-approve*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ enabled: false }) }),
    );
    await page.route("**/admin/cua/kill-switch**", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ active: false }) }),
    );
  });

  test("renders Generative Design quick action and handles Generative Design + Zenon chat flows", async ({
    page,
  }) => {
    const capturedPrompts: string[] = [];

    await page.route("**/api/v1/chat/stream", async (route) => {
      const reqBody = route.request().postDataJSON() as {
        messages?: Array<{ role: string; content: string }>;
      };
      const userMsg =
        reqBody?.messages?.slice().reverse().find((m) => m.role === "user")?.content ?? "";
      capturedPrompts.push(userMsg);

      let sseBody = "";
      if (userMsg.includes("صمم محطة")) {
        sseBody = [
          'event: workflow_step\ndata: {"type":"workflow_step","step_id":"s1","action":"generative_design","status":"COMPLETED"}\n\n',
          'event: revision_update\ndata: {"type":"revision_update","active_revision":"Rev-1"}\n\n',
          `event: token\ndata: ${JSON.stringify({ delta: "✅ REQUEST ANALYSIS: COMPLETE\\nINTERNAL SIMULATION: 2 x 50.0 MVA (N-1)\\nVALIDATION: All cross-agent checks passed." })}\n\n`,
          'event: done\ndata: {"provider":"unified_chat_core","active_revision":"Rev-1","status":"COMPLETED"}\n\n',
        ].join("");
      } else {
        sseBody = [
          'event: workflow_step\ndata: {"type":"workflow_step","step_id":"s1","action":"zenon_import","status":"COMPLETED"}\n\n',
          'event: workflow_step\ndata: {"type":"workflow_step","step_id":"s2","action":"etap_draw","status":"PENDING_APPROVAL","pending_action_id":"pa-zenon-1"}\n\n',
          `event: token\ndata: ${JSON.stringify({ delta: "Zenon network parsed: 2 buses, 1 transformers. Step 'etap_draw' halted at Dual-Control Gate (PENDING_APPROVAL)." })}\n\n`,
          'event: done\ndata: {"provider":"unified_chat_core","active_revision":"Rev-1","status":"PENDING_APPROVAL"}\n\n',
        ].join("");
      }

      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: sseBody,
      });
    });

    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 20_000 });

    const designBtn = page.getByTestId("quick-action-generative_design");
    await expect(designBtn).toBeVisible();
    await expect(designBtn).toBeEnabled();

    const input = page.locator("textarea").first();
    await input.fill("صمم محطة توزيع 132/33 kV بحمل 40 MVA، N-1، 4 فيدرات");
    await input.press("Enter");

    await expect(page.getByText(/REQUEST ANALYSIS: COMPLETE/i)).toBeVisible({ timeout: 10_000 });

    await input.fill("استورد شبكة zenon من المشروع SUBSTATION_001 وارسمها في ETAP");
    await input.press("Enter");

    await expect(page.getByText(/PENDING_APPROVAL/i).first()).toBeVisible({ timeout: 10_000 });
    expect(capturedPrompts).toHaveLength(2);
  });
});
