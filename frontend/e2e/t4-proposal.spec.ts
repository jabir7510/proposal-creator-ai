import { expect, test, type APIRequestContext } from "@playwright/test";

import { login, PASSWORD, unique, users } from "./helpers";

async function apiToken(request: APIRequestContext, email: string): Promise<string> {
  const r = await request.post("/api/v1/auth/login", { data: { email, password: PASSWORD } });
  expect(r.ok()).toBeTruthy();
  return ((await r.json()) as { access_token: string }).access_token;
}

async function createLead(request: APIRequestContext, token: string): Promise<string> {
  const r = await request.post("/api/v1/prospects", {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      company_name: unique("T4 Mutual (fictional)"),
      industry: "General insurance",
      problem_statement: "Slow product launches on a legacy policy system.",
    },
  });
  expect(r.status()).toBe(201);
  return ((await r.json()) as { id: string }).id;
}

test("sales creates, edits and renders a proposal; stale edits are refused", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000);
  const token = await apiToken(request, users.sales);
  const leadId = await createLead(request, token);
  await login(page, users.sales);
  await page.goto(`/leads/${leadId}/proposal`);
  await expect(page.getByText("No proposal yet.")).toBeVisible();

  await page.getByRole("button", { name: "Create proposal" }).click();
  await expect(page.getByTestId("revision-number")).toHaveText("1");
  await expect(
    page.getByText(/Demonstration proposal - subject to AInsurtech review/).first(),
  ).toBeVisible();
  const summary = page.getByRole("region", { name: "Executive summary" });
  await expect(summary.locator(".t4-basis").first()).toHaveText("assumption");
  await expect(page.getByText(/Estimate pending/)).toBeVisible();

  // Edit the executive summary: a new immutable revision.
  await page.getByRole("button", { name: "Edit Executive summary" }).click();
  await page
    .getByLabel("Executive summary item 1")
    .fill("Faster product launches on a modern core platform.");
  await page.getByLabel("Basis").first().selectOption("recommendation");
  await page.getByRole("button", { name: "Save as new revision" }).click();
  await expect(page.getByRole("status")).toHaveText(/Saved as revision 2/);
  await expect(page.getByTestId("revision-number")).toHaveText("2");
  await expect(summary).toContainText("Faster product launches");
  await expect(summary.locator(".t4-basis").first()).toHaveText("recommendation");

  // Render with live progress, then previews and downloads.
  await page.getByRole("button", { name: "Render slides" }).click();
  await expect(page.getByAltText("Slide 1")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("Rendering finished.")).toBeVisible();
  const pdf = page.getByRole("link", { name: "Download PDF" });
  await expect(pdf).toHaveAttribute("href", /X-Amz-Signature=/);
  await expect(page.getByRole("link", { name: "Download PPTX" })).toBeVisible();
  const previews = page.locator(".t4-previews img");
  expect(await previews.count()).toBeGreaterThanOrEqual(8);
  await expect(previews.first()).toHaveAttribute("loading", "lazy");

  const revisions = page.getByRole("region", { name: "Revisions" });
  await expect(revisions.locator("tbody tr")).toHaveCount(2);
  await revisions.getByRole("button", { name: "Show slides r1" }).click();
  await expect(page.getByText("No slides rendered for this revision yet.")).toBeVisible();

  // Someone else saves first: the page's version is now stale (412 -> reload message).
  const proposalId = new URL(page.url()).searchParams.get("proposal")!;
  const other = await request.patch(`/api/v1/proposals/${proposalId}/draft`, {
    headers: { Authorization: `Bearer ${token}`, "If-Match": 'W/"2"' },
    data: { next_steps: ["Book a scoping workshop"] },
  });
  expect(other.status()).toBe(200);
  await page.getByRole("button", { name: "Edit Risks" }).click();
  await page.getByLabel("Risks (one item per line)").fill("Data quality in legacy systems");
  await page.getByRole("button", { name: "Save as new revision" }).click();
  await expect(page.getByRole("alert")).toContainText("changed by someone else");
  await page.getByRole("button", { name: "Reload latest" }).click();
  await expect(page.getByTestId("revision-number")).toHaveText("3");
  await expect(page.getByText("Book a scoping workshop")).toBeVisible();
});

test("reviewer sees the proposal but no create, edit or render controls", async ({
  page,
  request,
}) => {
  const token = await apiToken(request, users.sales);
  const leadId = await createLead(request, token);
  const created = await request.post(`/api/v1/prospects/${leadId}/proposals`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {},
  });
  expect(created.status()).toBe(201);

  await login(page, users.reviewer);
  await page.goto(`/leads/${leadId}/proposal`);
  await expect(page.getByTestId("revision-number")).toHaveText("1");
  await expect(page.getByRole("region", { name: "Executive summary" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to approval" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Create proposal" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Edit / })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Render slides" })).toHaveCount(0);
});
