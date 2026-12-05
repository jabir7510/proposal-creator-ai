import { createContext, type ReactNode, useContext, useEffect, useRef, useState } from "react";

import { ErrorState, Skeleton } from "../../components/ui";
import { type EvidenceRef, useEvidence } from "./api";

const OpenEvidence = createContext<(ref: EvidenceRef) => void>(() => undefined);

function formatLocation(location: Record<string, unknown>): string {
  const parts: string[] = [];
  const page = location.page;
  const pageEnd = location.page_end;
  if (typeof page === "number") {
    parts.push(
      typeof pageEnd === "number" && pageEnd !== page ? `Pages ${page}–${pageEnd}` : `Page ${page}`,
    );
  }
  if (typeof location.sheet === "string") parts.push(`Sheet ${location.sheet}`);
  if (typeof location.cell_range === "string") parts.push(location.cell_range);
  if (typeof location.slide === "number") parts.push(`Slide ${location.slide}`);
  if (Array.isArray(location.heading_path) && location.heading_path.length) {
    parts.push(location.heading_path.map(String).join(" › "));
  }
  if (typeof location.url === "string") parts.push(location.url);
  return parts.join(" · ") || "—";
}

function EvidenceDialog({ evidence, onClose }: { evidence: EvidenceRef; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const query = useEvidence(evidence.evidence_id);
  useEffect(() => {
    const dialog = ref.current;
    // No close() in cleanup: it fires `close`, which would unmount the dialog under StrictMode.
    // Unmounting removes the element, which ends the modal state.
    if (dialog && !dialog.open) dialog.showModal?.();
  }, []);
  const e = query.data;
  return (
    <dialog
      ref={ref}
      className="evidence-dialog"
      aria-labelledby="evidence-title"
      onClose={onClose}
      onCancel={onClose}
    >
      <div className="page-head">
        <h2 id="evidence-title">Evidence: {evidence.label}</h2>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      {query.isPending ? (
        <Skeleton rows={4} />
      ) : query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} />
      ) : (
        e && (
          <>
            {e.flagged && (
              <p role="alert" className="warning-box">
                This passage contains instruction-like text. It was treated as data only and never
                followed.
              </p>
            )}
            <dl className="facts">
              <dt>Source</dt>
              <dd>{e.label}</dd>
              <dt>Location</dt>
              <dd>{formatLocation(e.location)}</dd>
              <dt>Domain</dt>
              <dd>{e.domain === "prospect" ? "Prospect material" : "AInsurtech catalogue"}</dd>
              {e.source_type && (
                <>
                  <dt>Type</dt>
                  <dd>{e.source_type}</dd>
                </>
              )}
            </dl>
            <h3>Quote</h3>
            {/* Rendered as text: never interpreted as HTML. */}
            <blockquote className="evidence-quote pre">{e.quote}</blockquote>
          </>
        )
      )}
    </dialog>
  );
}

/** Holds the single evidence dialog for a view; chips anywhere below can open it. */
export function EvidenceProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState<EvidenceRef | null>(null);
  return (
    <OpenEvidence.Provider value={setOpen}>
      {children}
      {open && <EvidenceDialog evidence={open} onClose={() => setOpen(null)} />}
    </OpenEvidence.Provider>
  );
}

export function CitationChips({ refs }: { refs: EvidenceRef[] }) {
  const open = useContext(OpenEvidence);
  const unique = [...new Map(refs.map((r) => [r.evidence_id, r])).values()];
  if (unique.length === 0) return null;
  return (
    <span className="chips">
      {unique.map((r) => (
        <button
          key={r.evidence_id}
          type="button"
          className="chip"
          aria-label={`Evidence: ${r.label}`}
          aria-haspopup="dialog"
          onClick={() => open(r)}
        >
          {r.label}
        </button>
      ))}
    </span>
  );
}
