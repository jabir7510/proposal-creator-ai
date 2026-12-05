import { NavLink } from "react-router";

import { completedThrough, WORKFLOW } from "./content";

/**
 * Where this lead is in the workflow. Done steps come from the lead status; the highlighted step
 * is the screen you are on. Every step links to its screen.
 */
export function WorkflowSteps({
  leadId,
  status,
  current,
  proposalId,
}: {
  leadId: string;
  status: string;
  current: string;
  proposalId?: string;
}) {
  const done = completedThrough(status);
  return (
    <ol className="workflow" aria-label="Proposal workflow">
      {WORKFLOW.map((step, i) => {
        const state = i < done || (i === done && status === "proposal_sent") ? "done" : "todo";
        const to =
          step.key === "approval" && proposalId
            ? `/proposals/${proposalId}/approval`
            : step.tab
              ? `/leads/${leadId}/${step.tab}`
              : `/leads/${leadId}`;
        const isCurrent = step.key === current;
        return (
          <li key={step.key} className={`wf-${state}${isCurrent ? " wf-current" : ""}`}>
            <NavLink to={to} end aria-current={isCurrent ? "step" : undefined}>
              <span className="wf-num" aria-hidden="true">
                {state === "done" ? "✓" : i + 1}
              </span>
              {step.label}
              {state === "done" && <span className="sr-only"> (done)</span>}
            </NavLink>
          </li>
        );
      })}
    </ol>
  );
}
