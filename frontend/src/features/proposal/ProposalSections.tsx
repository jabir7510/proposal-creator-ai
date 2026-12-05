import { useMemo, useState } from "react";

import { ConversionNote } from "../currency/CurrencyControls";
import { useMoney } from "../currency/money";
import type { Claim, DraftEdit, Estimate, ProposalDetail } from "./api";
import {
  CLAIM_SECTIONS,
  citationLabel,
  LIST_SECTIONS,
  numberCitations,
  type Citations,
} from "./citations";
import { ClaimsEditor, ListEditor, TitleEditor } from "./SectionEditor";

interface EditProps {
  canEdit: boolean;
  pending: boolean;
  error: unknown;
  onSave: (body: DraftEdit, done: () => void) => void;
  onStartEdit: () => void;
}

function ClaimList({ claims, citations }: { claims: Claim[]; citations: Citations }) {
  if (!claims.length) return <p className="muted">No items.</p>;
  return (
    <ul className="t4-claims">
      {claims.map((c, i) => {
        const cite = citationLabel(c, citations);
        return (
          <li key={i}>
            <span className={`t4-basis t4-basis-${c.basis}`}>{c.basis}</span> {c.text}
            {cite && <span className="t4-cite"> {cite}</span>}
          </li>
        );
      })}
    </ul>
  );
}

function Section({
  title,
  editing,
  canEdit,
  onEdit,
  children,
}: {
  title: string;
  editing: boolean;
  canEdit: boolean;
  onEdit: () => void;
  children: React.ReactNode;
}) {
  return (
    <section className="card t4-section" aria-label={title}>
      <div className="t4-section-head">
        <h3>{title}</h3>
        {canEdit && !editing && (
          <button type="button" onClick={onEdit} aria-label={`Edit ${title}`}>
            Edit
          </button>
        )}
      </div>
      {children}
    </section>
  );
}

export function EstimateSummary({ estimate }: { estimate: Estimate | null | undefined }) {
  const money = useMoney();
  if (!estimate) {
    return (
      <p className="t4-pending">Estimate pending: no estimate has been calculated for this lead.</p>
    );
  }
  const priced = estimate.status === "priced";
  return (
    <>
      {!priced && (
        <p className="t4-pending">
          Commercial estimate pending: no approved rate card, so only effort is shown.
        </p>
      )}
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Scenario</th>
            <th scope="col">Effort (h)</th>
            <th scope="col">Weeks</th>
            <th scope="col">Total ({money.shown(estimate.currency)})</th>
          </tr>
        </thead>
        <tbody>
          {estimate.scenarios.map((s) => (
            <tr key={s.name}>
              <td>{s.name}</td>
              <td>{Number(s.effort_hours).toLocaleString()}</td>
              <td>{s.duration_weeks}</td>
              <td>
                {priced && s.total != null ? money.format(s.total, estimate.currency) : "Pending"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">
        Read-only: figures come from the deterministic estimator ({estimate.estimator_version}).
      </p>
      {priced && <ConversionNote currency={estimate.currency} />}
    </>
  );
}

/** Proposal content by section, with an inline editor for each wording section. */
export function ProposalSections({ proposal, ...edit }: { proposal: ProposalDetail } & EditProps) {
  const content = proposal.current_revision.content;
  const [editing, setEditing] = useState<string | null>(null);
  const citations = useMemo(() => numberCitations(content.references, content), [content]);
  const start = (key: string) => {
    edit.onStartEdit();
    setEditing(key);
  };
  const common = {
    pending: edit.pending,
    error: edit.error,
    onCancel: () => setEditing(null),
    onSave: (body: DraftEdit) => edit.onSave(body, () => setEditing(null)),
  };
  return (
    <div className="t4-sections">
      <Section
        title="Title"
        editing={editing === "title"}
        canEdit={edit.canEdit}
        onEdit={() => start("title")}
      >
        {editing === "title" ? (
          <TitleEditor proposal={proposal} {...common} />
        ) : (
          <p>{content.title}</p>
        )}
      </Section>
      {CLAIM_SECTIONS.map(([key, label]) => (
        <Section
          key={key}
          title={label}
          editing={editing === key}
          canEdit={edit.canEdit}
          onEdit={() => start(key)}
        >
          {editing === key ? (
            <ClaimsEditor section={key} label={label} claims={content[key]} {...common} />
          ) : (
            <ClaimList claims={content[key]} citations={citations} />
          )}
        </Section>
      ))}
      {content.fit_matrix.length > 0 && (
        <section className="card t4-section" aria-label="Capability fit">
          <h3>Capability fit</h3>
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Requirement</th>
                <th scope="col">Capability</th>
                <th scope="col">Match</th>
                <th scope="col">Confidence</th>
              </tr>
            </thead>
            <tbody>
              {content.fit_matrix.map((f, i) => (
                <tr key={i}>
                  <td>{f.requirement}</td>
                  <td>{f.capability ?? "No matching capability"}</td>
                  <td>
                    {f.match_type}
                    {f.needs_confirmation ? " (to confirm)" : ""}
                  </td>
                  <td>{f.confidence}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      {LIST_SECTIONS.map(([key, label]) => (
        <Section
          key={key}
          title={label}
          editing={editing === key}
          canEdit={edit.canEdit}
          onEdit={() => start(key)}
        >
          {editing === key ? (
            <ListEditor section={key} label={label} items={content[key]} {...common} />
          ) : content[key].length ? (
            <ul>
              {content[key].map((item, i) => (
                <li key={i}>{item}</li>
              ))}
            </ul>
          ) : (
            <p className="muted">No items.</p>
          )}
        </Section>
      ))}
      <section className="card t4-section" aria-label="Effort and commercial estimate">
        <h3>Effort and commercial estimate</h3>
        <EstimateSummary estimate={content.estimate} />
      </section>
      {citations.labels.length > 0 && (
        <section className="card t4-section" aria-label="Sources">
          <h3>Sources</h3>
          <ol className="t4-sources">
            {citations.labels.map((c) => (
              <li key={c.number}>
                [{c.number}] {c.label}
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}
