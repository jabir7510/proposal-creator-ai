import { expect, test, type APIRequestContext } from "@playwright/test";

import { login, PASSWORD, unique, users } from "./helpers";

const API = "/api/v1";
// API calls use a second sales user so the UI user's login rate limit is not consumed twice.
const SALES2 = "sales2@ainsurtech-demo.example.com";

async function token(request: APIRequestContext, email: string): Promise<Record<string, string>> {
  const r = await request.post(`${API}/auth/login`, { data: { email, password: PASSWORD } });
  expect(r.ok()).toBeTruthy();
  return { Authorization: `Bearer ${(await r.json()).access_token}` };
}

interface Card {
  id: string;
  status: string;
  version: number;
  is_sample: boolean;
  created_at: string;
}

/** Makes sure exactly one approved rate card exists (new version of the latest card). */
async function ensureApproved(request: APIRequestContext, admin: Record<string, string>) {
  const list = await request.get(`${API}/admin/rate-cards?limit=100`, { headers: admin });
  const cards = (await list.json()).items as Card[];
  if (cards.some((c) => c.status === "approved")) return;
  const source = cards.find((c) => c.is_sample) ?? cards[0];
  const copy = await request.post(`${API}/admin/rate-cards/${source.id}/new-version`, {
    headers: admin,
  });
  const draft = (await copy.json()) as Card;
  const ok = await request.post(`${API}/admin/rate-cards/${draft.id}/approve`, {
    headers: { ...admin, "If-Match": `W/"${draft.version}"` },
  });
  expect(ok.ok()).toBeTruthy();
}

test("draft, edit, conflict and pending estimate", async ({ page, request }) => {
  const admin = await token(request, users.admin);
  const sales = await token(request, SALES2);
  await ensureApproved(request, admin);
  const lead = await request.post(`${API}/prospects`, {
    headers: sales,
    data: { company_name: unique("Estimate Mutual") },
  });
  const { id } = await lead.json();

  try {
    await login(page, users.sales);
    await page.goto(`/leads/${id}/estimate`);
    await page.getByRole("button", { name: "Draft estimate" }).click();
    await expect(page.getByRole("heading", { name: /Estimate v1/ })).toBeVisible({
      timeout: 20_000,
    });
    const baseTotal = page
      .getByRole("region", { name: "base scenario" })
      .locator(".scenario-total");
    const before = await baseTotal.textContent();
    expect(before).toMatch(/\$/);

    // Edit a task: autosave on blur, totals recalculate.
    await page.getByLabel("Likely hours for CORE-1").fill("100");
    await page.getByLabel("Likely hours for CORE-1").press("Tab");
    await expect(baseTotal).not.toHaveText(before ?? "");
    await expect(page.getByText("All changes saved")).toBeVisible();

    // Someone else edits the same estimate: the page's version is now stale.
    const current = await (
      await request.get(`${API}/prospects/${id}/estimates/current`, { headers: sales })
    ).json();
    const task = current.tasks.find((t: { code: string }) => t.code === "DIS-1");
    const other = await request.patch(
      `${API}/prospects/${id}/estimates/${current.id}/tasks/${task.id}`,
      {
        headers: { ...sales, "If-Match": `W/"${current.version}"` },
        data: { name: "Workshops (edited elsewhere)" },
      },
    );
    expect(other.ok()).toBeTruthy();
    await page.getByLabel("Likely hours for DIS-1").fill("33");
    await page.getByLabel("Likely hours for DIS-1").press("Tab");
    await expect(page.getByText(/changed by someone else/)).toBeVisible();
    await page.getByRole("button", { name: "Reload" }).click();
    await expect(page.getByLabel("Name for DIS-1")).toHaveValue("Workshops (edited elsewhere)");

    // Retire the approved rate card, then recalculate: price becomes pending.
    const cards = (
      await (
        await request.get(`${API}/admin/rate-cards?status=approved`, { headers: admin })
      ).json()
    ).items as Card[];
    const retired = await request.post(`${API}/admin/rate-cards/${cards[0].id}/retire`, {
      headers: { ...admin, "If-Match": `W/"${cards[0].version}"` },
    });
    expect(retired.ok()).toBeTruthy();
    await page.getByRole("button", { name: "Recalculate" }).click();
    await expect(page.getByRole("heading", { name: /Estimate v2/ })).toBeVisible();
    await expect(page.locator(".pending-banner")).toContainText("Commercial estimate pending");
    await expect(baseTotal).toHaveText("—");
  } finally {
    await ensureApproved(request, admin);
  }
});

test("admin edits a draft rate card", async ({ page }) => {
  await login(page, users.admin);
  await page.goto("/admin/rate-cards");
  await expect(page.getByText("approved", { exact: true }).first()).toBeVisible();
  const name = unique("E2E card");
  await page.getByLabel("New rate card name").fill(name);
  await page.getByRole("button", { name: "New draft" }).click();
  await expect(page.getByRole("heading", { name: `${name} v1` })).toBeVisible();
  await page.getByRole("button", { name: "Add line" }).click();
  await page.getByLabel("Rate of line 1").fill("abc");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("alert")).toBeVisible(); // 422 from the API
  await page.getByLabel("Rate of line 1").fill("101.50");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByLabel("Rate of line 1")).toHaveValue("101.50");
  await page.getByRole("button", { name: "Delete draft" }).click();
  await expect(page.getByRole("heading", { name: `${name} v1` })).toHaveCount(0);
});
