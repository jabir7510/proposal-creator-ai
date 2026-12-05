import type { Claim, EvidenceRef } from "./api";

export const CLAIM_SECTIONS = [
  ["executive_summary", "Executive summary"],
  ["understanding", "Our understanding"],
  ["pain_points", "Key pain points"],
  ["objectives", "Objectives"],
  ["solution_overview", "Proposed solution"],
] as const;

export const LIST_SECTIONS = [
  ["success_metrics", "Success measures"],
  ["architecture_components", "Architecture components"],
  ["integrations", "Integrations"],
  ["in_scope", "In scope"],
  ["out_of_scope", "Out of scope"],
  ["deliverables", "Deliverables"],
  ["risks", "Risks"],
  ["assumptions", "Assumptions"],
  ["dependencies", "Dependencies"],
  ["open_questions", "Open questions"],
  ["next_steps", "Next steps"],
] as const;

export type ClaimSection = (typeof CLAIM_SECTIONS)[number][0];
export type ListSection = (typeof LIST_SECTIONS)[number][0];

export interface Citations {
  numbers: Map<string, number>;
  labels: { number: number; label: string }[];
}

/**
 * Numbers evidence sources exactly as the slide renderer does: proposal references first, in
 * order, then any other source in order of first use by the claim sections.
 */
export function numberCitations(
  references: EvidenceRef[],
  sections: Record<ClaimSection, Claim[]>,
): Citations {
  const numbers = new Map<string, number>();
  const labels: { number: number; label: string }[] = [];
  const add = (ref: EvidenceRef) => {
    if (numbers.has(ref.evidence_id)) return;
    const n = numbers.size + 1;
    numbers.set(ref.evidence_id, n);
    labels.push({ number: n, label: ref.label });
  };
  references.forEach(add);
  for (const [key] of CLAIM_SECTIONS) sections[key].forEach((c) => (c.evidence ?? []).forEach(add));
  return { numbers, labels };
}

/** "[1][3]" for the claim's sources, in citation order without duplicates. */
export function citationLabel(claim: Claim, citations: Citations): string {
  const seen = [
    ...new Set((claim.evidence ?? []).map((e) => citations.numbers.get(e.evidence_id))),
  ].filter((n): n is number => n !== undefined);
  return seen.map((n) => `[${n}]`).join("");
}
