import { readFileSync } from "node:fs";

import { type APIRequestContext, expect, type Page } from "@playwright/test";

import { resetRateLimits } from "./global-setup";

const env = readFileSync(new URL("../../.env", import.meta.url), "utf8");
export const PASSWORD = /^DEMO_USER_PASSWORD=(.+)$/m.exec(env)?.[1] ?? "";

export const users = {
  admin: "admin@ainsurtech-demo.example.com",
  sales: "sales@ainsurtech-demo.example.com",
  approver: "approver@ainsurtech-demo.example.com",
  reviewer: "reviewer@ainsurtech-demo.example.com",
};

async function submitLogin(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

/**
 * The full suite signs in more often than the per-IP login limit allows within its window. The
 * limiter itself is covered by backend tests, so here an exhausted limit resets only the `rl:*`
 * counters and retries once.
 */
export async function login(page: Page, email: string, password = PASSWORD) {
  await submitLogin(page, email, password);
  const dashboard = page.getByRole("heading", { name: "Dashboard" });
  const limited = page.getByText("Too many attempts");
  await expect(dashboard.or(limited)).toBeVisible();
  if (await limited.isVisible()) {
    resetRateLimits();
    await submitLogin(page, email, password);
  }
  await expect(dashboard).toBeVisible();
}

export const unique = (prefix: string) => `${prefix} ${Date.now().toString(36)}`;

/** Access token through the API, with the same single rate-limit reset and retry as `login`. */
export async function apiToken(request: APIRequestContext, email: string): Promise<string> {
  const post = () => request.post("/api/v1/auth/login", { data: { email, password: PASSWORD } });
  let response = await post();
  if (response.status() === 429) {
    resetRateLimits();
    response = await post();
  }
  expect(response.ok()).toBeTruthy();
  return ((await response.json()) as { access_token: string }).access_token;
}
