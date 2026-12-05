import type { ReactNode } from "react";

import { ApiError } from "../api/client";

export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" />
      ))}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  const message =
    api?.status === 403
      ? "You do not have permission to view this."
      : api?.status === 404
        ? "Not found, or you do not have access to it."
        : (api?.message ?? "Something went wrong.");
  return (
    <div role="alert" className="error-box">
      <p>{message}</p>
      {api?.requestId && <p className="muted small">Reference: {api.requestId}</p>}
      {onRetry && api?.status !== 403 && api?.status !== 404 && (
        <button type="button" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Field({
  label,
  error,
  children,
  hint,
}: {
  label: string;
  error?: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <span className="muted small">{hint}</span>}
      {error && (
        <span className="field-error" role="alert">
          {error}
        </span>
      )}
    </label>
  );
}

const STATUS_LABELS: Record<string, string> = {
  new: "New",
  qualified: "Qualified",
  in_analysis: "In analysis",
  analysis_ready: "Analysis ready",
  proposal_in_progress: "Proposal in progress",
  proposal_sent: "Proposal sent",
  closed_won: "Won",
  closed_lost: "Lost",
  archived: "Archived",
};

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge badge-${status}`}>{statusLabel(status)}</span>;
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
