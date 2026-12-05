import { execFileSync } from "node:child_process";

import { expect, test } from "@playwright/test";

import { apiToken, login, unique, users } from "./helpers";

/**
 * T2: capability catalogue review and the AI analysis tab. Runs against the fake AI provider, so
 * results prove pipeline behaviour, not model quality. Serial: later tests reuse the lead.
 */
test.describe.configure({ mode: "serial" });

let leadId = "";

test("admin filters drafts and approves one capability", async ({ page, request }) => {
  // The demo seed approves the public catalogue, so create this test's own draft first.
  const token = await apiToken(request, users.admin);
  const name = unique("E2E capability");
  const created = await request.post("/api/v1/admin/capabilities", {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      key: `e2e-${Date.now().toString(36)}`,
      name,
      kind: "service",
      category: "Test",
      summary: "Draft created by the browser test.",
      source_urls: ["https://ainsurtek.com/"],
    },
  });
  expect(created.status()).toBe(201);

  await login(page, users.admin);
  await page.goto("/admin/capabilities");
  await expect(page.getByRole("heading", { name: "Capability catalogue" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Import public catalogue" })).toBeVisible();

  await page.getByLabel("Status").selectOption("draft");
  const approve = page.getByRole("button", { name: `Approve ${name}`, exact: true });
  await expect(approve).toBeVisible();
  const row = () =>
    page.getByRole("row").filter({ has: page.getByRole("rowheader", { name, exact: true }) });

  await approve.click();
  await expect(row()).toHaveCount(0); // left the draft list after the server confirmed it

  await page.getByLabel("Status").selectOption("approved");
  await expect(page.getByRole("button", { name: /^Approve / })).toHaveCount(0);
  for (let i = 0; i < 5 && (await row().count()) === 0; i += 1) {
    const more = page.getByRole("button", { name: "Load more" });
    if (!(await more.isVisible())) break;
    await more.click();
  }
  await expect(row().locator(".badge")).toHaveText("Approved");
});

test("sales runs the analysis, opens a citation and accepts a requirement", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  const token = await apiToken(request, users.sales);
  const auth = { Authorization: `Bearer ${token}` };
  const created = await request.post("/api/v1/prospects", {
    headers: auth,
    data: {
      company_name: unique("Gulf Mutual T2"),
      consent_status: "granted",
      problem_statement: "Claims handling is slow and manual; IFRS 17 reporting takes weeks.",
    },
  });
  expect(created.status()).toBe(201);
  leadId = ((await created.json()) as { id: string }).id;

  // Stand-in for uploads: index the synthetic Gulf Mutual documents for this lead.
  const out = execFileSync(
    "uv",
    [
      "run",
      "python",
      "../scripts/index_demo_document.py",
      "--prospect-id",
      leadId,
      "--sample",
      "gulf-mutual",
    ],
    { cwd: "../backend", env: { ...process.env, PYTHONPATH: "." }, encoding: "utf8" },
  );
  const jobIds = out.split(/\s+/).filter((l) => /^[0-9a-f-]{36}$/.test(l));
  expect(jobIds.length).toBeGreaterThan(0);
  for (const jobId of jobIds) {
    await expect
      .poll(
        async () => {
          const r = await request.get(`/api/v1/jobs/${jobId}`, { headers: auth });
          return ((await r.json()) as { status: string }).status;
        },
        { timeout: 60_000, intervals: [500, 1000, 2000] },
      )
      .toBe("succeeded");
  }

  await login(page, users.sales);
  await page.goto(`/leads/${leadId}/analysis`);
  await expect(page.getByText("This lead has not been analysed yet.")).toBeVisible();
  await page.getByRole("button", { name: "Run analysis" }).click();
  // The run is queued first, so live progress always shows before the results.
  await expect(page.getByRole("progressbar", { name: "Analysis progress" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Analysis running…" })).toBeDisabled();

  await expect(page.getByRole("note")).toHaveText(
    "Results from the offline fake AI provider prove pipeline behaviour, not model quality.",
    { timeout: 60_000 },
  );
  await expect(page.getByRole("heading", { name: "Prospect profile" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Capability fit matrix" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Assumptions" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Open questions" })).toBeVisible();
  const register = page.locator(".req-table");
  const req1 = register
    .getByRole("row")
    .filter({ has: page.getByRole("rowheader", { name: "REQ-001" }) });
  await expect(req1).toBeVisible();

  // Citation chip opens the evidence dialog with the quote as text.
  await req1
    .getByRole("button", { name: /^Evidence: / })
    .first()
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("heading", { name: /^Evidence: / })).toBeVisible();
  await expect(dialog.locator(".evidence-quote")).not.toBeEmpty();
  await expect(dialog.getByText("Prospect material")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(dialog).toBeHidden();

  await req1.getByRole("button", { name: "Accept REQ-001" }).click();
  await expect(req1.locator(".badge-req-accepted")).toHaveText("Accepted");
  await expect(req1.getByRole("button", { name: "Accept REQ-001" })).toBeDisabled();
});

test("reviewer sees the catalogue and analysis read-only", async ({ page }) => {
  expect(leadId).not.toBe("");
  await login(page, users.reviewer);
  await page.goto("/admin/capabilities");
  await expect(page.getByRole("heading", { name: "Capability catalogue" })).toBeVisible();
  await expect(page.getByText(/Read-only view/)).toBeVisible();
  await expect(page.getByRole("row").nth(1)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Approve/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Import public catalogue" })).toHaveCount(0);

  await page.goto(`/leads/${leadId}/analysis`);
  await expect(page.getByRole("heading", { name: "Requirements register" })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: "REQ-001" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Run analysis/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Accept / })).toHaveCount(0);
});
