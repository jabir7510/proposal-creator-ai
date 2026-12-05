import { describe, expect, it } from "vitest";

import type { Claim } from "../src/features/proposal/api";
import { citationLabel, numberCitations } from "../src/features/proposal/citations";

const ref = (n: number) => ({ evidence_id: `id-${n}`, label: `RFP.pdf p.${n}` });
const claim = (refs: number[]): Claim => ({
  text: "x",
  basis: refs.length ? "evidence" : "assumption",
  evidence: refs.map(ref),
});
const empty = {
  executive_summary: [] as Claim[],
  understanding: [] as Claim[],
  pain_points: [] as Claim[],
  objectives: [] as Claim[],
  solution_overview: [] as Claim[],
};

describe("numberCitations", () => {
  it("numbers references first, then sources first used by claims, without duplicates", () => {
    const sections = {
      ...empty,
      executive_summary: [claim([9, 2])],
      understanding: [claim([2, 7]), claim([])],
    };
    const c = numberCitations([ref(2), ref(5)], sections);
    expect(c.labels.map((l) => l.label)).toEqual([
      "RFP.pdf p.2",
      "RFP.pdf p.5",
      "RFP.pdf p.9",
      "RFP.pdf p.7",
    ]);
    expect(citationLabel(sections.executive_summary[0]!, c)).toBe("[3][1]");
    expect(citationLabel(claim([2, 2]), c)).toBe("[1]");
    expect(citationLabel(claim([]), c)).toBe("");
  });
});
