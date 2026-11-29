import { chromium, expect, test } from "@playwright/test";
import { mockAuthenticatedSession } from "./fixtures/auth";

test.describe("V-07 Voice Fallback & Gate G.2 Browser-Local Privacy E2E", () => {
  test("surfaces fallback banner & MediaRecorder local mic check without leaking audio blobs", async ({
    baseURL,
  }) => {
    const browser = await chromium.launch({
      headless: true,
      args: [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
      ],
    });

    try {
      const context = await browser.newContext({
        baseURL,
        permissions: ["microphone"],
      });
      const page = await context.newPage();

      // Simulate headless browser environment lacking Web Speech API while MediaRecorder is available
      await page.addInitScript(() => {
        delete (window as unknown as Record<string, unknown>).SpeechRecognition;
        delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
      });

      await mockAuthenticatedSession(page);
      await page.route("**/api/v1/feature-flags*", (route) =>
        route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            success: true,
            data: [{ key: "chat_first_ui", enabled: true, effective_enabled: true, status: "ga" }],
          }),
        }),
      );
      await page.route("**/api/v1/ws-ticket*", (route) =>
        route.fulfill({ status: 404, body: JSON.stringify({ detail: "not_needed" }) }),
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

      const outboundAudioPosts: string[] = [];
      page.on("request", (req) => {
        if (req.method() === "POST") {
          const ct = req.headers()["content-type"] ?? "";
          if (ct.includes("audio") || ct.includes("multipart/form-data")) {
            outboundAudioPosts.push(`${req.url()} [${ct}]`);
          }
        }
      });

      await page.goto("/", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 20_000 });

      // Clicking mic when Web Speech API is absent surfaces fallback banner
      await page.getByTestId("voice-input-btn").click();
      const banner = page.getByTestId("voice-fallback-banner");
      await expect(banner).toBeVisible();

      // Local MediaRecorder check activates on fake audio device, then stops cleanly
      const recBtn = page.getByTestId("voice-fallback-record-btn");
      await expect(recBtn).toBeVisible();
      await recBtn.click();
      await expect(banner).toContainText(/browser|المتصفح/i);

      await recBtn.click();
      // Zero audio blobs or multipart uploads ever leave the browser (Gate G.2)
      expect(outboundAudioPosts).toHaveLength(0);
    } finally {
      await browser.close();
    }
  });
});
