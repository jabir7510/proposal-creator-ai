import { fileURLToPath } from "node:url";

import { expect, type Page, test } from "@playwright/test";

import { login, unique, users } from "./helpers";

const demo = (name: string) => fileURLToPath(new URL(`../../assets/demo/${name}`, import.meta.url));
const STORAGE = process.env.E2E_STORAGE_ORIGIN ?? "http://localhost:13900";

/**
 * The browser PUTs straight to object storage, whose CORS rule allows only the main frontend
 * origin (http://localhost:5173). When this suite runs against another dev port (a parallel
 * worktree), the browser's CORS check is switched off for this file only; the request, its
 * signature and the bytes are unchanged.
 */
const baseUrl = process.env.E2E_BASE_URL ?? "http://localhost:5173";
if (!baseUrl.includes(":5173")) {
  test.use({ launchOptions: { args: ["--disable-web-security"] } });
}

async function newLead(page: Page, website: string): Promise<string> {
  await page.goto("/leads/new");
  await page.getByLabel("Company name").fill(unique("Northwind Mutual"));
  await page.getByLabel("Website").fill(website);
  await page.getByRole("button", { name: "Create lead" }).click();
  await expect(page.getByRole("button", { name: "Edit details" })).toBeVisible();
  return page.url();
}

function row(page: Page, filename: string) {
  return page.getByTestId("document-row").filter({ hasText: filename });
}

test("uploads are validated and extracted; unsafe files and private crawl targets fail safely", async ({
  page,
  browser,
}) => {
  test.setTimeout(90_000);
  await login(page, users.sales);
  // localtest.me resolves to a loopback address: the crawler must refuse it.
  const leadUrl = await newLead(page, "localtest.me");
  await page.getByRole("link", { name: "Documents" }).click();
  await expect(page.getByRole("heading", { name: "Documents and website" })).toBeVisible();
  await expect(page.getByText("No documents yet.")).toBeVisible();

  // Client-side check: unsupported type is refused before anything is uploaded.
  await page.getByLabel("Choose files to upload").setInputFiles({
    name: "tool.exe",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("MZ"),
  });
  await expect(page.getByRole("alert").filter({ hasText: "not supported" })).toBeVisible();

  await page
    .getByLabel("Choose files to upload")
    .setInputFiles([demo("northwind_mutual_rfp.pdf"), demo("northwind_mutual_requirements.xlsx")]);
  await expect(row(page, "northwind_mutual_rfp.pdf").getByText("Extracted")).toBeVisible({
    timeout: 30_000,
  });
  await expect(row(page, "northwind_mutual_requirements.xlsx").getByText("Extracted")).toBeVisible({
    timeout: 30_000,
  });
  // Hidden sheet/rows in the workbook are reported, not silently merged.
  await expect(row(page, "northwind_mutual_requirements.xlsx")).toContainText("warnings");

  // An executable renamed to .pdf passes the extension check but fails the signature check.
  await page
    .getByLabel("Choose files to upload")
    .setInputFiles(demo("rejected_executable_renamed.pdf"));
  const bad = row(page, "rejected_executable_renamed.pdf");
  await expect(bad.getByText("Rejected", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(bad).toContainText("The file content does not match its extension.");

  // Crawl of a private target: the job fails with a safe, persisted message.
  await page.getByRole("button", { name: "Crawl website" }).click();
  await expect(page.getByTestId("crawl-status")).toContainText("failed", { timeout: 30_000 });
  await expect(page.getByTestId("crawl-status")).toContainText(
    "private or reserved network and was not crawled",
  );

  // Delete with confirmation.
  await bad.getByRole("button", { name: /^Delete/ }).click();
  await bad.getByRole("button", { name: "Confirm delete" }).click();
  await expect(bad).toHaveCount(0);

  // Reviewers get a read-only view of the same lead.
  const reviewer = await (await browser.newContext()).newPage();
  await login(reviewer, users.reviewer);
  await reviewer.goto(`${leadUrl}/documents`);
  await expect(reviewer.getByTestId("read-only-note")).toBeVisible();
  await expect(row(reviewer, "northwind_mutual_rfp.pdf")).toBeVisible();
  await expect(reviewer.getByLabel("Choose files to upload")).toHaveCount(0);
  await expect(reviewer.getByRole("button", { name: /^Delete/ })).toHaveCount(0);
  await expect(reviewer.getByRole("button", { name: "Crawl website" })).toHaveCount(0);
});

test("an upload can be cancelled", async ({ page }) => {
  await login(page, users.sales);
  // Hold the storage PUT so the cancel button is reachable, then let the abort win.
  await page.route(`${STORAGE}/**`, () => undefined);
  await newLead(page, "example.com");
  await page.getByRole("link", { name: "Documents" }).click();
  await page
    .getByLabel("Choose files to upload")
    .setInputFiles(demo("prompt_injection_briefing.txt"));
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Cancelled")).toBeVisible();
  // The never-completed upload stays "Waiting for upload" and is never processed.
  await expect(
    row(page, "prompt_injection_briefing.txt").getByText("Waiting for upload"),
  ).toBeVisible();
});
