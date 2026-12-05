/**
 * In-app guidance: one entry per screen. The "i" button shows the entry for the current route;
 * the Guide page shows them all in workflow order. Plain data, no fetching.
 */

export type GuideKey =
  | "dashboard"
  | "leads"
  | "new-lead"
  | "overview"
  | "documents"
  | "analysis"
  | "estimate"
  | "proposal"
  | "approval"
  | "capabilities"
  | "rate-cards"
  | "users"
  | "guide";

export interface GuideEntry {
  title: string;
  purpose: string;
  steps: string[];
  who: string;
  safety?: string;
  next?: string;
}

export const GUIDE: Record<GuideKey, GuideEntry> = {
  dashboard: {
    title: "Dashboard",
    purpose: "See the pipeline at a glance: how many leads are in each stage and the latest leads.",
    steps: ["Open a recent lead to continue its work.", "Use Leads to search or create a lead."],
    who: "Everyone in the workspace.",
    next: "Leads → New lead to start a proposal.",
  },
  leads: {
    title: "Leads",
    purpose: "All prospects of this workspace. Each lead walks through the proposal workflow.",
    steps: [
      "Search by company name; filter by status.",
      "Open a lead to see its documents, analysis, estimate and proposal.",
      "Create a lead with New lead.",
    ],
    who: "Super Admin and custom roles with lead permissions.",
    next: "Open a lead, then go to its Documents tab.",
  },
  "new-lead": {
    title: "New lead",
    purpose: "Capture the prospect: company, website, industry, region and the problem to solve.",
    steps: [
      "Enter the company name (required) and the website if you want it crawled.",
      "Describe the problem in a sentence or two; it guides the analysis.",
      "Add a primary contact if you have one. Leads from the public chat arrive here with consent recorded.",
    ],
    who: "Super Admin and custom roles with lead write permission.",
    next: "Upload the prospect's documents.",
  },
  overview: {
    title: "Lead overview",
    purpose: "Lead details, status and contacts. The steps above show where this lead is.",
    steps: [
      "Edit details or contacts. If someone else saved first you will be asked to reload (no silent overwrite).",
      "Move status manually only for qualification or closing; the workflow advances it otherwise.",
    ],
    who: "Super Admin and custom roles with lead permissions.",
    next: "Documents: upload files and crawl the website.",
  },
  documents: {
    title: "Step 1 · Documents and website",
    purpose:
      "Collect the prospect's material. Files go straight to storage, are validated, then text is extracted with page, sheet and slide positions for citations.",
    steps: [
      "Upload PDF, DOCX, XLSX, PPTX, CSV or TXT (up to 25 MB each).",
      "Wait for Extracted. Rejected files show the reason (for example a renamed executable).",
      "Optionally Crawl website: same site only, robots.txt respected, private addresses refused.",
    ],
    who: "Super Admin and custom roles with document write permission.",
    safety:
      "Files and web pages are untrusted data. Macros, encrypted files, zip bombs and spoofed types are rejected. Text that tries to instruct the AI is treated as data.",
    next: "Analysis, once at least one document is Extracted.",
  },
  analysis: {
    title: "Step 2 · Analysis",
    purpose:
      "The AI reads the prospect's documents and the approved AInsurtech catalogue (kept separate) and produces a profile, a requirement register, a capability fit and a solution outline.",
    steps: [
      "Click Run analysis and follow the live stages.",
      "Check each requirement and its citation chip (opens the exact source).",
      "Accept, edit or reject requirements. Inferred ones are marked and need confirmation.",
      "Read the capability fit: rows without official evidence say Requires confirmation.",
    ],
    who: "Super Admin and custom roles with analysis permission.",
    safety:
      "Every claim needs evidence or is labelled an assumption. The AI never sets prices, dates or recipients.",
    next: "Estimate.",
  },
  estimate: {
    title: "Step 3 · Estimate",
    purpose:
      "A work breakdown (tasks, roles, effort) is drafted from the requirements; deterministic code calculates effort, schedule and price from the approved rate card.",
    steps: [
      "Click Draft estimate.",
      "Edit task hours, roles or dependencies; totals recalculate on save.",
      "Add third-party costs or a discount if needed.",
      "No approved rate card? The estimate shows Commercial estimate pending, with no prices.",
    ],
    who: "Super Admin and custom roles with estimate edit permission.",
    safety:
      "Money is exact decimal arithmetic. The same inputs always give the same totals. AI never sets rates.",
    next: "Proposal.",
  },
  proposal: {
    title: "Step 4 · Proposal",
    purpose:
      "The proposal is assembled from the analysis and the estimate, then rendered to a branded PowerPoint and PDF with page previews.",
    steps: [
      "Create proposal, then Render slides and check the previews.",
      "Edit wording where needed. Each edit creates a new revision; older revisions never change.",
      "Download the PPTX or PDF, then Go to approval.",
    ],
    who: "Super Admin and custom roles with proposal edit permission.",
    safety:
      "Rendering never calls AI. Editing after approval cancels that approval. Every slide carries the review label until AInsurtech approves it.",
    next: "Approval and sending.",
  },
  approval: {
    title: "Step 5 · Approval and sending",
    purpose:
      "A second person approves the exact revision, PDF, recipient, subject and message. Only then can it be sent.",
    steps: [
      "Write the email and Submit for approval.",
      "Check the binding and the PDF, then Approve or Reject.",
      "Send email and confirm the exact recipient and subject.",
      "If the outcome is ever unknown, record what you checked; it is never resent automatically.",
    ],
    who: "Super Admin can perform all steps; custom roles follow their assigned submit, approve and send permissions.",
    safety:
      "Nothing is sent without the Send click. Any edit after approval blocks sending. Delivery uses the configured mail server only.",
    next: "The lead moves to Proposal sent.",
  },
  capabilities: {
    title: "Capability catalogue",
    purpose:
      "AInsurtech's own products and services, taken from official public sources. Only approved records are used in analysis.",
    steps: [
      "Filter by status. Draft records are not used yet.",
      "Admins review each record against its source and approve or reject it.",
      "Add verified features, integrations and exclusions so capability fit can match them.",
    ],
    who: "Everyone can read; admins manage.",
    safety: "Never add features the official sources do not support.",
  },
  "rate-cards": {
    title: "Rate cards",
    purpose:
      "Hourly rates per role and seniority. Estimates are priced only from an approved card.",
    steps: [
      "Edit a draft card's lines, then approve it.",
      "Create a new version to change rates; approved cards are not edited in place.",
      "Retire a card to stop pricing with it.",
    ],
    who: "Admins.",
  },
  users: {
    title: "Users & roles",
    purpose: "Manage custom roles and workspace members.",
    steps: [
      "Create custom roles with the exact permissions needed, or assign Super Admin for full access.",
      "Add users and assign them Super Admin or a custom role.",
      "Change roles as responsibilities change. You cannot remove your own Super Admin role.",
    ],
    who: "Super Admin (or custom roles with user management permission).",
    safety: "Custom roles still require a second person to approve proposals when configured.",
  },
  guide: {
    title: "How the workflow works",
    purpose: "The end-to-end proposal workflow, who does what, and the safeguards at each step.",
    steps: ["Use the i button on any screen for help with that screen."],
    who: "Everyone.",
  },
};

/** The lead workflow, in order. `tab` is the route under /leads/:id ("" = overview). */
export const WORKFLOW = [
  { key: "overview", label: "Lead", tab: "" },
  { key: "documents", label: "Documents", tab: "documents" },
  { key: "analysis", label: "Analysis", tab: "analysis" },
  { key: "estimate", label: "Estimate", tab: "estimate" },
  { key: "proposal", label: "Proposal", tab: "proposal" },
  { key: "approval", label: "Approval & send", tab: "proposal" },
] as const satisfies readonly { key: GuideKey; label: string; tab: string }[];

/** How far the lead's status says the workflow has progressed (index into WORKFLOW). */
export function completedThrough(status: string): number {
  switch (status) {
    case "in_analysis":
      return 1;
    case "analysis_ready":
      return 2;
    case "proposal_in_progress":
      return 3;
    case "proposal_sent":
    case "closed_won":
    case "closed_lost":
      return 5;
    default:
      return 0;
  }
}

/** Guide entry for a pathname (most specific match first). */
export function guideKeyFor(pathname: string): GuideKey | null {
  if (/^\/proposals\/[^/]+\/approval/.test(pathname)) return "approval";
  const lead = /^\/leads\/(?!new)[^/]+(?:\/([a-z]+))?/.exec(pathname);
  if (lead) {
    const tab = lead[1] ?? "";
    const step = WORKFLOW.find((s) => s.tab === tab && s.key !== "approval");
    return step ? step.key : "overview";
  }
  const exact: Record<string, GuideKey> = {
    "/": "dashboard",
    "/leads": "leads",
    "/leads/new": "new-lead",
    "/admin/capabilities": "capabilities",
    "/admin/rate-cards": "rate-cards",
    "/admin/users": "users",
    "/guide": "guide",
  };
  return exact[pathname.replace(/\/$/, "") || "/"] ?? null;
}
