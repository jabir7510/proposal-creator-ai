import { useState } from "react";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton, formatDate } from "../../components/ui";
import {
  type DocumentOut,
  formatBytes,
  useDeleteDocument,
  useDocuments,
  useDownloadDocument,
} from "./api";

const STATUS: Record<string, string> = {
  pending_upload: "Waiting for upload",
  uploaded: "Uploaded",
  validating: "Checking",
  rejected: "Rejected",
  extracting: "Extracting",
  extracted: "Extracted",
  ocr_required: "Needs OCR",
  failed: "Failed",
};

export function DocumentStatusBadge({ status }: { status: string }) {
  return <span className={`badge t1-doc-${status}`}>{STATUS[status] ?? status}</span>;
}

function details(doc: DocumentOut): string {
  if (doc.status === "rejected") return doc.reject_message ?? "The file was rejected.";
  if (doc.status === "ocr_required") return "Scanned document: no text layer, not indexed.";
  if (doc.status === "failed") return "Processing failed after several attempts.";
  if (doc.status === "extracted") {
    const parts = [`${doc.block_count ?? 0} sections`];
    if (doc.unit_count) parts.push(`${doc.unit_count} pages/sheets/slides`);
    if (doc.coverage != null && doc.coverage < 1)
      parts.push(`${Math.round(doc.coverage * 100)}% coverage`);
    if (doc.warning_count) parts.push(`${doc.warning_count} warnings (hidden content, caps)`);
    return parts.join(" · ");
  }
  return "";
}

function DeleteButton({ prospectId, doc }: { prospectId: string; doc: DocumentOut }) {
  const remove = useDeleteDocument(prospectId);
  const [confirming, setConfirming] = useState(false);
  if (!confirming) {
    return (
      <button
        type="button"
        onClick={() => setConfirming(true)}
        aria-label={`Delete ${doc.original_filename}`}
      >
        Delete
      </button>
    );
  }
  return (
    <span className="t1-inline" role="group" aria-label={`Confirm delete ${doc.original_filename}`}>
      <button
        type="button"
        className="primary t1-danger"
        disabled={remove.isPending}
        onClick={() => remove.mutate(doc.id, { onSettled: () => setConfirming(false) })}
      >
        {remove.isPending ? "Deleting…" : "Confirm delete"}
      </button>
      <button type="button" disabled={remove.isPending} onClick={() => setConfirming(false)}>
        Cancel
      </button>
      {remove.error instanceof ApiError && (
        <span role="alert" className="field-error">
          {remove.error.message}
        </span>
      )}
    </span>
  );
}

const DOWNLOADABLE = new Set([
  "uploaded",
  "validating",
  "extracting",
  "extracted",
  "ocr_required",
  "failed",
]);

export default function DocumentList({
  prospectId,
  canWrite,
}: {
  prospectId: string;
  canWrite: boolean;
}) {
  const docs = useDocuments(prospectId);
  const download = useDownloadDocument(prospectId);
  if (docs.isPending) return <Skeleton rows={4} />;
  if (docs.isError) return <ErrorState error={docs.error} onRetry={() => docs.refetch()} />;
  const items = docs.data.pages.flatMap((p) => p.items);
  if (items.length === 0) {
    return (
      <Empty>
        No documents yet.{canWrite ? " Upload an RFP, requirements spreadsheet or brief." : ""}
      </Empty>
    );
  }
  return (
    <>
      {download.error instanceof ApiError && (
        <p role="alert" className="field-error">
          {download.error.message}
        </p>
      )}
      <table className="table" aria-busy={docs.isFetching} aria-label="Documents">
        <thead>
          <tr>
            <th>File</th>
            <th>Size</th>
            <th>Status</th>
            <th>Details</th>
            <th>Uploaded</th>
            <th>
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((doc) => (
            <tr key={doc.id} data-testid="document-row">
              <td>{doc.original_filename}</td>
              <td className="t1-nowrap">{formatBytes(doc.byte_size ?? doc.declared_size)}</td>
              <td className="t1-nowrap">
                <DocumentStatusBadge status={doc.status} />
              </td>
              <td className={doc.status === "rejected" ? "field-error" : "muted small"}>
                {details(doc)}
              </td>
              <td className="small">{formatDate(doc.created_at)}</td>
              <td>
                <span className="t1-inline t1-actions">
                  {DOWNLOADABLE.has(doc.status) && (
                    <button
                      type="button"
                      disabled={download.isPending}
                      onClick={() => download.mutate(doc.id)}
                    >
                      Download
                    </button>
                  )}
                  {canWrite && <DeleteButton prospectId={prospectId} doc={doc} />}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {docs.hasNextPage && (
        <button
          type="button"
          disabled={docs.isFetchingNextPage}
          onClick={() => docs.fetchNextPage()}
        >
          {docs.isFetchingNextPage ? "Loading…" : "Load more"}
        </button>
      )}
    </>
  );
}
