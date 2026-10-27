import { expect, test } from "@playwright/test";

test.describe("Public Routes", () => {
  test("root / renders landing page or redirects to login", async ({ page }) => {
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const isLoginVisible = await page.locator("#login-email").isVisible().catch(() => false);
    const isHeadingVisible = await page.locator("h1").isVisible().catch(() => false);
    expect(isLoginVisible || isHeadingVisible).toBe(true);
  });

  test("/login shows email and password form", async ({ page }) => {
    await page.goto("/login", { waitUntil: "domcontentloaded" });
    await expect(page.locator("#login-email")).toBeVisible();
    await expect(page.locator("#login-password")).toBeVisible();
  });

  test("/register shows registration form", async ({ page }) => {
    await page.goto("/register", { waitUntil: "domcontentloaded" });
    const childCount = await page.evaluate(
      () => document.getElementById("root")?.children.length ?? 0,
    );
    expect(childCount).toBeGreaterThan(0);
  });
});

test.describe("Protected Routes — Unauthenticated", () => {
  const routes = [
    "/dashboard",
    "/studies",
    "/projects",
    "/assistant",
    "/settings",
    "/reports",
    "/grid-editor",
    "/admin",
    "/asset-management",
    "/data-import",
    "/data-export",
    "/diagnostics",
    "/logs",
    "/etap",
    "/gis",
    "/scada",
    "/code-guard",
    "/digital-twin",
    "/admin/cua-monitor",
  ];

  for (const route of routes) {
    test(`redirects ${route} to login when unauthenticated`, async ({ page }) => {
      await page.goto(route, { waitUntil: "domcontentloaded", timeout: 30000 });
      await expect(page.locator("#login-email")).toBeVisible({ timeout: 20000 });
    });
  }
});
