import { describe, expect, it } from "vitest";

import { completedThrough, GUIDE, guideKeyFor, WORKFLOW } from "../src/features/guide/content";

describe("guideKeyFor", () => {
  it.each([
    ["/", "dashboard"],
    ["/leads", "leads"],
    ["/leads/", "leads"],
    ["/leads/new", "new-lead"],
    ["/leads/abc", "overview"],
    ["/leads/abc/documents", "documents"],
    ["/leads/abc/analysis", "analysis"],
    ["/leads/abc/estimate", "estimate"],
    ["/leads/abc/proposal", "proposal"],
    ["/leads/abc/unknown", "overview"],
    ["/proposals/p1/approval", "approval"],
    ["/admin/rate-cards", "rate-cards"],
    ["/guide", "guide"],
    ["/nowhere", null],
  ])("%s -> %s", (path, key) => {
    expect(guideKeyFor(path)).toBe(key);
  });
});

describe("completedThrough", () => {
  it("advances with the lead status and treats unknown statuses as not started", () => {
    expect(completedThrough("new")).toBe(0);
    expect(completedThrough("analysis_ready")).toBe(2);
    expect(completedThrough("proposal_sent")).toBe(WORKFLOW.length - 1);
    expect(completedThrough("something_else")).toBe(0);
  });
});

it("has guidance for every workflow step", () => {
  for (const step of WORKFLOW) expect(GUIDE[step.key].steps.length).toBeGreaterThan(0);
});
