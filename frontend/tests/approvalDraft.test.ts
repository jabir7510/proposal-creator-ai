import { describe, expect, it } from "vitest";

import { draftSchema } from "../src/features/approval/EmailDraftForm";

const good = {
  recipient_email: "claims.lead@example.com",
  subject: "Proposal",
  body: "Hello\nWorld",
};

describe("email draft schema", () => {
  it("accepts a plain draft with a multi-line body", () => {
    expect(draftSchema.safeParse(good).success).toBe(true);
  });

  it.each([
    ["subject", "Proposal\r\nBcc: victim@example.com"],
    ["subject", "Proposal\u2028Bcc: victim@example.com"],
    ["recipient_email", "a@example.com\nBcc: victim@example.com"],
    ["recipient_email", "not-an-email"],
    ["subject", ""],
    ["subject", "x".repeat(201)],
    ["body", "   "],
  ])("rejects %s = %j", (field, value) => {
    const result = draftSchema.safeParse({ ...good, [field]: value });
    expect(result.success).toBe(false);
  });
});
