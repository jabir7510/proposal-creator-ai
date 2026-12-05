/**
 * Track T5: approval and approval-gated email. Needs the API, outbox relay and an `email` worker
 * running with EMAIL_SEND_ENABLED=true, plus Mailpit (localhost:18025). Proposals are seeded with
 * the backend helper because proposal rendering belongs to another track.
 */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";

import { type Browser, expect, type Page, test } from "@playwright/test";

import { login, unique, users } from "./helpers";

const MAILPIT = "http://localhost:18025/api/v1";
const RECIPIENT = "claims.lead@example.com"; // fictional

interface Seeded {
  proposal_id: string;
  pdf_sha256: string;
}

function backend(...args: string[]): Seeded {
  const out = execFileSync("uv", ["run", "python", "-m", "tests.approval_support", ...args], {
    cwd: "../backend",
    encoding: "utf8",
  });
  return JSON.parse(out.trim().split("\n").at(-1) ?? "{}") as Seeded;
}

async function signedIn(browser: Browser, email: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await login(page, email);
  return page;
}

async function draftAndSubmit(page: Page, proposalId: string, subject: string) {
  await page.goto(`/proposals/${proposalId}/approval`);
  await expect(page.getByRole("heading", { name: "Approval and sending" })).toBeVisible();
  await page.getByLabel("Recipient").fill(RECIPIENT);
  await page.getByLabel("Subject").fill(subject);
  await page.getByRole("button", { name: "Save email draft" }).click();
  await expect(page.getByRole("button", { name: "Submit for approval" })).toBeEnabled();
  await page.getByRole("button", { name: "Submit for approval" }).click();
  await expect(page.getByTestId("bound-subject")).toHaveText(subject);
}

test("sales submits, approver approves, the exact PDF reaches Mailpit", async ({ browser }) => {
  const seeded = backend("seed", "--title", unique("T5 Proposal"));
  const subject = unique("T5 e2e proposal");
  const sales = await signedIn(browser, users.sales);

  // A header-injection attempt is refused in the form.
  await sales.goto(`/proposals/${seeded.proposal_id}/approval`);
  await sales.getByLabel("Recipient").fill(`${RECIPIENT}\nBcc: victim@example.com`);
  await sales.getByRole("button", { name: "Save email draft" }).click();
  await expect(sales.getByText("Enter one valid email address")).toBeVisible();

  await draftAndSubmit(sales, seeded.proposal_id, subject);
  await expect(sales.getByTestId("pdf-sha256")).toHaveText(seeded.pdf_sha256);
  await expect(sales.getByAltText("Page 1 preview")).toBeVisible();
  // The submitter cannot approve.
  await expect(sales.getByRole("button", { name: "Approve" })).toHaveCount(0);

  const approver = await signedIn(browser, users.approver);
  await approver.goto(`/proposals/${seeded.proposal_id}/approval`);
  await approver.getByLabel("Comment (optional)").fill("Checked recipient and PDF");
  await approver.getByRole("button", { name: "Approve" }).click();
  await expect(approver.getByRole("button", { name: "Send email" })).toBeVisible();

  await approver.getByRole("button", { name: "Send email" }).click();
  const dialog = approver.getByRole("dialog");
  await expect(dialog.getByTestId("confirm-recipient")).toHaveText(RECIPIENT);
  await expect(dialog.getByTestId("confirm-subject")).toHaveText(subject);
  await dialog.getByRole("button", { name: "Confirm send" }).click();
  await expect(approver.getByTestId("delivery-status")).toContainText("Sent", { timeout: 20_000 });
  await expect(approver.getByRole("table").first()).toContainText("Checked recipient and PDF");

  const query = { query: `subject:"${subject}"` };
  try {
    const found = (await (
      await approver.request.get(`${MAILPIT}/search`, { params: query })
    ).json()) as {
      messages: { ID: string }[];
    };
    expect(found.messages).toHaveLength(1);
    const id = found.messages[0].ID;
    const message = (await (await approver.request.get(`${MAILPIT}/message/${id}`)).json()) as {
      To: { Address: string }[];
      Attachments: { PartID: string }[];
    };
    expect(message.To.map((t) => t.Address)).toEqual([RECIPIENT]);
    const part = await approver.request.get(
      `${MAILPIT}/message/${id}/part/${message.Attachments[0].PartID}`,
    );
    expect(
      createHash("sha256")
        .update(await part.body())
        .digest("hex"),
    ).toBe(seeded.pdf_sha256);
  } finally {
    await approver.request.delete(`${MAILPIT}/search`, { params: query });
  }
});

test("an edit after approval blocks sending", async ({ browser }) => {
  const seeded = backend("seed", "--title", unique("T5 Edited"));
  const subject = unique("T5 e2e edited");
  const sales = await signedIn(browser, users.sales);
  await draftAndSubmit(sales, seeded.proposal_id, subject);

  const approver = await signedIn(browser, users.approver);
  await approver.goto(`/proposals/${seeded.proposal_id}/approval`);
  await approver.getByRole("button", { name: "Approve" }).click();
  await expect(approver.getByRole("button", { name: "Send email" })).toBeVisible();

  // Someone edits the proposal: a new revision invalidates the approval. The approver's page is
  // now stale and still offers "Send"; the server must refuse.
  backend("revise", "--proposal-id", seeded.proposal_id);
  await approver.getByRole("button", { name: "Send email" }).click();
  await approver.getByRole("dialog").getByRole("button", { name: "Confirm send" }).click();
  await expect(approver.getByRole("alert")).toContainText("proposal_not_approved");

  await approver.reload();
  await expect(approver.getByRole("button", { name: "Send email" })).toHaveCount(0);
  await expect(approver.getByRole("table").first()).toContainText("Invalidated");
  await expect(approver.getByText("Nothing is submitted for the current revision.")).toBeVisible();
});
