import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton, formatDate } from "../../components/ui";
import { isTerminal, useJobProgress } from "../../hooks/useJobProgress";
import { useCan } from "../auth/session";
import {
  type Capability,
  type CapabilityStatus,
  catalogKeys,
  useCapabilities,
  useImportCatalogue,
  useReviewCapability,
  useScrapeCatalogue,
} from "./api";
import { Pager, usePager } from "../../components/Pager";

const STATUSES: CapabilityStatus[] = ["draft", "approved", "rejected"];
const STATUS_LABELS: Record<CapabilityStatus, string> = {
  draft: "Draft",
  approved: "Approved",
  rejected: "Rejected",
};

function ImportPanel() {
  const client = useQueryClient();
  const [updateExisting, setUpdateExisting] = useState(false);
  const [lastMode, setLastMode] = useState<"import" | "scrape" | null>(null);
  const startImport = useImportCatalogue();
  const startScrape = useScrapeCatalogue();
  const jobId =
    lastMode === "scrape"
      ? startScrape.data?.job_id
      : lastMode === "import"
        ? startImport.data?.job_id
        : undefined;
  const job = useJobProgress(jobId, () =>
    client.invalidateQueries({ queryKey: catalogKeys.lists }),
  );
  const active = !!jobId && !isTerminal(job.data);
  const pending = startImport.isPending || startScrape.isPending || active;
  const rawError = lastMode === "scrape" ? startScrape.error : startImport.error;
  const error = rawError instanceof ApiError ? rawError : null;

  const triggerImport = () => {
    startScrape.reset();
    startImport.reset();
    setLastMode("import");
    startImport.mutate();
  };

  const triggerScrape = () => {
    startImport.reset();
    startScrape.reset();
    setLastMode("scrape");
    startScrape.mutate({ update_existing: updateExisting });
  };

  return (
    <div className="import-panel">
      <div className="row-actions">
        <button type="button" className="primary" disabled={pending} onClick={triggerScrape}>
          {active && lastMode === "scrape" ? "Scraping…" : "Scrape website"}
        </button>
        <button type="button" disabled={pending} onClick={triggerImport}>
          {active && lastMode === "import" ? "Importing…" : "Import public catalogue"}
        </button>
      </div>
      <label className="small muted">
        <input
          type="checkbox"
          checked={updateExisting}
          disabled={pending}
          onChange={(e) => setUpdateExisting(e.target.checked)}
        />{" "}
        Update existing entries when scraping
      </label>
      {active && (
        <div className="job-progress" aria-live="polite">
          <div
            className="progress"
            role="progressbar"
            aria-label={lastMode === "scrape" ? "Scrape progress" : "Import progress"}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={job.data?.progress_percent ?? 0}
          >
            <span style={{ width: `${job.data?.progress_percent ?? 0}%` }} />
          </div>
          <p className="small">
            {job.data?.current_stage ?? job.data?.status ?? "Starting"} ·{" "}
            {job.data?.progress_percent ?? 0}%
          </p>
        </div>
      )}
      {job.data?.status === "succeeded" && (
        <p className="small" role="status">
          {lastMode === "scrape"
            ? "Website scrape finished. New or updated entries are drafts until reviewed."
            : "Import finished. New entries are drafts until reviewed."}
        </p>
      )}
      {job.data?.status === "failed" && (
        <p role="alert" className="field-error">
          {lastMode === "scrape" ? "Scrape" : "Import"} failed
          {job.data.safe_error_code ? ` (${job.data.safe_error_code})` : ""}.{" "}
          {job.data.safe_error_message}
        </p>
      )}
      {error && (
        <p role="alert" className="field-error">
          {error.message}
        </p>
      )}
    </div>
  );
}

function RejectForm({
  cap,
  pending,
  onSubmit,
  onCancel,
}: {
  cap: Capability;
  pending: boolean;
  onSubmit: (note: string) => void;
  onCancel: () => void;
}) {
  const [note, setNote] = useState("");
  return (
    <form
      className="reject-form"
      aria-label={`Reject ${cap.name}`}
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(note.trim());
      }}
    >
      <label className="field">
        <span>Rejection note (optional)</span>
        <textarea
          rows={2}
          maxLength={2000}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </label>
      <div className="row-actions">
        <button type="submit" disabled={pending}>
          Confirm reject
        </button>
        <button type="button" onClick={onCancel} disabled={pending}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export default function CapabilitiesPage() {
  const canManage = useCan("catalog:manage");
  const [status, setStatus] = useState<CapabilityStatus | "">("");
  const [rejecting, setRejecting] = useState<string | null>(null);
  const list = useCapabilities(status);
  const pager = usePager(list, status);
  const review = useReviewCapability();
  const reviewError = review.error instanceof ApiError ? review.error : null;
  const busyId = review.isPending ? review.variables?.cap.id : null;

  const decide = (cap: Capability, decision: "approve" | "reject", note?: string) =>
    review.mutate(
      { cap, body: { decision, note: note || null } },
      { onSuccess: () => setRejecting(null) },
    );

  return (
    <section>
      <div className="page-head">
        <h1>Capability catalogue</h1>
        {canManage && <ImportPanel />}
      </div>
      {!canManage && (
        <p className="muted">
          Read-only view. Only administrators can import, approve or reject capabilities.
        </p>
      )}
      <div className="filters">
        <label className="field">
          <span>Status</span>
          <select
            value={status}
            onChange={(e) => {
              review.reset();
              setStatus(e.target.value as CapabilityStatus | "");
            }}
          >
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {STATUS_LABELS[s]}
              </option>
            ))}
          </select>
        </label>
      </div>
      {reviewError && (
        <div role="alert" className="error-box">
          {reviewError.status === 412
            ? "This capability was changed by someone else. The list has been reloaded; review it again."
            : reviewError.status === 409
              ? "This capability is no longer a draft. The list has been reloaded."
              : reviewError.message}
          {reviewError.requestId && (
            <span className="muted small"> (Reference: {reviewError.requestId})</span>
          )}
        </div>
      )}
      {list.isPending ? (
        <Skeleton rows={6} />
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => list.refetch()} />
      ) : !list.data.pages[0]?.items.length ? (
        <Empty>
          {status
            ? `No ${STATUS_LABELS[status].toLowerCase()} capabilities.`
            : "The catalogue is empty."}
        </Empty>
      ) : (
        <>
          <div className="table-scroll">
            <table
              className="table cap-table"
              aria-busy={list.isFetching && !list.isFetchingNextPage}
            >
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Category</th>
                  <th scope="col">Status</th>
                  <th scope="col">Summary</th>
                  <th scope="col">Sources</th>
                  <th scope="col">Reviewed</th>
                  {canManage && <th scope="col">Actions</th>}
                </tr>
              </thead>
              <tbody>
                {pager.items.map((c) => (
                  <tr key={c.id}>
                    <th scope="row">{c.name}</th>
                    <td className="capitalize">{c.kind}</td>
                    <td>{c.category}</td>
                    <td>
                      <span className={`badge badge-cap-${c.status}`}>
                        {STATUS_LABELS[c.status]}
                      </span>
                    </td>
                    <td>
                      {c.summary}
                      {c.review_note && (
                        <span className="muted small block">Review note: {c.review_note}</span>
                      )}
                    </td>
                    <td>
                      {c.source_urls.map((u) =>
                        !/^https?:\/\//i.test(u) ? (
                          <span key={u} className="block small">
                            {u}
                          </span>
                        ) : (
                          <a
                            key={u}
                            className="block small"
                            href={u}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {u.replace(/^https?:\/\//, "")}
                          </a>
                        ),
                      )}
                    </td>
                    <td className="small">{c.reviewed_at ? formatDate(c.reviewed_at) : "—"}</td>
                    {canManage && (
                      <td>
                        {c.status === "draft" &&
                          (rejecting === c.id ? (
                            <RejectForm
                              cap={c}
                              pending={busyId === c.id}
                              onCancel={() => setRejecting(null)}
                              onSubmit={(note) => decide(c, "reject", note)}
                            />
                          ) : (
                            <div className="row-actions">
                              <button
                                type="button"
                                className="primary"
                                aria-label={`Approve ${c.name}`}
                                disabled={busyId === c.id}
                                onClick={() => decide(c, "approve")}
                              >
                                Approve
                              </button>
                              <button
                                type="button"
                                aria-label={`Reject ${c.name}`}
                                disabled={busyId === c.id}
                                onClick={() => {
                                  review.reset();
                                  setRejecting(c.id);
                                }}
                              >
                                Reject
                              </button>
                            </div>
                          ))}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager pager={pager} />
        </>
      )}
    </section>
  );
}
