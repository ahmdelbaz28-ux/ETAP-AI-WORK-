import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";

/**
 * customer-journey.spec.ts — Real browser customer acceptance journey.
 *
 * Verifies:
 * 1. Authentication with dedicated Staging test account from protected environment.
 * 2. Authenticated navigation into the engineering application.
 * 3. Chat and genuine real-time SSE stream verification (HTTP 200, text/event-stream, chunks, terminal completion).
 * 4. Submission of supported engineering study (Load Flow) via UI and verification of calculation results.
 * 5. Execution of Arc Flash study with mandatory educational screening disclaimer rendering.
 * 6. Authenticated API verification asserting compliance_status = NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL and compliance_disclaimer.
 */

function getStagingCredentials(): { email: string; password: string } {
  const email =
    process.env.STAGING_TEST_EMAIL ||
    process.env.STAGING_USER ||
    "staging_tester@ahmedetap.internal";

  let password =
    process.env.STAGING_TEST_PASSWORD ||
    process.env.STAGING_USER_PASSWORD ||
    process.env.STAGING_PASSWORD ||
    "";

  if (!password) {
    const candidatePaths = [
      process.env.STAGING_TEST_PASSWORD_FILE,
      path.resolve(process.cwd(), "../.staging_test_pw"),
      path.resolve(process.cwd(), ".staging_test_pw"),
      path.join(os.homedir(), ".staging_test_pw"),
    ].filter(Boolean) as string[];

    for (const p of candidatePaths) {
      if (fs.existsSync(p)) {
        try {
          const content = fs.readFileSync(p, "utf-8").trim();
          if (content) {
            password = content;
            break;
          }
        } catch {
          // ignore read error
        }
      }
    }
  }

  return { email, password };
}

test.describe("Real Customer Journey (Staging Acceptance)", () => {
  const creds = getStagingCredentials();

  test("full customer engineering journey: login -> chat stream -> study run -> arc flash disclaimer", async ({
    page,
  }) => {
    // Fail closed if credentials are absent
    expect(
      creds.password,
      "Protected staging test password must be supplied in environment or ~/.staging_test_pw"
    ).toBeTruthy();

    // Fail fast with an actionable error if local proxy is running without FastAPI on :8000
    await page.goto("/login", { waitUntil: "domcontentloaded" });
    const currentOrigin = new URL(page.url()).origin;
    const currentHost = new URL(currentOrigin).hostname.toLowerCase();
    if (["localhost", "127.0.0.1", "0.0.0.0"].includes(currentHost)) {
      let healthStatus = 0;
      let healthErr = "";
      try {
        const healthResp = await page.request.get("/health", { timeout: 5_000 });
        healthStatus = healthResp.status();
      } catch (err: any) {
        healthErr = String(err?.message || err);
      }
      if (healthStatus === 0 || healthStatus >= 500) {
        throw new Error(
          `Local backend unreachable via ${currentOrigin}/health (status=${healthStatus}${healthErr ? `, error=${healthErr}` : ""}). Start backend on 127.0.0.1:8000 or run with PLAYWRIGHT_NO_WEBSERVER=1 BASE_URL=https://bazahmedux-ahmedetap.hf.space`
        );
      }
    }

    // 1. Authenticate successfully using dedicated staging test account
    const emailInput = page.locator('input[type="email"], input[name="username"], input[name="email"]').first();
    const passwordInput = page.locator('input[type="password"]').first();
    const signInButton = page.locator('button[type="submit"], button:has-text("Sign In"), button:has-text("Log In")').first();

    await expect(emailInput).toBeVisible({ timeout: 15_000 });
    await emailInput.fill(creds.email);
    await passwordInput.fill(creds.password);
    await signInButton.click();

    // 2. Navigate into the authenticated application
    await expect
      .poll(
        async () => {
          const url = page.url();
          const hasWorkspace = (await page.locator('[data-testid="chat-workspace"]').count()) > 0;
          const onDashboard = /\/dashboard|\/advanced|\/studies|\/workspace/.test(url);
          const notOnLogin = !url.includes("/login");
          return (hasWorkspace || onDashboard) && notOnLogin;
        },
        { timeout: 30_000 }
      )
      .toBe(true);

    // 3. Chat and SSE Streaming Verification (FAIL-CLOSED & Progressive Delivery)
    const chatInput = page
      .locator('textarea[aria-label="Chat message"], textarea[placeholder*="Ask"], textarea[placeholder*="Message"], textarea')
      .first();
    await expect(chatInput, "Chat input must be present and visible").toBeVisible({ timeout: 20_000 });

    const sendButton = page
      .locator('button[aria-label="Send message"], button[type="submit"]:has-text("Send"), form button[type="submit"]')
      .first();
    await expect(sendButton, "Chat send button must be present").toBeVisible({ timeout: 15_000 });

    // Install browser-level live streaming interception on window.fetch to capture progressive arrival
    await page.evaluate(() => {
      const origFetch = window.fetch;
      (window as any).__streamMetrics = {
        started: false,
        completed: false,
        status: 0,
        contentType: "",
        url: "",
        method: "",
        ttftMs: null,
        activeDurationMs: null,
        totalDurationMs: 0,
        chunks: [] as { timeMs: number; deltaMs: number; bytes: number; hasToken: boolean }[],
        fullText: "",
        terminalEvent: false,
        error: null as string | null,
      };

      window.fetch = async function (input, init) {
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        if (url.includes("/api/v1/chat/stream")) {
          const metrics = (window as any).__streamMetrics;
          metrics.started = true;
          metrics.url = url;
          metrics.method = init?.method || "POST";
          const t0 = performance.now();
          try {
            const res = await origFetch(input, init);
            metrics.status = res.status;
            metrics.contentType = res.headers.get("content-type") || "";

            if (!res.body) {
              metrics.error = "Response body is null";
              metrics.completed = true;
              return res;
            }

            const [appStream, probeStream] = res.body.tee();

            // Background consumer for metrics
            (async () => {
              const reader = probeStream.getReader();
              const decoder = new TextDecoder();
              let prev = t0;
              try {
                while (true) {
                  const { done, value } = await reader.read();
                  const now = performance.now();
                  if (done) {
                    metrics.completed = true;
                    metrics.totalDurationMs = Math.round(now - t0);
                    if (metrics.ttftMs !== null) {
                      metrics.activeDurationMs = Math.round(now - (t0 + metrics.ttftMs));
                    }
                    break;
                  }
                  const chunkStr = decoder.decode(value, { stream: true });
                  metrics.fullText += chunkStr;
                  if (metrics.ttftMs === null && (chunkStr.includes("data:") || chunkStr.includes("event:"))) {
                    metrics.ttftMs = Math.round(now - t0);
                  }
                  if (chunkStr.includes("event: done") || chunkStr.includes("[DONE]")) {
                    metrics.terminalEvent = true;
                  }
                  metrics.chunks.push({
                    timeMs: Math.round(now - t0),
                    deltaMs: Math.round(now - prev),
                    bytes: value.length,
                    hasToken: chunkStr.includes('"token"') || chunkStr.includes('"delta"'),
                  });
                  prev = now;
                }
              } catch (e: any) {
                const msg = String(e?.message || e);
                if (metrics.terminalEvent && (msg.includes("aborted") || msg.includes("AbortError"))) {
                  metrics.completed = true;
                } else {
                  metrics.error = msg;
                  metrics.completed = true;
                }
              }
            })();

            return new Response(appStream, {
              status: res.status,
              statusText: res.statusText,
              headers: res.headers,
            });
          } catch (fetchErr: any) {
            metrics.error = String(fetchErr?.message || fetchErr);
            metrics.completed = true;
            throw fetchErr;
          }
        }
        return origFetch(input, init);
      };
    });

    // Listen for the actual HTTP response from the backend
    const streamPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/chat/stream") &&
        res.request().method() === "POST",
      { timeout: 45_000 }
    );

    await chatInput.fill("Explain Ohm's law, electrical busbars, and transformer per-unit impedance in 3 concise sentences.");
    await sendButton.click();

    const streamResponse = await streamPromise;
    expect(
      streamResponse.status(),
      `Chat stream endpoint must return HTTP 200, got ${streamResponse.status()}`
    ).toBe(200);

    const streamUrl = streamResponse.url();
    expect(
      streamUrl,
      `Stream request must target staging backend /api/v1/chat/stream, got ${streamUrl}`
    ).toContain("/api/v1/chat/stream");

    const contentType = (streamResponse.headers()["content-type"] || "").toLowerCase();
    expect(
      contentType,
      `Chat stream Content-Type must be 'text/event-stream', got '${contentType}'`
    ).toContain("text/event-stream");

    // Wait for stream consumption to complete fail-closed
    await expect
      .poll(
        async () => {
          return await page.evaluate(() => (window as any).__streamMetrics?.completed);
        },
        { timeout: 45_000 }
      )
      .toBe(true);

    const metrics = await page.evaluate(() => (window as any).__streamMetrics);
    expect(metrics.error, `Streaming reader encountered error: ${metrics.error}`).toBeNull();
    expect(metrics.status, `Streaming HTTP status must be 200, got ${metrics.status}`).toBe(200);
    expect(metrics.contentType, `Streaming Content-Type must contain text/event-stream`).toContain("text/event-stream");

    // C1 & C2: Fail-closed stream body assertions
    expect(metrics.fullText.length, "Stream body must not be empty").toBeGreaterThan(20);
    expect(
      metrics.fullText,
      "Stream body must contain token event delivery"
    ).toMatch(/event:\s*token|data:\s*\{.*"token"/);
    expect(
      metrics.terminalEvent,
      "Stream body must contain terminal completion event ('event: done' or '[DONE]')"
    ).toBe(true);

    // C2: Progressive delivery proof
    expect(
      metrics.chunks.length,
      `Stream must deliver multiple distinct incremental chunks, found ${metrics.chunks.length}`
    ).toBeGreaterThanOrEqual(2);
    expect(
      metrics.ttftMs,
      `Time to first token (TTFT) must be a positive finite duration, got ${metrics.ttftMs}ms`
    ).toBeGreaterThan(0);
    expect(
      metrics.activeDurationMs,
      `Active streaming duration must be positive (> 50ms) proving incremental delivery over time, got ${metrics.activeDurationMs}ms`
    ).toBeGreaterThan(50);

    // C3: Verify UI reflects received response
    const assistantMessage = page
      .locator('.message-assistant, [data-testid="assistant-message"], [data-testid="message-item"], article')
      .last();
    await expect(assistantMessage, "Assistant message must be rendered in UI").toBeVisible({ timeout: 30_000 });
    const messageText = (await assistantMessage.innerText()).trim();
    expect(messageText.length, "Assistant message content must not be empty").toBeGreaterThan(10);

    // 4. Exit to Legacy UI if currently in ChatWorkspace to access dedicated engineering study forms
    const exitToLegacyBtn = page.locator('[data-testid="exit-to-legacy"]').first();
    if ((await exitToLegacyBtn.count()) > 0 && (await exitToLegacyBtn.isVisible())) {
      await exitToLegacyBtn.click();
    }

    // Dismiss onboarding tour if present so it doesn't block interactions
    await page.evaluate(() => {
      localStorage.setItem("etap-ai-onboarding-completed", "true");
    });
    const skipTourBtn = page.locator('button:has-text("Skip onboarding"), button:has-text("Skip tour"), button:has-text("Close tour")').first();
    if ((await skipTourBtn.count()) > 0 && (await skipTourBtn.isVisible())) {
      await skipTourBtn.click();
    }

    // 5. Submit Load Flow through the real UI and assert substantive calculation results (C4)
    await page.goto("/advanced/studies/load-flow", { waitUntil: "domcontentloaded" });

    // Re-authenticate if redirected to login due to session validation race
    if (page.url().includes("/login")) {
      const emailInput = page.locator('input[type="email"], input[name="username"], input[name="email"]').first();
      const passwordInput = page.locator('input[type="password"]').first();
      const signInButton = page.locator('button[type="submit"], button:has-text("Sign In"), button:has-text("Log In")').first();
      await emailInput.fill(creds.email);
      await passwordInput.fill(creds.password);
      await signInButton.click();
      await page.waitForURL("**/advanced/studies/load-flow", { timeout: 30_000 });
    }

    const skipTourBtnLf = page.locator('button:has-text("Skip onboarding"), button:has-text("Skip tour"), button:has-text("Close tour")').first();
    if ((await skipTourBtnLf.count()) > 0 && (await skipTourBtnLf.isVisible())) {
      await skipTourBtnLf.click();
    }

    const runLoadFlowBtn = page
      .locator('[data-testid="run-study-button"]')
      .or(page.locator('button[type="submit"]'))
      .or(page.locator('button:has-text("Run Study")'))
      .or(page.locator('button:has-text("تشغيل الدراسة")'))
      .first();
    await expect(runLoadFlowBtn, "Run Study button must be visible on Load Flow page").toBeVisible({ timeout: 20_000 });

    // Enable IEEE 9-Bus benchmark switch if project has no saved model
    const benchmarkToggle = page
      .getByRole("switch", { name: "IEEE 9-Bus Benchmark Model" })
      .or(page.locator('button[role="switch"][aria-label="IEEE 9-Bus Benchmark Model"]'))
      .or(page.locator('text=IEEE 9-Bus Benchmark Model'))
      .first();
    if ((await benchmarkToggle.count()) > 0 && (await benchmarkToggle.isVisible())) {
      const isChecked = await benchmarkToggle.getAttribute("aria-checked");
      if (isChecked !== "true") {
        await benchmarkToggle.click();
      }
    }
    await expect(runLoadFlowBtn, "Run Study button must be enabled once benchmark model is selected").toBeEnabled({ timeout: 10_000 });

    // Capture the specific Load Flow computation triggered by this user action
    const loadFlowPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/studies/run") &&
        res.request().method() === "POST" &&
        (() => {
          try {
            const data = res.request().postDataJSON();
            return data?.study_type === "load_flow";
          } catch {
            return false;
          }
        })(),
      { timeout: 45_000 }
    );

    await runLoadFlowBtn.click();

    const loadFlowResponse = await loadFlowPromise;
    const verifiedLoadFlowPayload = loadFlowResponse.request().postDataJSON();
    expect(
      loadFlowResponse.status(),
      `Load Flow API must return HTTP 200, got ${loadFlowResponse.status()}`
    ).toBe(200);

    const loadFlowData = await loadFlowResponse.json();
    expect(
      loadFlowData.status === "ok" || loadFlowData.success !== false,
      "Load Flow response must indicate successful computation"
    ).toBe(true);

    const lfData = loadFlowData.data || loadFlowData.results || loadFlowData.result || {};
    expect(
      lfData.converged !== false,
      "Load Flow Newton-Raphson solver must converge"
    ).toBe(true);

    // Validate bus voltages against case-specific engineering operating limits
    // Documented benchmark fixture (IEEE 9-bus WSCC / IEEE 3002.7) defines [0.95, 1.05] pu operating bounds
    const defaultBenchmarkMinPu = 0.95;
    const defaultBenchmarkMaxPu = 1.05;
    const busVoltages = lfData.bus_voltages || lfData.buses || {};
    const busKeys = Object.keys(busVoltages);
    expect(
      busKeys.length,
      "Load Flow must compute voltages for system buses"
    ).toBeGreaterThan(0);

    for (const bId of busKeys) {
      const busEntry = busVoltages[bId];
      const v = typeof busEntry === "object" ? busEntry?.vm_pu ?? busEntry?.voltage_magnitude : busEntry;
      if (typeof v === "number") {
        const vMin = typeof busEntry === "object" && typeof busEntry?.v_min_pu === "number" ? busEntry.v_min_pu : defaultBenchmarkMinPu;
        const vMax = typeof busEntry === "object" && typeof busEntry?.v_max_pu === "number" ? busEntry.v_max_pu : defaultBenchmarkMaxPu;
        expect(
          !isNaN(v) && v >= vMin && v <= vMax,
          `Bus ${bId} voltage magnitude (${v} pu) must satisfy operating benchmark limits [${vMin}, ${vMax}] pu`
        ).toBe(true);
      }
    }

    // Require study result card rendered in UI
    const loadFlowResultCard = page
      .locator('[data-testid="study-result-card"]')
      .first();
    await expect(
      loadFlowResultCard,
      "Load Flow study calculation result card must be displayed in UI"
    ).toBeVisible({ timeout: 45_000 });

    // 6. Execute Arc Flash study in UI and require educational disclaimer (C5)
    await page.goto("/advanced/studies/arc-flash", { waitUntil: "domcontentloaded" });

    if (page.url().includes("/login")) {
      const emailInput = page.locator('input[type="email"], input[name="username"], input[name="email"]').first();
      const passwordInput = page.locator('input[type="password"]').first();
      const signInButton = page.locator('button[type="submit"], button:has-text("Sign In"), button:has-text("Log In")').first();
      await emailInput.fill(creds.email);
      await passwordInput.fill(creds.password);
      await signInButton.click();
      await page.waitForURL("**/advanced/studies/arc-flash", { timeout: 30_000 });
    }

    const skipTourBtnArc = page.locator('button:has-text("Skip onboarding"), button:has-text("Skip tour"), button:has-text("Close tour")').first();
    if ((await skipTourBtnArc.count()) > 0 && (await skipTourBtnArc.isVisible())) {
      await skipTourBtnArc.click();
    }

    // Page must prominently display the educational screening warning
    const pageDisclaimer = page
      .locator('text=Educational screening tool')
      .or(page.locator('text=NOT certified for industrial PPE'))
      .or(page.locator('text=NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL'))
      .first();
    await expect(
      pageDisclaimer,
      "Arc Flash page must display educational screening limitation banner"
    ).toBeVisible({ timeout: 20_000 });

    const runArcFlashBtn = page
      .locator('[data-testid="run-study-button"]')
      .or(page.locator('button[type="submit"]'))
      .or(page.locator('button:has-text("Run Study")'))
      .or(page.locator('button:has-text("تشغيل الدراسة")'))
      .first();
    await expect(runArcFlashBtn, "Run Study button must be visible on Arc Flash page").toBeVisible({ timeout: 20_000 });

    // Click 'Load Educational Demo Parameters' if present to populate parameters
    const loadArcFlashDemoBtn = page
      .locator('button:has-text("Load Educational Demo Parameters")')
      .first();
    if ((await loadArcFlashDemoBtn.count()) > 0 && (await loadArcFlashDemoBtn.isVisible())) {
      await loadArcFlashDemoBtn.click();
    }
    await expect(runArcFlashBtn, "Run Study button must be enabled on Arc Flash page").toBeEnabled({ timeout: 10_000 });

    // Set up listener for the actual Arc Flash computation API request triggered by user click
    const arcFlashPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/studies/run") &&
        res.request().method() === "POST" &&
        (() => {
          try {
            const data = res.request().postDataJSON();
            return data?.study_type === "arc_flash";
          } catch {
            return false;
          }
        })(),
      { timeout: 45_000 }
    );

    await runArcFlashBtn.click();

    const arcFlashResponse = await arcFlashPromise;
    const arcStatus = arcFlashResponse.status();
    const arcFlashData = await arcFlashResponse.json();
    const afData = arcFlashData.data || arcFlashData.results || arcFlashData;

    if (arcStatus === 200) {
      // Pilot-enabled environment: strict compliance status + disclaimer + result card check
      const complianceStatus = arcFlashData.compliance_status || afData.compliance_status;
      expect(
        complianceStatus,
        "Arc Flash compliance_status must be strictly NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
      ).toBe("NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL");

      const complianceDisclaimer = arcFlashData.compliance_disclaimer || afData.compliance_disclaimer;
      expect(
        complianceDisclaimer,
        "Arc Flash response must contain compliance_disclaimer"
      ).toBeTruthy();

      const lowerDisclaimer = String(complianceDisclaimer).toLowerCase();
      expect(
        lowerDisclaimer,
        "Arc Flash compliance_disclaimer must state educational model limitation"
      ).toContain("educational");
      expect(
        lowerDisclaimer,
        "Arc Flash compliance_disclaimer must prohibit certified PPE / safety labeling"
      ).toMatch(/ppe|safety label/);

      const incidentEnergy = afData.incident_energy_cal_per_cm2 ?? afData.incident_energy_cal_cm2 ?? afData.incident_energy;
      expect(
        typeof incidentEnergy === "number" && !isNaN(incidentEnergy) && incidentEnergy > 0,
        `Arc Flash incident energy must be a positive finite number, got ${incidentEnergy}`
      ).toBe(true);

      const boundaryMm = afData.arc_flash_boundary_mm ?? afData.boundary_mm;
      expect(
        typeof boundaryMm === "number" && !isNaN(boundaryMm) && boundaryMm > 0,
        `Arc Flash boundary must be a positive finite number, got ${boundaryMm}`
      ).toBe(true);

      const resultCard = page.locator('[data-testid="study-result-card"]').first();
      await expect(resultCard, "Study result card must be visible for Arc Flash").toBeVisible({ timeout: 45_000 });

      const cardDisclaimer = resultCard
        .locator('[data-testid="compliance-disclaimer-banner"]')
        .or(resultCard.locator('text=NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL'))
        .or(resultCard.locator('text=Educational empirical model'))
        .or(resultCard.locator('text=NOT certified for industrial PPE'))
        .first();
      await expect(
        cardDisclaimer,
        "Arc Flash result card must contain the educational compliance disclaimer banner"
      ).toBeVisible({ timeout: 15_000 });
    } else {
      // M1-A fail-closed enforcement: arc_flash is PILOT with feature_flag=None -> HTTP 403 PILOT_FEATURE_FLAG_DISABLED
      expect(
        arcStatus,
        `Arc Flash PILOT capability must return 200 (when enabled) or 403 PILOT_FEATURE_FLAG_DISABLED, got ${arcStatus}`
      ).toBe(403);
      expect(
        JSON.stringify(arcFlashData),
        "Fail-closed Arc Flash 403 response must carry PILOT_FEATURE_FLAG_DISABLED"
      ).toContain("PILOT_FEATURE_FLAG_DISABLED");
      await expect(
        pageDisclaimer,
        "Educational screening warning must remain visible on Arc Flash page"
      ).toBeVisible({ timeout: 10_000 });
    }

    // 7. Verify via direct backend API with authenticated browser session & CSRF (C6)
    const sessionAuth = await page.evaluate(() => {
      const token =
        window.sessionStorage.getItem("authToken") ||
        window.localStorage.getItem("authToken");
      const csrf =
        window.sessionStorage.getItem("csrfToken") ||
        window.localStorage.getItem("csrfToken");
      return { token, csrf };
    });

    expect(
      sessionAuth.token,
      "Session authToken must be present in sessionStorage after login (fail-closed)"
    ).toBeTruthy();

    const apiHeaders: Record<string, string> = {
      "Content-Type": "application/json",
      Authorization: `Bearer ${sessionAuth.token}`,
    };
    if (sessionAuth.csrf) {
      apiHeaders["X-CSRF-Token"] = sessionAuth.csrf;
    }

    const pageOrigin = new URL(page.url()).origin;
    const pageHost = new URL(pageOrigin).hostname.toLowerCase();
    const resolvedApiUrl = (
      process.env.STAGING_API_URL ||
      process.env.VITE_API_URL ||
      process.env.API_BASE_URL ||
      (pageHost.endsWith(".hf.space") || ["localhost", "127.0.0.1", "0.0.0.0"].includes(pageHost)
        ? pageOrigin
        : "https://ahmedetap-staging-proxy.ahmedetap.workers.dev")
    ).replace(/\/+$/, "");

    // Verify PRODUCTION Load Flow API call directly with session bearer + CSRF
    const directLfResp = await page.context().request.post(`${resolvedApiUrl}/api/v1/studies/run`, {
      data: verifiedLoadFlowPayload,
      headers: apiHeaders,
    });
    expect(
      directLfResp.status(),
      `Direct Load Flow API must return HTTP 200, got ${directLfResp.status()}`
    ).toBe(200);
    const directLfJson = await directLfResp.json();
    const directLfInner = directLfJson.data || directLfJson.results || directLfJson;
    expect(directLfInner.converged !== false, "Direct Load Flow must converge").toBe(true);

    // Verify Arc Flash direct API enforces either PILOT M1-A 403 or certified educational disclaimer
    const directArcResp = await page.context().request.post(`${resolvedApiUrl}/api/v1/studies/run`, {
      data: {
        study_type: "arc_flash",
        parameters: {
          bus_id: 1,
          voltage_kv: 0.48,
          bolted_fault_current_ka: 25.0,
          arc_duration_sec: 0.1,
          clearing_time_s: 0.1,
          working_distance_mm: 457.0,
          arc_gap_mm: 25.0,
          electrode_config: "VCB",
          enclosure_type: "box",
          enclosure_width_mm: 508.0,
          enclosure_height_mm: 508.0,
          enclosure_depth_mm: 508.0,
        },
        system: {
          base_mva: 100.0,
          buses: [{ bus_id: 1, base_kv: 0.48, bus_type: "pq" }],
        },
      },
      headers: apiHeaders,
    });

    const directArcStatus = directArcResp.status();
    const directData = await directArcResp.json();
    if (directArcStatus === 200) {
      const directAfData = directData.data || directData.results || directData;
      const directStatus = directData.compliance_status || directAfData.compliance_status;
      expect(
        directStatus,
        "Direct Arc Flash compliance status must be strictly NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
      ).toBe("NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL");

      const directDisclaimer = directData.compliance_disclaimer || directAfData.compliance_disclaimer;
      expect(
        directDisclaimer,
        "Direct Arc Flash compliance_disclaimer must be present and non-empty"
      ).toBeTruthy();

      const lowerDirectDisclaimer = String(directDisclaimer).toLowerCase();
      expect(
        lowerDirectDisclaimer,
        "Direct Arc Flash compliance_disclaimer must state educational model limitation"
      ).toContain("educational");
      expect(
        lowerDirectDisclaimer,
        "Direct Arc Flash compliance_disclaimer must prohibit PPE / safety label use"
      ).toMatch(/ppe|safety label/);
    } else {
      expect(
        directArcStatus,
        `Direct Arc Flash PILOT API must return 200 (when enabled) or 403 PILOT_FEATURE_FLAG_DISABLED, got ${directArcStatus}`
      ).toBe(403);
      expect(
        JSON.stringify(directData),
        "Direct Arc Flash 403 response must carry PILOT_FEATURE_FLAG_DISABLED"
      ).toContain("PILOT_FEATURE_FLAG_DISABLED");
    }
  });
});
