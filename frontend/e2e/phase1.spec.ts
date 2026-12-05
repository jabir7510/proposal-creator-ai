import { expect, test } from "@playwright/test";

import { login, PASSWORD, unique, users } from "./helpers";

test("login rejects a wrong password, then signs in to the requested page", async ({ page }) => {
  await page.goto("/leads");
  await expect(page).toHaveURL(/\/login$/); // protected route redirects
  await page.getByLabel("Email").fill(users.sales);
  await page.getByLabel("Password").fill("definitely-wrong-1");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Invalid email or password");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/leads$/); // returns to the page originally requested
  await expect(page.getByRole("heading", { name: "Leads" })).toBeVisible();
  await expect(page.getByText(/Demonstration system/)).toHaveCount(0);
});

test("sales creates, finds, edits a lead and manages contacts", async ({ page }) => {
  const company = unique("Gulf Mutual");
  await login(page, users.sales);
  await page.getByRole("link", { name: "Leads" }).click();
  await page.getByRole("link", { name: "New lead" }).click();

  await page.getByLabel("Company name").fill(company);
  await page.getByLabel("Website").fill("javascript:alert(1)");
  await page.getByLabel("Contact name").fill("Sara Ali");
  await page.getByLabel("Contact email").fill("sara@gulfmutual.example.com");
  await page.getByRole("button", { name: "Create lead" }).click();
  await expect(page.getByText(/must use http or https/)).toBeVisible(); // server 422 mapped to field

  await page.getByLabel("Website").fill("GulfMutual.example.com");
  await page.getByLabel("Consent to store and contact").selectOption("granted");
  await page.getByRole("button", { name: "Create lead" }).click();
  await expect(page.getByRole("heading", { name: company })).toBeVisible();
  await expect(page.getByText("https://gulfmutual.example.com/")).toBeVisible();
  await expect(page.getByText("sara@gulfmutual.example.com")).toBeVisible();

  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByLabel("Industry").fill("Takaful");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Takaful")).toBeVisible();

  await page.getByLabel("Change status").selectOption("qualified");
  await expect(page.locator(".page-head .badge")).toHaveText("Qualified");

  await page.getByLabel("Name").fill("Duplicate");
  await page.getByLabel("Email").fill("SARA@gulfmutual.example.com");
  await page.getByRole("button", { name: "Add contact" }).click();
  await expect(page.getByRole("alert")).toContainText("already exists");
  await page.getByLabel("Name").fill("Omar Haddad");
  await page.getByLabel("Email").fill("omar@gulfmutual.example.com");
  await page.getByRole("button", { name: "Add contact" }).click();
  await expect(page.getByText("omar@gulfmutual.example.com")).toBeVisible();

  await page.getByRole("link", { name: "← Leads" }).click();
  await page.getByPlaceholder("Search company…").fill(company.split(" ").at(-1)!);
  await expect(page.getByRole("row")).toHaveCount(2); // header + one match
  await page.getByLabel("Status").selectOption("closed_lost");
  await expect(page.getByText("No leads match these filters.")).toBeVisible();
});

test("a stale edit is refused and the user can reload", async ({ browser }) => {
  const a = await (await browser.newContext()).newPage();
  const b = await (await browser.newContext()).newPage();
  await login(a, users.sales);
  await login(b, users.admin);
  await a.goto("/leads/new");
  await a.getByLabel("Company name").fill(unique("Conflict Re"));
  await a.getByRole("button", { name: "Create lead" }).click();
  await expect(a.getByRole("button", { name: "Edit details" })).toBeVisible();
  const url = a.url();

  await b.goto(url);
  await a.getByRole("button", { name: "Edit details" }).click();
  await b.getByRole("button", { name: "Edit details" }).click();
  await b.getByLabel("Region").fill("Bahrain");
  await b.getByRole("button", { name: "Save changes" }).click();
  await expect(b.getByText("Bahrain")).toBeVisible();

  await a.getByLabel("Region").fill("Oman");
  await a.getByRole("button", { name: "Save changes" }).click();
  await expect(a.getByRole("alert")).toContainText("Someone else changed this lead");
  await a.getByRole("button", { name: "Reload latest" }).click();
  await a.getByRole("button", { name: "Save changes" }).isHidden();
});

test("reviewer is read-only and cannot reach admin pages", async ({ page }) => {
  await login(page, users.reviewer);
  await page.getByRole("link", { name: "Leads" }).click();
  await expect(page.getByRole("heading", { name: "Leads" })).toBeVisible();
  await expect(page.getByRole("link", { name: "New lead" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Users" })).toHaveCount(0);
  await page.goto("/admin/users");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await page.goto("/leads/00000000-0000-0000-0000-000000000000");
  await expect(page.getByRole("alert")).toContainText("Not found");
});

test("admin sees all users and cannot demote themselves", async ({ page }) => {
  await login(page, users.admin);
  await page.getByRole("link", { name: "Users" }).click();
  await expect(page.getByRole("row")).toHaveCount(6);
  await expect(page.getByLabel("Role for Demo Admin")).toBeDisabled();
  await page.getByLabel("Initial password").fill("short");
  await page.getByRole("button", { name: "Add user" }).click();
  await expect(page.getByText("At least 12 characters")).toBeVisible();
});

test("session survives reload in two tabs at once, then sign out", async ({ browser }) => {
  const context = await browser.newContext();
  const first = await context.newPage();
  await login(first, users.sales);
  const second = await context.newPage();
  // Both tabs restore the session at the same moment using the same refresh cookie.
  await Promise.all([first.reload(), second.goto("/leads")]);
  await expect(first.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(second.getByRole("heading", { name: "Leads" })).toBeVisible();
  await first.reload();
  await expect(first.getByRole("heading", { name: "Dashboard" })).toBeVisible();

  await first.getByRole("button", { name: "Sign out" }).click();
  await expect(first).toHaveURL(/\/login$/);
  await first.goto("/leads");
  await expect(first).toHaveURL(/\/login$/);
});

test("public chat intake creates a lead only with consent", async ({ page, browser }) => {
  const company = unique("Desert Brokers");
  await page.goto("/intake");
  await page.getByRole("button", { name: "Start" }).click();
  const answer = async (text: string) => {
    await page.getByLabel("Your answer").fill(text);
    await page.getByRole("button", { name: "Send" }).click();
  };
  await answer(company);
  await answer("Huda Saleh");
  await answer("not-an-email");
  await expect(page.getByText("is not a valid email address")).toBeVisible();
  await answer("huda@desertbrokers.example.com");
  for (const text of ["skip", "Broking", "UAE", "We need online policy renewals and reminders."]) {
    await answer(text);
  }
  await answer("yes");
  await expect(page.getByText(/Our team will review your enquiry/)).toBeVisible();
  await expect(page.getByLabel("Your answer")).toHaveCount(0);

  const sales = await (await browser.newContext()).newPage();
  await login(sales, users.sales);
  await sales.getByRole("link", { name: "Leads" }).click();
  await sales.getByPlaceholder("Search company…").fill(company);
  const row = sales.getByRole("row", { name: new RegExp(company) });
  await expect(row).toContainText("Chat");
  await expect(row).toContainText("Broking");
});

test("forgot password answers the same for any email and rejects a bad link", async ({ page }) => {
  await page.goto("/login");
  await page.getByRole("link", { name: "Forgot password?" }).click();
  await page.getByLabel("Email").fill(`nobody-${Date.now()}@example.com`);
  await page.getByRole("button", { name: "Send reset link" }).click();
  await expect(page.getByRole("status")).toContainText("If an account exists for that email");

  await page.goto("/reset-password");
  await expect(page.getByRole("heading", { name: "Link incomplete" })).toBeVisible();
  await page.goto(`/reset-password#token=${"x".repeat(43)}`);
  await page.getByLabel("New password", { exact: true }).fill("short");
  await page.getByLabel("Repeat new password").fill("other");
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(page.getByText("Use at least 12 characters")).toBeVisible();
  await page.getByLabel("New password", { exact: true }).fill("a-long-new-passphrase-1");
  await page.getByLabel("Repeat new password").fill("a-long-new-passphrase-1");
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(page.getByRole("alert")).toContainText("invalid or has expired");
});
