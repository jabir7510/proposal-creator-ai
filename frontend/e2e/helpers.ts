import { readFileSync } from "node:fs";

import { expect, type Page } from "@playwright/test";

const env = readFileSync(new URL("../../.env", import.meta.url), "utf8");
export const PASSWORD = /^DEMO_USER_PASSWORD=(.+)$/m.exec(env)?.[1] ?? "";

export const users = {
  admin: "admin@ainsurtech-demo.example.com",
  sales: "sales@ainsurtech-demo.example.com",
  approver: "approver@ainsurtech-demo.example.com",
  reviewer: "reviewer@ainsurtech-demo.example.com",
};

export async function login(page: Page, email: string, password = PASSWORD) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
}

export const unique = (prefix: string) => `${prefix} ${Date.now().toString(36)}`;
