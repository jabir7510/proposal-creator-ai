import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton, formatDate } from "../../components/ui";
import { useCan } from "../auth/session";
import { useCreateProposal, useEditDraft, useLeadProposals, useProposal } from "./api";
import type { ProposalDetail } from "./api";
import { ArtifactsPanel } from "./ArtifactsPanel";
import { ProposalSections } from "./ProposalSections";
import { RevisionsList } from "./RevisionsList";

function ProposalView({ proposal, canEdit }: { proposal: ProposalDetail; canEdit: boolean }) {
  const edit = useEditDraft(proposal);
  const detail = useProposal(proposal.id);
  const [revision, setRevision] = useState<number | null>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const rev = proposal.current_revision;
  const content = rev.content;
  const stale = edit.error instanceof ApiError && edit.error.status === 412;
  const shown = revision ?? proposal.current_revision_number;

  return (
    <div className="t4-proposal">
      <div className="card t4-meta">
        <div className="t4-section-head">
          <h2>{proposal.title}</h2>
          <Link className="btn-approval" to={`/proposals/${proposal.id}/approval`}>
            Go to approval
          </Link>
        </div>
        <p className="t4-demo">{content.demo_label}</p>
        <dl className="facts">
          <dt>Revision</dt>
          <dd data-testid="revision-number">{rev.number}</dd>
          <dt>Status</dt>
          <dd>{proposal.status.replace("_", " ")}</dd>
          <dt>Proposal date</dt>
          <dd>{content.proposal_date}</dd>
          <dt>Valid until</dt>
          <dd>{content.valid_until}</dd>
          <dt>Content hash</dt>
          <dd>
            <code>{rev.content_hash.slice(0, 16)}</code>
          </dd>
          <dt>Last change</dt>
          <dd>
            {rev.change_summary ?? "—"}{" "}
            <span className="muted small">{formatDate(rev.created_at)}</span>
          </dd>
        </dl>
        {saved !== null && saved === rev.number && (
          <p role="status" className="t4-saved">
            Saved as revision {saved}. Any earlier approval no longer applies.
          </p>
        )}
        {stale && (
          <div role="alert" className="error-box">
            This proposal was changed by someone else.{" "}
            <button
              type="button"
              onClick={() => {
                edit.reset();
                void detail.refetch();
              }}
            >
              Reload latest
            </button>
          </div>
        )}
      </div>
      <ArtifactsPanel proposalId={proposal.id} revision={shown} canRender={canEdit} />
      <RevisionsList proposalId={proposal.id} selected={shown} onSelect={setRevision} />
      <ProposalSections
        proposal={proposal}
        canEdit={canEdit}
        pending={edit.isPending}
        error={stale ? null : edit.error}
        onStartEdit={() => {
          edit.reset();
          setSaved(null);
        }}
        onSave={(body, done) =>
          edit.mutate(body, {
            onSuccess: (updated) => {
              setSaved(updated.current_revision_number);
              setRevision(null);
              done();
            },
          })
        }
      />
    </div>
  );
}

/** Lead tab: proposals for the lead, the selected proposal's content, slides and revisions. */
export default function ProposalTab() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const canEdit = useCan("proposal:edit");
  const list = useLeadProposals(id);
  const create = useCreateProposal(id);
  const selectedId = params.get("proposal") ?? list.data?.items[0]?.id ?? null;
  const proposal = useProposal(selectedId);

  if (list.isPending) return <Skeleton rows={5} />;
  if (list.isError) return <ErrorState error={list.error} onRetry={() => void list.refetch()} />;
  const items = list.data.items;

  return (
    <section aria-label="Proposal">
      <div className="t4-toolbar">
        {items.length > 1 && (
          <label className="small">
            Proposal{" "}
            <select
              value={selectedId ?? ""}
              onChange={(e) => setParams({ proposal: e.target.value }, { replace: true })}
            >
              {items.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.title} (r{p.current_revision_number}, {formatDate(p.created_at)})
                </option>
              ))}
            </select>
          </label>
        )}
        {canEdit && (
          <button
            type="button"
            className={items.length ? undefined : "primary"}
            disabled={create.isPending}
            onClick={() =>
              create.mutate(undefined, {
                onSuccess: (p) => setParams({ proposal: p.id }, { replace: true }),
              })
            }
          >
            {create.isPending ? "Creating…" : "Create proposal"}
          </button>
        )}
      </div>
      {create.isError && <ErrorState error={create.error} />}
      {!items.length ? (
        <Empty>
          No proposal yet.{" "}
          {canEdit
            ? "Create one from the latest analysis and estimate; missing parts are marked as pending."
            : "You do not have permission to create a proposal."}
        </Empty>
      ) : proposal.isPending ? (
        <Skeleton rows={6} />
      ) : proposal.isError ? (
        <ErrorState error={proposal.error} onRetry={() => void proposal.refetch()} />
      ) : (
        <ProposalView key={proposal.data.id} proposal={proposal.data} canEdit={canEdit} />
      )}
    </section>
  );
}
