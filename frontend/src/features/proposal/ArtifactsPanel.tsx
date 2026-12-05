import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorState, Skeleton } from "../../components/ui";
import { isTerminal, useJobProgress } from "../../hooks/useJobProgress";
import { proposalKeys, useArtifacts, useRender } from "./api";

const STAGES: Record<string, string> = {
  rendering_slides: "Rendering slides",
  converting_pdf: "Converting to PDF",
  rendering_previews: "Rendering previews",
  storing: "Storing files",
};

/** Render button with live job progress, then downloads and page previews for one revision. */
export function ArtifactsPanel({
  proposalId,
  revision,
  canRender,
}: {
  proposalId: string;
  revision: number;
  canRender: boolean;
}) {
  const client = useQueryClient();
  const artifacts = useArtifacts(proposalId, revision);
  const render = useRender(proposalId);
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJobProgress(jobId, (finished) => {
    if (finished.status === "succeeded") {
      void client.invalidateQueries({ queryKey: proposalKeys.artifacts(proposalId, revision) });
    }
  });
  const running = !!jobId && !isTerminal(job.data);
  const data = artifacts.data;
  const hasFiles = !!data?.pdf;

  return (
    <section className="card t4-artifacts" aria-label="Slides and downloads">
      <div className="t4-section-head">
        <h3>Slides for revision {revision}</h3>
        <div className="actions">
          {canRender && (
            <button
              type="button"
              className="primary"
              disabled={render.isPending || running}
              onClick={() =>
                render.mutate(revision, { onSuccess: (accepted) => setJobId(accepted.job_id) })
              }
            >
              {hasFiles ? "Render again" : "Render slides"}
            </button>
          )}
          <button type="button" onClick={() => void artifacts.refetch()}>
            Refresh links
          </button>
        </div>
      </div>
      {render.isError && <ErrorState error={render.error} />}
      {jobId && job.data && (
        <div className="t4-job" aria-live="polite">
          {job.data.status === "failed" ? (
            <p role="alert" className="field-error">
              Rendering failed ({job.data.safe_error_code ?? "error"}):{" "}
              {job.data.safe_error_message}
            </p>
          ) : job.data.status === "succeeded" ? (
            <p>Rendering finished.</p>
          ) : (
            <>
              <label className="small">
                {STAGES[job.data.current_stage ?? ""] ?? "Queued"} ({job.data.progress_percent}%)
                <progress max={100} value={job.data.progress_percent} />
              </label>
            </>
          )}
        </div>
      )}
      {artifacts.isPending ? (
        <Skeleton rows={2} />
      ) : artifacts.isError ? (
        <ErrorState error={artifacts.error} onRetry={() => void artifacts.refetch()} />
      ) : !data || !hasFiles ? (
        <p className="muted">No slides rendered for this revision yet.</p>
      ) : (
        <>
          <p className="t4-downloads">
            {data.pptx && (
              <a href={data.pptx.url} download>
                Download PPTX
              </a>
            )}
            {data.pdf && (
              <a href={data.pdf.url} download>
                Download PDF
              </a>
            )}
            <span className="muted small">
              {data.pdf?.slide_count} slides · PDF sha256 {data.pdf?.sha256.slice(0, 12)}… · links
              expire after {Math.round(data.url_expires_in_seconds / 60)} minutes
            </span>
          </p>
          {data.warnings.length > 0 && (
            <div className="t4-warnings" role="note">
              <strong>Reviewer warnings</strong>
              <ul>
                {data.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="t4-previews">
            {data.previews.map((p) => (
              <a key={p.id} href={p.url} target="_blank" rel="noreferrer">
                <img src={p.url} alt={`Slide ${p.page}`} loading="lazy" width={320} height={180} />
              </a>
            ))}
          </div>
        </>
      )}
    </section>
  );
}
