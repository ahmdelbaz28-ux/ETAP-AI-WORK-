/**
 * Playwright journey for the network import page (launch phase 1, item 2):
 * the IEEE 9-bus example is loaded from the interface, previewed with its summary, approved
 * and saved with the fingerprint of that preview; an invalid file shows its located errors and
 * cannot be approved; the projects page offers the import and shows whether a network exists;
 * the page answers in Arabic as well.
 *
 * The API is mocked at the route level (no live backend): the assertions concern the
 * interface — what the user sees and what the page sends.
 */

import { expect, type Page, test } from "@playwright/test";
import { mockAuthenticatedSession, TEST_ADMIN } from "./fixtures/auth";

const PROJECT = {
  id: "p1",
  name: "Plant A",
  description: "",
  system_config: null,
  created_at: "2027-01-02T00:00:00Z",
  updated_at: "2027-01-02T00:00:00Z",
  created_by: TEST_ADMIN.user_id,
  status: "active",
};

const HASH = "f".repeat(64);

const VALID_PREVIEW = {
  valid: true,
  format: "etap-network-import/1",
  errors: [],
  warnings: [],
  summary: {
    name: "IEEE 9-bus WSCC benchmark (Anderson & Fouad)",
    base_mva: 100,
    bus_count: 9,
    line_count: 6,
    transformer_count: 3,
    generator_count: 0,
    load_count: 3,
    slack_bus_ids: [1],
    voltage_levels_kv: [13.8, 16.5, 18, 230],
    total_load_mw: 315,
    total_generation_mw: 248,
    buses: [
      {
        bus_id: 1,
        name: "Gen 1 (16.5 kV)",
        base_kv: 16.5,
        bus_type: "slack",
        voltage_magnitude: 1.04,
        load_mw: 0,
        load_mvar: 0,
        generation_mw: 0,
      },
      {
        bus_id: 5,
        name: "Load A (230 kV)",
        base_kv: 230,
        bus_type: "pq",
        voltage_magnitude: 1,
        load_mw: 125,
        load_mvar: 50,
        generation_mw: 0,
      },
    ],
  },
  import_hash: HASH,
  system_config: { base_mva: 100, buses: [], lines: [], transformers: [] },
};

const INVALID_PREVIEW = {
  valid: false,
  format: "etap-network-import/1",
  errors: [
    { where: "line 1", message: "Unknown field 'x'.", suggestion: "x_pu" },
    {
      where: "bus 2",
      message: "'base_kv' must be a plain number (its unit is part of its name), got '110 kV'.",
      suggestion: null,
    },
  ],
  warnings: [],
  summary: {},
  import_hash: null,
  system_config: null,
};

async function mockImportApi(
  page: Page,
  projects: unknown[] = [PROJECT],
): Promise<{ commits: unknown[] }> {
  const commits: unknown[] = [];
  await page.route("**/api/v1/projects/p1", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(PROJECT),
      });
      return;
    }
    await route.continue();
  });
  await page.route("**/api/v1/projects/?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ projects, total: projects.length, page: 1, page_size: 50 }),
    });
  });
  await page.route("**/api/v1/projects/p1/network/preview", async (route) => {
    const body = route.request().postDataJSON() as { format: string; content: string };
    expect(body.format === "json" || body.format === "csv").toBe(true);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(body.content.includes("BAD") ? INVALID_PREVIEW : VALID_PREVIEW),
    });
  });
  await page.route("**/api/v1/projects/p1/network/commit", async (route) => {
    commits.push(route.request().postDataJSON());
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        saved: true,
        project_id: "p1",
        import_hash: HASH,
        summary: VALID_PREVIEW.summary,
      }),
    });
  });
  return { commits };
}

test.beforeEach(async ({ page }) => {
  await mockAuthenticatedSession(page);
});

test("the example is previewed, approved and saved with the fingerprint of that preview", async ({
  page,
}) => {
  const { commits } = await mockImportApi(page);
  await page.goto("/advanced/projects/p1/import", { waitUntil: "networkidle" });
  await expect(page.getByTestId("network-import-project-name")).toHaveText("Plant A");

  await page.getByTestId("network-import-example-json").click();
  await expect(page.getByTestId("network-import-format")).toHaveValue("json");
  await expect(page.getByTestId("network-import-content")).toContainText("etap-network-import/1");

  await page.getByTestId("network-import-preview").click();
  await expect(page.getByTestId("network-import-summary")).toContainText("9");
  await expect(page.getByTestId("network-import-bus-table")).toContainText("Load A (230 kV)");
  await expect(page.getByTestId("network-import-hash")).toContainText(HASH);

  // nothing is saved without the visible approval
  await expect(page.getByTestId("network-import-save")).toBeDisabled();
  await page.getByTestId("network-import-approve").check();
  await page.getByTestId("network-import-save").click();
  await expect(page.getByTestId("network-import-save")).toContainText("Network saved");

  expect(commits).toHaveLength(1);
  const sent = commits[0] as {
    format: string;
    import_hash: string;
    approved: boolean;
    content: string;
  };
  expect(sent.format).toBe("json");
  expect(sent.import_hash).toBe(HASH);
  expect(sent.approved).toBe(true);
  expect(sent.content).toContain("etap-network-import/1");
});

test("an invalid file shows its located errors and cannot be approved", async ({ page }) => {
  const { commits } = await mockImportApi(page);
  await page.goto("/advanced/projects/p1/import", { waitUntil: "networkidle" });
  await page.getByTestId("network-import-example-json").click();
  await page.getByTestId("network-import-content").fill("BAD content");
  await page.getByTestId("network-import-preview").click();

  const errors = page.getByTestId("network-import-errors");
  await expect(errors).toContainText("line 1");
  await expect(errors).toContainText("Did you mean 'x_pu'?");
  await expect(errors).toContainText("110 kV");
  await expect(page.getByTestId("network-import-approve")).toBeDisabled();
  await expect(page.getByTestId("network-import-save")).toBeDisabled();
  expect(commits).toHaveLength(0);
});

test("the projects page offers the import and says whether a network exists", async ({ page }) => {
  await mockImportApi(page, [
    PROJECT,
    { ...PROJECT, id: "p2", name: "Plant B", system_config: { buses: [{}, {}] } },
  ]);
  await page.goto("/advanced/projects", { waitUntil: "networkidle" });
  await expect(page.getByTestId("project-network-p1")).toHaveText("No network yet");
  await expect(page.getByTestId("project-network-p2")).toHaveText("Network: 2 buses");
  await page.getByTestId("project-import-p2").click();
  await expect(page).toHaveURL(/\/advanced\/projects\/p2\/import$/);
});

test("the page answers in Arabic", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("i18nextLng", "ar");
    document.documentElement.setAttribute("lang", "ar");
  });
  await mockImportApi(page);
  await page.goto("/advanced/projects/p1/import", { waitUntil: "networkidle" });
  await expect(page.getByRole("heading", { name: "استيراد الشبكة" })).toBeVisible();
  await page.getByTestId("network-import-example-json").click();
  await page.getByTestId("network-import-preview").click();
  await expect(page.getByTestId("network-import-summary")).toBeVisible();
  await expect(page.getByTestId("network-import-save")).toBeDisabled();
  await expect(page.getByTestId("network-import-approve")).toBeEnabled();
});
