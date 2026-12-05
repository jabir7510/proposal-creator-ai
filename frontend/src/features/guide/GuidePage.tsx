import { GUIDE, WORKFLOW, type GuideKey } from "./content";
import { GuideBody } from "./InfoButton";

const ADMIN: GuideKey[] = ["capabilities", "rate-cards", "users"];

const ROLES = [
  [
    "Sales",
    "Creates leads, uploads documents, runs analysis, edits the estimate and proposal, submits for approval.",
  ],
  ["Approver", "Reviews and approves or rejects the exact proposal and email, then sends it."],
  ["Admin", "Everything above, plus users, rate cards and the capability catalogue."],
  ["Reviewer", "Reads everything; changes nothing."],
] as const;

/** The whole workflow on one page: flow diagram, roles, and each step's guidance. */
export default function GuidePage() {
  return (
    <section className="guide-page">
      <h1>How the workflow works</h1>
      <p className="muted">
        A lead becomes an approved, sent proposal in five steps. Each screen has an{" "}
        <span className="guide-i guide-i-inline" aria-hidden="true">
          i
        </span>{" "}
        button with the same guidance.
      </p>

      <ol className="guide-flow" aria-label="Workflow overview">
        {WORKFLOW.map((step, i) => (
          <li key={step.key}>
            <span className="wf-num">{i + 1}</span>
            <a href={`#guide-${step.key}`}>{step.label}</a>
          </li>
        ))}
      </ol>

      <h2>Who does what</h2>
      <table className="guide-roles">
        <tbody>
          {ROLES.map(([role, text]) => (
            <tr key={role}>
              <th scope="row">{role}</th>
              <td>{text}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2>Step by step</h2>
      {WORKFLOW.map((step) => (
        <article key={step.key} id={`guide-${step.key}`} className="guide-card">
          <h3>{GUIDE[step.key].title}</h3>
          <GuideBody guideKey={step.key} heading={false} />
        </article>
      ))}

      <h2>Administration</h2>
      {ADMIN.map((key) => (
        <article key={key} className="guide-card">
          <h3>{GUIDE[key].title}</h3>
          <GuideBody guideKey={key} heading={false} />
        </article>
      ))}
    </section>
  );
}
