import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useParams } from "react-router";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Field, Skeleton, formatDate } from "../../components/ui";
import { useJobProgress } from "../../hooks/useJobProgress";
import { WorkflowSteps } from "../guide/WorkflowSteps";
import { useCan, useSession } from "../auth/session";
import { ConversionNote } from "../currency/CurrencyControls";
import {
  type ApprovalEvent,
  type ApprovalView,
  type EmailDelivery,
  approvalKeys,
  useApprovalView,
  useCancelEmail,
  useResolveReview,
  useDecision,
  useDeliveries,
  useSaveDraft,
  useSendEmail,
} from "./api";
import { type DraftValues, EmailDraftForm } from "./EmailDraftForm";

const DEMO_LABEL = "Demonstration proposal - subject to AInsurtech review and approval";
const OPEN = new Set(["draft", "approval_pending", "approved"]);
const CANCELLABLE = new Set(["draft", "approval_pending", "approved", "queued"]);
const LABELS: Record<string, string> = {
  draft: "Draft",
  approval_pending: "Awaiting approval",
  approved: "Approved",
  rejected: "Rejected",
  sent: "Sent",
  archived: "Archived",
  queued: "Queued",
  sending: "Sending",
  failed: "Failed",
  needs_review: "Needs review",
  cancelled: "Cancelled",
  submitted: "Submitted",
  invalidated: "Invalidated",
};
const label = (s: string) => LABELS[s] ?? s;
const short = (hash: string | null | undefined) => (hash ? `${hash.slice(0, 12)}…` : "—");

function Status({ value }: { value: string }) {
  return <span className={`badge badge-t5-${value}`}>{label(value)}</span>;
}

function ActionError({ error }: { error: unknown }) {
  if (!error) return null;
  const api = error instanceof ApiError ? error : null;
  return (
    <p role="alert" className="field-error">
      {api?.message ?? "Something went wrong."}
      {api?.code && <span className="muted small"> [{api.code}]</span>}
      {api?.requestId && <span className="muted small"> (ref {api.requestId})</span>}
    </p>
  );
}

export default function ApprovalPage() {
  const { proposalId = "" } = useParams();
  const view = useApprovalView(proposalId);

  if (view.isPending) return <Skeleton rows={6} />;
  if (view.isError) return <ErrorState error={view.error} onRetry={() => void view.refetch()} />;
  return <Approval proposalId={proposalId} data={view.data} />;
}

function Approval({ proposalId, data }: { proposalId: string; data: ApprovalView }) {
  const { proposal, revision, binding, email } = data;
  return (
    <section className="t5-approval">
      <nav aria-label="Lead workflow">
        <WorkflowSteps
          leadId={proposal.prospect_id}
          status={proposal.status === "sent" ? "proposal_sent" : "proposal_in_progress"}
          current="approval"
          proposalId={proposalId}
        />
      </nav>
      <div className="page-head">
        <h1>Approval and sending</h1>
        <Status value={proposal.status} />
      </div>
      <p className="muted">
        {proposal.title} · revision {proposal.current_revision_number || "—"} · {DEMO_LABEL}
      </p>
      {!data.email_send_enabled && (
        <p className="t5-notice" role="status">
          Email sending is disabled on this installation. Approval still works; nothing can be sent
          until an administrator enables it.
        </p>
      )}
      {!revision ? (
        <Empty>This proposal has no revision yet. Generate the proposal first.</Empty>
      ) : (
        <div className="t5-grid">
          <ArtifactCard data={data} />
          <BindingCard binding={binding} revisionHash={revision.content_hash} />
          <EmailCard proposalId={proposalId} data={data} />
          <ActionsCard proposalId={proposalId} data={data} />
        </div>
      )}
      {email && <DeliveryStatus email={email} />}
      {email && <ResolveReview proposalId={proposalId} email={email} />}
      <HistoryCard proposalId={proposalId} history={data.history} />
    </section>
  );
}

function ArtifactCard({ data }: { data: ApprovalView }) {
  const { revision, pdf, previews } = data;
  return (
    <div className="card">
      <h2>Exact attachment</h2>
      <ConversionNote />
      <dl className="t5-facts">
        <dt>Revision</dt>
        <dd>
          {revision?.number} ·{" "}
          <code title={revision?.content_hash}>{short(revision?.content_hash)}</code>
        </dd>
        <dt>PDF checksum (SHA-256)</dt>
        <dd>
          {pdf ? (
            <code className="t5-hash" data-testid="pdf-sha256">
              {pdf.sha256}
            </code>
          ) : (
            "No PDF rendered for this revision"
          )}
        </dd>
      </dl>
      {pdf && (
        <p>
          <a href={pdf.url} target="_blank" rel="noreferrer noopener">
            Open PDF ({Math.ceil(pdf.size_bytes / 1024)} KB)
          </a>{" "}
          <span className="muted small">
            link valid for {pdf.url_expires_in_seconds / 60} minutes
          </span>
        </p>
      )}
      {previews.length > 0 && (
        <div className="t5-previews">
          {previews.map((p) => (
            <img key={p.page} src={p.url} alt={`Page ${p.page} preview`} loading="lazy" />
          ))}
        </div>
      )}
    </div>
  );
}

function BindingCard({
  binding,
  revisionHash,
}: {
  binding: ApprovalEvent | null;
  revisionHash: string;
}) {
  return (
    <div className="card" aria-label="Approval binding">
      <h2>Approval binding</h2>
      {!binding ? (
        <p className="muted">Nothing is submitted for the current revision.</p>
      ) : (
        <dl className="t5-facts">
          <dt>State</dt>
          <dd>
            <Status value={binding.decision} /> by {binding.actor_name ?? "unknown"} ·{" "}
            {formatDate(binding.created_at)}
          </dd>
          <dt>Revision hash</dt>
          <dd>
            <code title={binding.revision_hash}>{short(binding.revision_hash)}</code>
            {binding.revision_hash === revisionHash ? " (current)" : " (outdated)"}
          </dd>
          <dt>PDF checksum</dt>
          <dd>
            <code title={binding.artifact_sha256 ?? ""}>{short(binding.artifact_sha256)}</code>
          </dd>
          <dt>Recipient</dt>
          <dd data-testid="bound-recipient">{binding.recipient_email}</dd>
          <dt>Subject</dt>
          <dd data-testid="bound-subject">{binding.subject}</dd>
          <dt>Message hash</dt>
          <dd>
            <code title={binding.body_sha256 ?? ""}>{short(binding.body_sha256)}</code>
          </dd>
        </dl>
      )}
    </div>
  );
}

function EmailCard({ proposalId, data }: { proposalId: string; data: ApprovalView }) {
  const canSubmit = useCan("proposal:submit");
  const save = useSaveDraft(proposalId);
  const { proposal, email } = data;
  const editable =
    canSubmit &&
    !["sent", "archived", "approval_pending"].includes(proposal.status) &&
    (!email || email.status === "draft" || !OPEN.has(email.status));
  const defaults: DraftValues = email
    ? { recipient_email: email.recipient_email, subject: email.subject, body: email.body }
    : {
        recipient_email: "",
        subject: `Proposal: ${proposal.title}`,
        body: `Hello,\n\nPlease find attached our proposal "${proposal.title}".\n\n${DEMO_LABEL}. It is not binding and remains subject to review.\n\nKind regards,\nAInsurtech Proposal Team`,
      };
  const saved = email?.status === "draft";
  return (
    <div className="card">
      <h2>Email</h2>
      {editable ? (
        <EmailDraftForm
          key={`${email?.id ?? "new"}-${email?.updated_at ?? ""}`}
          defaults={defaults}
          saved={saved}
          pending={save.isPending}
          error={save.error}
          onSubmit={(values) => save.mutate(values)}
        />
      ) : email ? (
        <dl className="t5-facts">
          <dt>Status</dt>
          <dd>
            <Status value={email.status} />
          </dd>
          <dt>Recipient</dt>
          <dd>{email.recipient_email}</dd>
          <dt>Subject</dt>
          <dd>{email.subject}</dd>
          <dt>Message</dt>
          <dd className="pre">{email.body}</dd>
        </dl>
      ) : (
        <p className="muted">No email drafted yet.</p>
      )}
    </div>
  );
}

function ActionsCard({ proposalId, data }: { proposalId: string; data: ApprovalView }) {
  const client = useQueryClient();
  const session = useSession();
  const canSubmit = useCan("proposal:submit");
  const canApprove = useCan("proposal:approve");
  const canSend = useCan("proposal:send");
  const decision = useDecision(proposalId);
  const sendMutation = useSendEmail(proposalId);
  const cancel = useCancelEmail(proposalId);
  const [comment, setComment] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const sendKey = useRef<string | null>(null);
  const job = useJobProgress(jobId, () =>
    client.invalidateQueries({ queryKey: approvalKeys.all(proposalId) }),
  );

  const { proposal, email, pdf, binding } = data;
  const busy = decision.isPending || sendMutation.isPending || cancel.isPending;
  const selfApproval =
    data.approval_requires_second_person &&
    binding?.decision === "submitted" &&
    binding.actor_id === session.data?.user.id;
  const showSubmit =
    canSubmit &&
    email?.status === "draft" &&
    ["draft", "rejected", "approved"].includes(proposal.status);
  const showDecision = canApprove && proposal.status === "approval_pending";
  const showSend = canSend && proposal.status === "approved" && email?.status === "approved";
  const showCancel = (canSubmit || canSend) && email && CANCELLABLE.has(email.status);

  const openConfirm = () => {
    sendKey.current = crypto.randomUUID(); // reused on retry, so a double send is replayed
    setConfirming(true);
  };
  const confirmSend = () => {
    if (!email || !sendKey.current) return;
    sendMutation.mutate(
      { deliveryId: email.id, key: sendKey.current },
      {
        onSuccess: (accepted) => {
          setConfirming(false);
          setJobId(accepted.job_id);
        },
      },
    );
  };

  if (!showSubmit && !showDecision && !showSend && !showCancel && !jobId) {
    return (
      <div className="card">
        <h2>Actions</h2>
        <p className="muted">No actions available for your role in this state.</p>
        <ActionError error={decision.error ?? sendMutation.error ?? cancel.error} />
      </div>
    );
  }
  return (
    <div className="card">
      <h2>Actions</h2>
      {showSubmit && (
        <p>
          <button
            type="button"
            className="primary"
            disabled={busy || !pdf}
            onClick={() => decision.mutate({ decision: "submit" })}
          >
            Submit for approval
          </button>
          {!pdf && <span className="muted small"> Render the PDF first.</span>}
        </p>
      )}
      {showDecision && (
        <div className="t5-decision">
          <Field label="Comment (optional)">
            <textarea rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
          </Field>
          {selfApproval && (
            <p className="muted small">
              You submitted this proposal. A different approver must approve it.
            </p>
          )}
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={busy || selfApproval}
              onClick={() => decision.mutate({ decision: "approve", comment })}
            >
              Approve
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => decision.mutate({ decision: "reject", comment })}
            >
              Reject
            </button>
          </div>
        </div>
      )}
      {showSend && !confirming && (
        <p>
          <button
            type="button"
            className="primary"
            disabled={busy || !data.email_send_enabled}
            onClick={openConfirm}
          >
            Send email
          </button>
          {!data.email_send_enabled && (
            <span className="muted small"> Email sending is disabled.</span>
          )}
        </p>
      )}
      {showSend && confirming && email && (
        <div
          className="t5-confirm"
          role="dialog"
          aria-modal="false"
          aria-labelledby="t5-confirm-title"
        >
          <h3 id="t5-confirm-title">Send this exact email?</h3>
          <dl className="t5-facts">
            <dt>To</dt>
            <dd data-testid="confirm-recipient">{email.recipient_email}</dd>
            <dt>Subject</dt>
            <dd data-testid="confirm-subject">{email.subject}</dd>
            <dt>Attachment</dt>
            <dd>
              PDF <code>{short(email.artifact_sha256)}</code>
            </dd>
          </dl>
          <div className="actions">
            <button type="button" className="primary" disabled={busy} onClick={confirmSend}>
              {sendMutation.isPending ? "Sending…" : "Confirm send"}
            </button>
            <button type="button" disabled={busy} onClick={() => setConfirming(false)}>
              Back
            </button>
          </div>
        </div>
      )}
      {showCancel && email && (
        <p>
          <button
            type="button"
            className="link"
            disabled={busy}
            onClick={() => cancel.mutate(email.id)}
          >
            Cancel this email
          </button>
        </p>
      )}
      {jobId && job.data && (
        <p role="status" data-testid="send-job">
          Delivery job: {job.data.status}
          {job.data.safe_error_message ? ` - ${job.data.safe_error_message}` : ""}
        </p>
      )}
      <ActionError error={decision.error ?? sendMutation.error ?? cancel.error} />
    </div>
  );
}

function DeliveryStatus({ email }: { email: EmailDelivery }) {
  if (OPEN.has(email.status)) return null;
  return (
    <p
      className={`t5-delivery t5-delivery-${email.status}`}
      role="status"
      data-testid="delivery-status"
    >
      Latest email: <Status value={email.status} />
      {email.sent_at && ` at ${formatDate(email.sent_at)}`}
      {email.safe_error_code && <span className="muted small"> [{email.safe_error_code}]</span>}
      {email.status === "needs_review" && (
        <span> The outcome is unknown. Check the mailbox or provider log, then record it.</span>
      )}
    </p>
  );
}

function ResolveReview({ proposalId, email }: { proposalId: string; email: EmailDelivery }) {
  const canSend = useCan("proposal:send");
  const resolve = useResolveReview(proposalId);
  const [note, setNote] = useState("");
  if (!canSend || email.status !== "needs_review") return null;
  const record = (delivered: boolean) =>
    resolve.mutate({ deliveryId: email.id, delivered, note: note.trim() });
  const ready = note.trim().length >= 3 && !resolve.isPending;
  return (
    <div className="t5-resolve">
      <label>
        What did you check?
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} />
      </label>
      <button type="button" disabled={!ready} onClick={() => record(true)}>
        It was delivered
      </button>
      <button type="button" disabled={!ready} onClick={() => record(false)}>
        It was not delivered
      </button>
      <ActionError error={resolve.error} />
    </div>
  );
}

function HistoryCard({ proposalId, history }: { proposalId: string; history: ApprovalEvent[] }) {
  const deliveries = useDeliveries(proposalId);
  return (
    <div className="card t5-history">
      <h2>Audit history</h2>
      {history.length === 0 ? (
        <p className="muted">No approval activity yet.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">When</th>
              <th scope="col">Decision</th>
              <th scope="col">By</th>
              <th scope="col">PDF</th>
              <th scope="col">Recipient</th>
              <th scope="col">Comment</th>
            </tr>
          </thead>
          <tbody>
            {history.map((e) => (
              <tr key={e.id}>
                <td>{formatDate(e.created_at)}</td>
                <td>
                  <Status value={e.decision} />
                </td>
                <td>{e.actor_name ?? "—"}</td>
                <td>
                  <code>{short(e.artifact_sha256)}</code>
                </td>
                <td>{e.recipient_email ?? "—"}</td>
                <td>{e.comment ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h3>Emails</h3>
      {deliveries.isPending ? (
        <Skeleton rows={2} />
      ) : deliveries.isError ? (
        <ErrorState error={deliveries.error} />
      ) : deliveries.data.items.length === 0 ? (
        <p className="muted">No emails yet.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Created</th>
              <th scope="col">Status</th>
              <th scope="col">Recipient</th>
              <th scope="col">Subject</th>
              <th scope="col">Sent</th>
            </tr>
          </thead>
          <tbody>
            {deliveries.data.items.map((d) => (
              <tr key={d.id}>
                <td>{formatDate(d.created_at)}</td>
                <td>
                  <Status value={d.status} />
                  {d.safe_error_code && <span className="muted small"> {d.safe_error_code}</span>}
                </td>
                <td>{d.recipient_email}</td>
                <td>{d.subject}</td>
                <td>{d.sent_at ? formatDate(d.sent_at) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
