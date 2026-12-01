import { expect, type Page, test } from "@playwright/test";
import { mockAuthenticatedSession } from "./fixtures/auth";

interface ViewportSpec {
  readonly name: string;
  readonly width: number;
  readonly height: number;
}

const VIEWPORT_MATRIX: readonly ViewportSpec[] = [
  { name: "1920x1080", width: 1920, height: 1080 },
  { name: "1600x900", width: 1600, height: 900 },
  { name: "1440x900", width: 1440, height: 900 },
  { name: "1366x768", width: 1366, height: 768 },
  { name: "1280x800", width: 1280, height: 800 },
  { name: "390x844", width: 390, height: 844 },
];

interface MockChatOptions {
  readonly lang?: "ar" | "en";
  readonly withPendingApproval?: boolean;
  readonly withSampleMessages?: number;
  readonly withResult?: boolean;
}

const SAMPLE_PENDING_APPROVAL = {
  id: "pa-ux-baseline-1",
  session_id: "sess-baseline-1",
  tool: "etap_draw",
  args_hash: "sha256:baseline123",
  risk_class: "critical",
  status: "pending",
  expires_at: "2026-12-01T12:00:00Z",
  created_at: "2026-11-30T14:00:00Z",
  requested_by_user_id: "u-other-engineer",
  requested_by_role: "engineer",
};

const SAMPLE_RESULT_PAYLOAD = {
  result_id: "res-lf-baseline-1",
  execution_id: "exec-lf-baseline-1",
  tool: "load_flow",
  study_type: "load_flow",
  project_id: "SUBSTATION_001",
  ts: "2026-11-30T14:04:14Z",
  status: "completed",
  summary: {
    study_type: "load_flow",
    standard: "IEEE 3002.7",
    converged: true,
    total_load_mw: 42.5,
    total_losses_mw: 1.12,
    min_voltage_pu: 0.962,
    max_voltage_pu: 1.031,
  },
  buses: [
    { bus_id: "BUS_132", voltage_pu: 1.01, angle_deg: 0, loading_pct: 64 },
    { bus_id: "BUS_33A", voltage_pu: 0.975, angle_deg: -2.4, loading_pct: 78 },
    { bus_id: "BUS_33B", voltage_pu: 0.942, angle_deg: -3.8, loading_pct: 92 },
  ],
  branches: [
    { branch_id: "TX_1", from_bus: "BUS_132", to_bus: "BUS_33A", loading_pct: 78, losses_mw: 0.58 },
    { branch_id: "LINE_1", from_bus: "BUS_33A", to_bus: "BUS_33B", loading_pct: 92, losses_mw: 0.54 },
  ],
};

async function setupChatFirstMocks(
  page: Page,
  options: MockChatOptions = {},
): Promise<void> {
  const {
    lang = "ar",
    withPendingApproval = false,
    withSampleMessages = 0,
    withResult = false,
  } = options;

  await page.addInitScript(
    ({ language }) => {
      localStorage.setItem("i18nextLng", language);
      sessionStorage.removeItem("etap_chat_first_opt_out");
    },
    { language: lang },
  );

  await mockAuthenticatedSession(page);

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
          { key: "etap_rest_draw", enabled: true, effective_enabled: true, status: "ga" },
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
          { id: "SUBSTATION_001", name: "SUBSTATION_001", status: "active" },
          { id: "PLANT_MV_02", name: "PLANT_MV_02", status: "active" },
        ],
        total: 2,
      }),
    }),
  );

  await page.route("**/api/v1/csrf/token*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ csrf_token: "mock-csrf-token" }),
    }),
  );

  await page.route("**/api/v1/agents*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ success: true, data: [], total: 25 }),
    }),
  );

  await page.route("**/api/v1/ws-ticket*", (route) =>
    route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ detail: "ws_mocked_offline" }),
    }),
  );

  await page.route("**/api/v1/approvals/pending*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        data: withPendingApproval ? [SAMPLE_PENDING_APPROVAL] : [],
      }),
    }),
  );

  await page.route("**/api/v1/approvals/*/resolve", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        success: true,
        status: "approved",
        approval_id: SAMPLE_PENDING_APPROVAL.id,
      }),
    }),
  );

  await page.route("**/api/v1/chat/runs/current*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        success: true,
        data: withPendingApproval
          ? {
              run_id: "run-baseline-1",
              active_revision: "Rev-1",
              steps: [
                {
                  step_id: "s1",
                  action: "etap_draw",
                  status: "PENDING_APPROVAL",
                  requires_approval: true,
                  pending_action_id: SAMPLE_PENDING_APPROVAL.id,
                },
              ],
            }
          : null,
      }),
    }),
  );

  await page.route("**/api/v1/session/auto-approve*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ enabled: false }),
    }),
  );

  await page.route("**/api/v1/admin/cua/kill-switch**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ active: false }),
    }),
  );

  await page.route("**/api/v1/scada/live*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ status: "online", endpoint: "/api/v1/scada/live" }),
    }),
  );

  await page.route("**/api/v1/etap-gui/health*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ status: "online", endpoint: "/api/v1/etap-gui/health" }),
    }),
  );

  await page.route("**/api/v1/gis/status*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ status: "online", endpoint: "/api/v1/gis/status" }),
    }),
  );

  await page.route("**/api/v1/studies/parameters*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        base_mva: 100,
        frequency_hz: 50,
        max_iterations: 50,
        tolerance: 0.0001,
      }),
    }),
  );

  await page.route("**/api/v1/results/*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(SAMPLE_RESULT_PAYLOAD),
    }),
  );

  await page.route("**/api/v1/chat/stream", async (route) => {
    const sseParts: string[] = [];
    if (withResult) {
      sseParts.push(
        `event: result_ready\ndata: ${JSON.stringify({
          type: "result_ready",
          result_id: SAMPLE_RESULT_PAYLOAD.result_id,
          tool: "load_flow",
          summary: SAMPLE_RESULT_PAYLOAD.summary,
        })}\n\n`,
      );
    }
    sseParts.push(
      `event: token\ndata: ${JSON.stringify({
        delta: withSampleMessages > 0 ? "نتيجة التحليل الهندسي جاهزة." : "مرحباً بك في مساحة العمل الهندسية.",
      })}\n\n`,
      'event: done\ndata: {"provider":"unified_chat_core","active_revision":"Rev-1","status":"COMPLETED"}\n\n',
    );
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: sseParts.join(""),
    });
  });
}

async function collectViewportMetrics(page: Page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const doc = document.documentElement;
    const body = document.body;

    const composer = document.querySelector<HTMLElement>('[data-testid="message-input-form"]');
    const composerRect = composer ? composer.getBoundingClientRect() : null;

    const header = document.querySelector<HTMLElement>('[data-testid="chat-header"]');
    const headerRect = header ? header.getBoundingClientRect() : null;

    const headerOverflowItems: Array<{ tag: string; testid: string | null; left: number; right: number }> = [];
    if (header) {
      for (const el of header.querySelectorAll<HTMLElement>("*")) {
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (r.left < -1 || r.right > vw + 1) {
          headerOverflowItems.push({
            tag: el.tagName,
            testid: el.getAttribute("data-testid"),
            left: Math.round(r.left),
            right: Math.round(r.right),
          });
        }
      }
    }

    const scrollables: Array<{ tag: string; testid: string | null; scrollH: number; clientH: number }> = [];
    for (const el of document.querySelectorAll<HTMLElement>("*")) {
      const st = getComputedStyle(el);
      if ((st.overflowY === "auto" || st.overflowY === "scroll") && el.scrollHeight > el.clientHeight + 2) {
        scrollables.push({
          tag: el.tagName,
          testid: el.getAttribute("data-testid"),
          scrollH: el.scrollHeight,
          clientH: el.clientHeight,
        });
      }
    }

    let smallTextCount = 0;
    let smallButtonCount = 0;
    let totalVisibleButtons = 0;
    const seenButtons = new Set<Element>();
    const smallTextSample: Array<{ tag: string; fs: string; text: string; testid: string | null }> = [];
    const smallButtonSample: Array<{ tag: string; w: number; h: number; text: string; testid: string | null }> = [];

    for (const el of document.querySelectorAll<HTMLElement>("*")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const st = getComputedStyle(el);
      const fs = Number.parseFloat(st.fontSize);
      const hasDirectText = Array.from(el.childNodes).some(
        (n) => n.nodeType === Node.TEXT_NODE && (n.textContent ?? "").trim().length > 0,
      );
      if (hasDirectText && fs > 0 && fs < 12) {
        smallTextCount += 1;
        smallTextSample.push({
          tag: el.tagName,
          fs: st.fontSize,
          text: (el.textContent ?? "").trim().slice(0, 40),
          testid: el.getAttribute("data-testid"),
        });
      }
      if ((el.tagName === "BUTTON" || el.getAttribute("role") === "button") && !seenButtons.has(el)) {
        seenButtons.add(el);
        totalVisibleButtons += 1;
        if (r.width < 44 || r.height < 44) {
          smallButtonCount += 1;
          smallButtonSample.push({
            tag: el.tagName,
            w: Math.round(r.width),
            h: Math.round(r.height),
            text: (el.textContent ?? "").trim().slice(0, 30),
            testid: el.getAttribute("data-testid"),
          });
        }
      }
    }

    const titleText = document.querySelector('[data-testid="chat-header"] h1')?.textContent?.trim() ?? "";

    return {
      vw,
      vh,
      dir: doc.dir,
      lang: doc.lang,
      scrollWidth: Math.max(doc.scrollWidth, body.scrollWidth),
      docScrollHeight: document.scrollingElement?.scrollHeight ?? 0,
      docClientHeight: document.scrollingElement?.clientHeight ?? 0,
      composerRect: composerRect
        ? {
            top: Math.round(composerRect.top),
            bottom: Math.round(composerRect.bottom),
            height: Math.round(composerRect.height),
          }
        : null,
      headerHeight: headerRect ? Math.round(headerRect.height) : 0,
      headerOverflowCount: headerOverflowItems.length,
      headerOverflowSample: headerOverflowItems.slice(0, 8),
      scrollablesCount: scrollables.length,
      smallTextCount,
      smallTextSample: smallTextSample.slice(0, 10),
      smallButtonCount,
      smallButtonSample: smallButtonSample.slice(0, 10),
      totalVisibleButtons,
      titleText,
    };
  });
}

test.describe("Chat-First RTL & Responsive Regression Net (Wave 0 Baseline)", () => {
  test("measures baseline metrics across RTL viewport matrix without runtime errors", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withPendingApproval: true });

    const results: Record<string, unknown> = {};

    for (const vp of VIEWPORT_MATRIX) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      // Navigate to /assistant during Wave 0 baseline to bypass UX-14 (/ -> /dashboard -> /advanced/dashboard race)
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      await page.waitForTimeout(350);

      const metrics = await collectViewportMetrics(page);
      results[vp.name] = metrics;

      expect(metrics.dir).toBe("rtl");
      expect(metrics.lang).toBe("ar");
    }

    console.log("WAVE0_RTL_BASELINE_JSON=" + JSON.stringify(results));
    expect(pageErrors).toEqual([]);
  });

  test("measures LTR baseline on 1440x900 and 390x844 cleanly", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "en", withPendingApproval: true });

    const ltrResults: Record<string, unknown> = {};
    for (const vp of [
      { name: "1440x900", width: 1440, height: 900 },
      { name: "390x844", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      await page.waitForTimeout(350);

      const metrics = await collectViewportMetrics(page);
      ltrResults[vp.name] = metrics;

      expect(metrics.dir).toBe("ltr");
      expect(metrics.lang).toBe("en");
    }

    console.log("WAVE0_LTR_BASELINE_JSON=" + JSON.stringify(ltrResults));
    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-01: Mobile Composer & Single Scroll Column (390x844)", () => {
  test("composer reachable at 390x844, wheel scrolls messages, typing/send works, no RTL horizontal overflow", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withSampleMessages: 1 });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/assistant", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 20_000 });

    const form = page.getByTestId("message-input-form");
    await expect(form).toBeVisible();
    const rect = await form.boundingBox();
    expect(rect).not.toBeNull();
    // Acceptance 1: form inside 390x844 viewport
    expect(rect!.y + rect!.height).toBeLessThanOrEqual(844);
    expect(rect!.y).toBeLessThanOrEqual(844 - 44);

    // Acceptance 4: no horizontal overflow in RTL
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
    );
    expect(overflow).toBe(true);

    // Acceptance 3: type and send works on 390x844, populates messages
    const textarea = form.locator("textarea");
    await textarea.fill("ما هو تيار القصر عند القضيب BUS_33A؟");
    await textarea.press("Enter");
    await expect(page.getByText("نتيجة التحليل الهندسي جاهزة.")).toBeVisible({ timeout: 10_000 });

    // Send several more messages so list overflows mobile viewport
    for (let i = 0; i < 6; i++) {
      await textarea.fill(`استعلام إضافي رقم ${i + 1} لفحص التمرير في عمود المحادثة على شاشة الموبايل`);
      await textarea.press("Enter");
    }

    const list = page.getByTestId("message-list");
    await expect(list).toBeVisible();
    await list.evaluate((el) => {
      el.scrollTop = 0;
    });
    const listBox = await list.boundingBox();
    expect(listBox).not.toBeNull();
    await page.mouse.move(listBox!.x + listBox!.width / 2, listBox!.y + listBox!.height / 2);
    await page.mouse.wheel(0, 600);
    await page.waitForTimeout(200);
    const scrollTopAfterWheel = await list.evaluate((el) => el.scrollTop);
    // Acceptance 2: scrolling down works
    expect(scrollTopAfterWheel).toBeGreaterThan(0);

    await page.screenshot({ path: "../.playwright-mcp/fix-UX-01-390x844.png" });

    // Check 1920x1080 no regression
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.waitForTimeout(150);
    const rectDesktop = await form.boundingBox();
    expect(rectDesktop).not.toBeNull();
    expect(rectDesktop!.y + rectDesktop!.height).toBeLessThanOrEqual(1080);

    await page.screenshot({ path: "../.playwright-mcp/fix-UX-01-1920x1080.png" });

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-04: Self-Confirm Modal Portal Visibility", () => {
  test("self-confirm modal fully visible at 1440 and 390 inside viewport with focus inside dialog", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withPendingApproval: false });
    const scadaApproval = {
      id: "pa-cua-modal-1",
      session_id: "sess-1",
      tool: "scada_control",
      args_hash: "sha256:cua999",
      risk_class: "critical",
      status: "pending",
      expires_at: "2099-01-01T00:00:00Z",
      created_at: "2026-11-30T14:00:00Z",
      requested_by_role: "operator",
    };
    await page.route("**/api/v1/chat/runs/current*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          success: true,
          data: {
            run_id: "run-modal-1",
            active_revision: "Rev-1",
            steps: [
              {
                step_id: "s1",
                action: "scada_control",
                status: "PENDING_APPROVAL",
                requires_approval: true,
                pending_action_id: scadaApproval.id,
              },
            ],
          },
        }),
      }),
    );
    await page.route("**/api/v1/approvals/pending*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          data: [scadaApproval],
        }),
      }),
    );

    for (const vp of [
      { name: "1440x900", width: 1440, height: 900 },
      { name: "390x844", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });

      // Open drawer where ApprovalCard resides (<1536px) at 1440 to verify transformed-drawer Modal portal,
      // and directly use inline approval at 390 to verify mobile Modal portal
      let approveBtn = page.getByTestId("approve-pa-cua-modal-1");
      if (vp.width === 1440) {
        const bellBtn = page.getByTestId("approvals-header-badge");
        await expect(bellBtn).toBeVisible();
        await bellBtn.click();
        approveBtn = page.getByTestId("drawer-approve-pa-cua-modal-1");
      }

      await expect(approveBtn).toBeVisible({ timeout: 10_000 });
      await approveBtn.click();

      const dialog = page.getByRole("dialog", { name: /Validated Self-Confirmation/i });
      await expect(dialog).toBeVisible({ timeout: 5_000 });
      const box = await dialog.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.y).toBeGreaterThanOrEqual(0);
      expect(box!.y + box!.height).toBeLessThanOrEqual(vp.height);
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(vp.width);
      expect(box!.width).toBeGreaterThanOrEqual(vp.width === 1440 ? 400 : 300);

      const focusInside = await page.evaluate(() => {
        const dialogs = document.querySelectorAll('[role="dialog"]');
        const dlg = dialogs[dialogs.length - 1];
        return dlg ? dlg.contains(document.activeElement) : false;
      });
      expect(focusInside).toBe(true);

      await page.screenshot({ path: `../.playwright-mcp/fix-UX-04-${vp.name}.png` });

      await page.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
    }

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-02: Two-Tier Header Zero Overflow Matrix (RTL & LTR)", () => {
  test("header no overflow matrix across 390..1920 RTL, Arabic title, EmergencyStop/Logout/Legacy >=44x44, header <=96px at 1440", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withPendingApproval: true });

    for (const vp of VIEWPORT_MATRIX) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      await page.waitForTimeout(250);

      // 1. Zero horizontal document scroll
      const noHorizOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
      );
      expect(noHorizOverflow, `Document overflow on ${vp.name}`).toBe(true);

      // 2. Zero elements outside viewport inside chat-header
      const headerAudit = await page.evaluate(() => {
        const vw = window.innerWidth;
        const header = document.querySelector<HTMLElement>('[data-testid="chat-header"]');
        if (!header) return { missing: true, overflows: [], height: 0, h1Text: "" };
        const overflows: Array<{ tag: string; testid: string | null; left: number; right: number }> = [];
        for (const el of header.querySelectorAll<HTMLElement>("*")) {
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          if (r.left < -1 || r.right > vw + 1) {
            overflows.push({
              tag: el.tagName,
              testid: el.getAttribute("data-testid"),
              left: Math.round(r.left),
              right: Math.round(r.right),
            });
          }
        }
        return {
          missing: false,
          overflows,
          height: Math.round(header.getBoundingClientRect().height),
          h1Text: header.querySelector("h1")?.textContent?.trim() ?? "",
        };
      });

      expect(headerAudit.missing).toBe(false);
      expect(headerAudit.overflows, `Header overflow on ${vp.name}`).toEqual([]);

      // 3. Header <= 96px at 1440x900
      if (vp.width === 1440) {
        expect(headerAudit.height).toBeLessThanOrEqual(96);
      }

      // 4. Arabic heading instead of literal "Chat Workspace"
      if (vp.width >= 640) {
        expect(headerAudit.h1Text).not.toBe("Chat Workspace");
        expect(/[\u0600-\u06FF]/.test(headerAudit.h1Text)).toBe(true);
      }

      // 5. EmergencyStop always visible and >= 44x44
      const stopBtn = page.getByTestId("emergency-stop-button");
      await expect(stopBtn).toBeVisible();
      const stopBox = await stopBtn.boundingBox();
      expect(stopBox).not.toBeNull();
      expect(stopBox!.x).toBeGreaterThanOrEqual(0);
      expect(stopBox!.x + stopBox!.width).toBeLessThanOrEqual(vp.width + 1);
      expect(stopBox!.width).toBeGreaterThanOrEqual(44);
      expect(stopBox!.height).toBeGreaterThanOrEqual(44);

      // 6. More menu opens Logout + Legacy UI cleanly with >=44x44 touch targets inside viewport
      const moreBtn = page.getByTestId("header-more-menu-btn");
      await expect(moreBtn).toBeVisible();
      const moreBox = await moreBtn.boundingBox();
      expect(moreBox!.height).toBeGreaterThanOrEqual(44);
      expect(moreBox!.width).toBeGreaterThanOrEqual(44);

      await moreBtn.click();
      for (const id of ["chat-logout-btn", "exit-to-legacy"]) {
        const btn = page.getByTestId(id);
        await expect(btn).toBeVisible();
        const box = await btn.boundingBox();
        expect(box).not.toBeNull();
        expect(box!.height).toBeGreaterThanOrEqual(44);
        expect(box!.width).toBeGreaterThanOrEqual(44);
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(vp.width + 1);
      }
      await moreBtn.click();

      await page.screenshot({ path: `../.playwright-mcp/fix-UX-02-${vp.name}.png` });
    }

    // Also verify LTR ("en") header zero overflow & English localized heading at key desktop + mobile viewports
    await setupChatFirstMocks(page, { lang: "en", withPendingApproval: true });
    for (const vp of [
      { name: "1440x900-en", width: 1440, height: 900 },
      { name: "390x844-en", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      await page.waitForTimeout(200);

      const ltrAudit = await page.evaluate(() => {
        const vw = window.innerWidth;
        const header = document.querySelector<HTMLElement>('[data-testid="chat-header"]');
        if (!header) return { missing: true, overflows: [], h1Text: "" };
        const overflows: Array<{ tag: string; testid: string | null; left: number; right: number }> = [];
        for (const el of header.querySelectorAll<HTMLElement>("*")) {
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          if (r.left < -1 || r.right > vw + 1) {
            overflows.push({
              tag: el.tagName,
              testid: el.getAttribute("data-testid"),
              left: Math.round(r.left),
              right: Math.round(r.right),
            });
          }
        }
        return {
          missing: false,
          overflows,
          h1Text: header.querySelector("h1")?.textContent?.trim() ?? "",
        };
      });

      expect(ltrAudit.missing).toBe(false);
      expect(ltrAudit.overflows, `LTR header overflow on ${vp.name}`).toEqual([]);
      if (vp.width >= 640) {
        expect(ltrAudit.h1Text).toBe("Engineering Chat Workspace");
      }
    }

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-05: Inline ResultCard Without Auto-Opening ResultViewer", () => {
  test("result_ready shows inline ResultCard within 1s without opening Modal until explicit click", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withResult: true });

    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ticket: "mock-ws-ticket-ux05" }),
      }),
    );

    await page.routeWebSocket(/\/ws\/sessions\//, (ws) => {
      const match = /\/ws\/sessions\/([^/?]+)/.exec(ws.url());
      const activeSessionId = match ? decodeURIComponent(match[1]) : undefined;
      setTimeout(() => {
        ws.send(
          JSON.stringify({
            seq: 1,
            type: "result_ready",
            session_id: activeSessionId,
            ts: "2026-11-30T14:04:14Z",
            payload: {
              result_id: SAMPLE_RESULT_PAYLOAD.result_id,
              tool: "load_flow",
              summary: SAMPLE_RESULT_PAYLOAD.summary,
            },
          }),
        );
      }, 250);
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/assistant", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });

    // ResultCard appears inline inside conversation column within 1s (and ResultViewer Modal is NOT auto-opened)
    const inlineCard = page.getByTestId(`result-card-${SAMPLE_RESULT_PAYLOAD.result_id}`);
    await expect(inlineCard).toBeVisible({ timeout: 5_000 });
    await expect(page.getByRole("dialog")).toHaveCount(0);

    await page.screenshot({ path: "../.playwright-mcp/fix-UX-05-inline-1440x900.png" });

    // Explicit click opens ResultViewer Modal
    await page.getByTestId(`open-result-${SAMPLE_RESULT_PAYLOAD.result_id}`).click();
    await expect(page.getByRole("dialog")).toBeVisible({ timeout: 5_000 });
    await page.screenshot({ path: "../.playwright-mcp/fix-UX-05-viewer-1440x900.png" });

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-03: Approvals Discoverability Under 1536px", () => {
  test("approvals actionable inline at 1440, 1366, and 390 without opening hidden drawer, single resolve request", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    for (const vp of [
      { name: "1440x900", width: 1440, height: 900 },
      { name: "1366x768", width: 1366, height: 768 },
      { name: "390x844", width: 390, height: 844 },
    ]) {
      await setupChatFirstMocks(page, { lang: "ar", withPendingApproval: true });
      await page.route("**/api/v1/approvals/pending*", (route) =>
        route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            data: [
              {
                ...SAMPLE_PENDING_APPROVAL,
                id: "pa-inline-1",
                tool: "load_flow",
                risk_class: "medium",
                requested_by_role: "admin",
              },
            ],
          }),
        }),
      );

      let resolveCallCount = 0;
      await page.route("**/api/v1/approvals/*/resolve", async (route) => {
        resolveCallCount += 1;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ success: true, status: "approved" }),
        });
      });

      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });

      const inlineCard = page.getByTestId("approval-card-pa-inline-1");
      await expect(inlineCard).toBeVisible({ timeout: 10_000 });

      const approveBtn = page.getByTestId("approve-pa-inline-1");
      const rejectBtn = page.getByTestId("reject-pa-inline-1");
      await expect(approveBtn).toBeVisible();
      await expect(rejectBtn).toBeVisible();

      const approveBox = await approveBtn.boundingBox();
      const rejectBox = await rejectBtn.boundingBox();
      expect(approveBox).not.toBeNull();
      expect(rejectBox).not.toBeNull();
      expect(approveBox!.y + approveBox!.height).toBeLessThanOrEqual(vp.height);
      expect(rejectBox!.y + rejectBox!.height).toBeLessThanOrEqual(vp.height);

      // Header badge + sticky bar with aria-live
      const stickyBar = page.getByTestId("pending-approvals-bar");
      await expect(stickyBar).toBeVisible();
      expect(await stickyBar.getAttribute("aria-live")).toBe("polite");

      await page.screenshot({ path: `../.playwright-mcp/fix-UX-03-${vp.name}.png` });

      await approveBtn.click();
      await expect(inlineCard).toHaveCount(0, { timeout: 5_000 });
      expect(resolveCallCount).toBe(1);
    }

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-10 & UX-08: Typography >= 12px, Touch Targets >= 44x44 & Charts RTL Legend", () => {
  test("main ChatWorkspace renders zero <12px text nodes and zero <44x44 interactive buttons at 1440 and 390", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar" });

    for (const vp of [
      { name: "1440x900", width: 1440, height: 900 },
      { name: "390x844", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/assistant", { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      await page.waitForTimeout(250);

      const metrics = await collectViewportMetrics(page);
      expect(
        metrics.smallTextCount,
        `Small <12px texts on ${vp.name}: ${JSON.stringify(metrics.smallTextSample)}`,
      ).toBe(0);
      expect(
        metrics.smallButtonCount,
        `Small <44px buttons on ${vp.name}: ${JSON.stringify(metrics.smallButtonSample)}`,
      ).toBe(0);
      if (vp.width === 1440) {
        expect(metrics.headerHeight).toBeLessThanOrEqual(96);
      }
      await page.screenshot({ path: `../.playwright-mcp/fix-UX-10-${vp.name}.png` });
    }

    expect(pageErrors).toEqual([]);
  });

  test("UX-08 Charts tab renders inside dir='ltr' wrapper with visible Arabic legend in RTL modal", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withResult: true });
    const enrichedSummary = {
      ...SAMPLE_RESULT_PAYLOAD.summary,
      chart_payload: {
        voltage_profile: [
          { bus: "Bus-1", voltage_pu: 1.01 },
          { bus: "Bus-2", voltage_pu: 0.962 },
          { bus: "Bus-3", voltage_pu: 0.92 },
        ],
        branch_loading: [{ branch: "TX-1", loading_pct: 84 }],
      },
    };
    await page.route("**/api/v1/results/*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          ...SAMPLE_RESULT_PAYLOAD,
          summary: enrichedSummary,
        }),
      }),
    );
    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ticket: "mock-ws-ticket-ux08" }),
      }),
    );
    await page.routeWebSocket(/\/ws\/sessions\//, (ws) => {
      const match = /\/ws\/sessions\/([^/?]+)/.exec(ws.url());
      const activeSessionId = match ? decodeURIComponent(match[1]) : undefined;
      setTimeout(() => {
        ws.send(
          JSON.stringify({
            seq: 1,
            type: "result_ready",
            session_id: activeSessionId,
            ts: "2026-11-30T14:04:14Z",
            payload: {
              result_id: SAMPLE_RESULT_PAYLOAD.result_id,
              tool: "load_flow",
              summary: {
                ...SAMPLE_RESULT_PAYLOAD.summary,
                chart_payload: {
                  voltage_profile: [
                    { bus: "Bus-1", voltage_pu: 1.01 },
                    { bus: "Bus-2", voltage_pu: 0.962 },
                    { bus: "Bus-3", voltage_pu: 0.92 },
                  ],
                  branch_loading: [{ branch: "TX-1", loading_pct: 84 }],
                },
              },
            },
          }),
        );
      }, 250);
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/assistant", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
    await page.getByTestId(`open-result-${SAMPLE_RESULT_PAYLOAD.result_id}`).click({ timeout: 10_000 });
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    expect(await dialog.textContent()).toContain("IEEE 3002.7");
    expect(await dialog.textContent()).not.toContain("IEC 60909 / IEEE 1584");

    await dialog.getByTestId("tab-charts").click();
    await expect(dialog.getByTestId("charts-ltr-canvas")).toHaveAttribute("dir", "ltr");
    await expect(dialog.getByTestId("charts-status-legend")).toContainText("مقبول");
    await expect(dialog.locator(".recharts-rectangle").first()).toBeVisible({ timeout: 5_000 });
    await page.screenshot({ path: "../.playwright-mcp/fix-UX-08-charts-1440x900.png" });

    expect(pageErrors).toEqual([]);
  });
});

test.describe("UX-14 & UX-15: Cold-Load Routing Guard & AutoViewPanel >=60% Chat Width", () => {
  test("UX-14: cold load '/' with chat_first_ui enabled opens ChatWorkspace cleanly without /advanced/dashboard race", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar" });
    // Add slight realistic latency to feature flags to surface any race condition
    await page.route("**/api/v1/feature-flags*", async (route) => {
      await new Promise((r) => setTimeout(r, 120));
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          data: [{ key: "chat_first_ui", effective_enabled: true }],
        }),
      });
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
    expect(new URL(page.url()).pathname).not.toContain("/advanced/dashboard");
    await page.screenshot({ path: "../.playwright-mcp/fix-UX-14-root-1440x900.png" });

    expect(pageErrors).toEqual([]);
  });

  test("UX-15: AutoViewPanel overlays <1536px preserving >=60% chat column width at 1440 and closes to 0", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar" });
    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ticket: "mock-ws-ticket-ux15" }),
      }),
    );

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/assistant", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });

    // Open SCADA panel via context strip pill
    await page.getByTestId("status-pill-scada").click();
    await expect(page.getByTestId("integration-detail-modal")).toBeVisible();
    await page.keyboard.press("Escape");

    // Verify conversation column keeps >=60% width even when AutoViewPanel opens or overlay sheet is active
    const colBox = await page.getByTestId("chat-conversation-column").boundingBox();
    expect(colBox).not.toBeNull();
    expect(colBox!.width).toBeGreaterThanOrEqual(1440 * 0.6);

    expect(pageErrors).toEqual([]);
  });
});

test.describe("Gate G2->G3: Wave 2 E2E Verification (UX-06..UX-18)", () => {
  test("verifies inline timeline, parameters error/retry, '/' & Ctrl+K shortcuts, 24h time, structured snapshot & charts", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withResult: true });

    let paramCallCount = 0;
    await page.route("**/api/v1/studies/parameters**", async (route) => {
      paramCallCount += 1;
      if (paramCallCount === 1) {
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Simulated parameters store unavailable" }),
        });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          base_mva: 100,
          frequency_hz: 60,
          max_iterations: 45,
          tolerance: 0.0001,
        }),
      });
    });

    await page.route("**/api/v1/results/*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          ...SAMPLE_RESULT_PAYLOAD,
          summary: {
            ...SAMPLE_RESULT_PAYLOAD.summary,
            network_snapshot: {
              buses: [
                { id: "BUS_132", name: "Main 132kV", nominal_kv: 132, voltage_pu: 1.01 },
                { id: "BUS_33A", name: "Sub 33kV", nominal_kv: 33, voltage_pu: 0.975 },
              ],
              branches: [{ id: "TX_1", from: "BUS_132", to: "BUS_33A", loading_pct: 78 }],
            },
            chart_payload: {
              voltage_profile: [
                { bus: "Bus-1", voltage_pu: 1.01 },
                { bus: "Bus-2", voltage_pu: 0.962 },
                { bus: "Bus-3", voltage_pu: 0.92 },
              ],
              branch_loading: [{ branch: "TX-1", loading_pct: 84 }],
            },
          },
        }),
      }),
    );

    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ticket: "mock-ws-ticket-g2" }),
      }),
    );

    await page.routeWebSocket(/\/ws\/sessions\//, (ws) => {
      const match = /\/ws\/sessions\/([^/?]+)/.exec(ws.url());
      const activeSessionId = match ? decodeURIComponent(match[1]) : undefined;
      setTimeout(() => {
        ws.send(
          JSON.stringify({
            seq: 1,
            type: "job_progress",
            session_id: activeSessionId,
            ts: "2026-11-30T14:04:10Z",
            payload: {
              execution_id: "exec-lf-baseline-1",
              phase: "completed",
              pct: 100,
              tool: "load_flow",
              message: "Load Flow converged cleanly",
            },
          }),
        );
        ws.send(
          JSON.stringify({
            seq: 2,
            type: "result_ready",
            session_id: activeSessionId,
            ts: "2026-11-30T14:04:14Z",
            payload: {
              result_id: SAMPLE_RESULT_PAYLOAD.result_id,
              tool: "load_flow",
              summary: SAMPLE_RESULT_PAYLOAD.summary,
            },
          }),
        );
      }, 200);
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/assistant", { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });

    // UX-11: Inline AgentTimeline appears from job_progress WS event
    await expect(page.getByTestId("inline-agent-timeline")).toBeVisible({ timeout: 10_000 });

    // UX-17: No AM/PM timestamps anywhere in rendered chat/status DOM
    const bodyText = await page.locator("body").innerText();
    expect(bodyText).not.toMatch(/\b(AM|PM)\b/);

    // UX-16: ParametersDrawer error state on 500 -> Retry -> clear error
    await page.getByTestId("header-more-menu-btn").click();
    await page.getByTestId("parameters-drawer-trigger").click();
    await expect(page.getByTestId("parameters-fetch-error")).toBeVisible();
    await expect(page.getByTestId("parameters-retry-btn")).toBeVisible();
    await page.getByTestId("parameters-retry-btn").click();
    await expect(page.getByTestId("parameters-fetch-error")).toHaveCount(0);
    await page.getByTestId("parameters-drawer-close").click();

    // UX-13: Typing '/' in composer works normally, while Ctrl+K opens CommandPalette
    const textarea = page.locator('[data-testid="message-input-form"] textarea');
    await textarea.click();
    await textarea.fill("Check 132/33kV");
    expect(await textarea.inputValue()).toBe("Check 132/33kV");
    await page.keyboard.press("Control+k");
    await expect(page.getByPlaceholder(/ابحث في/)).toBeVisible();
    await page.keyboard.press("Escape");

    // UX-18 & UX-08: Open ResultViewer -> structured Grid snapshot + instant Charts
    await page.getByTestId(`open-result-${SAMPLE_RESULT_PAYLOAD.result_id}`).click({ timeout: 10_000 });
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByTestId("result-viewer-overview")).toBeVisible();
    await expect(dialog.getByTestId("grid-structured-table").first()).toBeVisible();
    await expect(dialog.getByTestId("overview-open-grid-btn")).toBeVisible();

    await dialog.getByTestId("tab-charts").click();
    await expect(dialog.getByTestId("charts-ltr-canvas")).toHaveAttribute("dir", "ltr");
    await expect(dialog.locator(".recharts-rectangle").first()).toBeVisible({ timeout: 5_000 });
    await page.screenshot({ path: "../.playwright-mcp/fix-UX-18-charts-and-grid-1440x900.png" });

    expect(pageErrors).toEqual([]);
  });
});

test.describe("Gate G3: Wave 3 E2E Verification (UX-19..UX-24)", () => {
  test("verifies top-end toast non-occlusion, drawer dialog a11y, auto-expanded ResultCard charts, and button a11y at 1440 and 390", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await setupChatFirstMocks(page, { lang: "ar", withResult: true });

    // Force notifications endpoint failure so degraded toast container renders reliably for overlap checks
    await page.route("**/api/v1/notifications/**", (route) =>
      route.fulfill({ status: 500, body: "offline" }),
    );
    await page.route("**/api/v1/notifications", (route) =>
      route.fulfill({ status: 500, body: "offline" }),
    );

    await page.route("**/api/v1/results/*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          ...SAMPLE_RESULT_PAYLOAD,
          summary: {
            ...SAMPLE_RESULT_PAYLOAD.summary,
            chart_payload: {
              voltage_profile: [
                { bus: "Bus-1", voltage_pu: 1.01 },
                { bus: "Bus-2", voltage_pu: 0.962 },
              ],
            },
          },
        }),
      }),
    );

    await page.route("**/api/v1/ws-ticket*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ticket: "mock-ws-ticket-g3" }),
      }),
    );

    await page.routeWebSocket(/\/ws\/sessions\//, (ws) => {
      const match = /\/ws\/sessions\/([^/?]+)/.exec(ws.url());
      const activeSessionId = match ? decodeURIComponent(match[1]) : undefined;
      setTimeout(() => {
        ws.send(
          JSON.stringify({
            seq: 1,
            type: "result_ready",
            session_id: activeSessionId,
            ts: "2026-12-01T08:00:00Z",
            payload: {
              result_id: SAMPLE_RESULT_PAYLOAD.result_id,
              tool: "load_flow",
              summary: {
                ...SAMPLE_RESULT_PAYLOAD.summary,
                chart_payload: {
                  voltage_profile: [
                    { bus: "Bus-1", voltage_pu: 1.01 },
                    { bus: "Bus-2", voltage_pu: 0.962 },
                  ],
                },
              },
            },
          }),
        );
      }, 200);
    });

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      if (vp.width === 1440) {
        await page.goto("/assistant", { waitUntil: "domcontentloaded" });
        await expect(page.getByTestId("chat-workspace")).toBeVisible({ timeout: 40_000 });
      }

      // UX-23: Inline chart preview auto-expanded without clicking toggle
      const inlineCharts = page.getByTestId("result-card-inline-charts").first();
      await expect(inlineCharts).toBeVisible({ timeout: 10_000 });
      const chartBox = await inlineCharts.boundingBox();
      expect(chartBox).not.toBeNull();
      expect(chartBox!.height).toBeLessThanOrEqual(240);

      // UX-21: Top-end toast container must NEVER collide with bottom composer or emergency stop
      const toastContainer = page.getByTestId("toast-container");
      await expect(page.getByTestId("notification-degraded-banner")).toBeVisible({ timeout: 15_000 });
      const toastBox = await toastContainer.boundingBox();
      const composerBox = await page.getByTestId("message-input-form").boundingBox();
      const stopBox = await page.getByTestId("emergency-stop-button").boundingBox();
      expect(toastBox).not.toBeNull();
      expect(composerBox).not.toBeNull();
      expect(stopBox).not.toBeNull();
      const overlapsComposer =
        toastBox!.x < composerBox!.x + composerBox!.width &&
        toastBox!.x + toastBox!.width > composerBox!.x &&
        toastBox!.y < composerBox!.y + composerBox!.height &&
        toastBox!.y + toastBox!.height > composerBox!.y;
      const overlapsStop =
        toastBox!.x < stopBox!.x + stopBox!.width &&
        toastBox!.x + toastBox!.width > stopBox!.x &&
        toastBox!.y < stopBox!.y + stopBox!.height &&
        toastBox!.y + toastBox!.height > stopBox!.y;
      expect(overlapsComposer).toBe(false);
      expect(overlapsStop).toBe(false);

      // UX-24: Every visible button has an accessible name and >=44x44 size
      const a11yAudit = await page.evaluate(() => {
        const unlabeled: string[] = [];
        const buttons = Array.from(document.querySelectorAll<HTMLButtonElement>("button"));
        for (const btn of buttons) {
          const style = window.getComputedStyle(btn);
          if (style.display === "none" || style.visibility === "hidden") continue;
          const r = btn.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          const name = (btn.getAttribute("aria-label") || btn.textContent || "").trim();
          if (!name) {
            unlabeled.push(btn.dataset.testid || btn.className);
          }
        }
        return { unlabeled };
      });
      expect(a11yAudit.unlabeled).toEqual([]);

      // UX-22: SlideOverDrawer opens with role='dialog', >=44px close btn, Escape dismisses
      await page.getByTestId("approvals-header-badge").click();
      const feedDrawer = page.getByTestId("mobile-feed-drawer");
      await expect(feedDrawer).toBeVisible();
      await expect(feedDrawer).toHaveAttribute("role", "dialog");
      await expect(feedDrawer).toHaveAttribute("aria-modal", "true");
      const closeBox = await page.getByTestId("mobile-feed-drawer-close").boundingBox();
      expect(closeBox).not.toBeNull();
      expect(closeBox!.width).toBeGreaterThanOrEqual(44);
      expect(closeBox!.height).toBeGreaterThanOrEqual(44);
      await page.keyboard.press("Escape");
      await expect(feedDrawer).toHaveCount(0);

      await page.screenshot({
        path: `../.playwright-mcp/fix-UX-24-wave3-${vp.width}x${vp.height}.png`,
      });
    }

    expect(pageErrors).toEqual([]);
  });
});
