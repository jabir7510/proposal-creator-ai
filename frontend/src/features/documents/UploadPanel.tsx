import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ApiError } from "../../api/client";
import { useJobProgress } from "../../hooks/useJobProgress";
import { ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, documentKeys, uploadDocument } from "./api";

type Phase = "uploading" | "processing" | "error" | "cancelled";

interface UploadRow {
  key: string;
  name: string;
  progress: number;
  phase: Phase;
  error?: string;
  requestId?: string | null;
  jobId?: string;
}

function localProblem(file: File): string | null {
  const dot = file.name.lastIndexOf(".");
  const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
  if (!ALLOWED_EXTENSIONS.includes(ext)) {
    return `This file type is not supported. Upload ${ALLOWED_EXTENSIONS.join(", ")}.`;
  }
  if (file.size === 0) return "The file is empty.";
  if (file.size > MAX_UPLOAD_BYTES) return "The file is larger than the 25 MB upload limit.";
  return null;
}

/** Follows the validation/extraction job of one uploaded file. */
function ProcessingStatus({
  prospectId,
  jobId,
  onFinished,
}: {
  prospectId: string;
  jobId: string;
  onFinished: () => void;
}) {
  const client = useQueryClient();
  const job = useJobProgress(jobId, () => {
    void client.invalidateQueries({ queryKey: documentKeys.list(prospectId) });
    onFinished();
  });
  const pct = job.data?.progress_percent ?? 0;
  return (
    <span className="t1-inline">
      <span className="progress t1-progress" aria-hidden="true">
        <span style={{ width: `${pct}%` }} />
      </span>
      <span className="muted small">{job.data?.current_stage ?? "queued"}</span>
    </span>
  );
}

export default function UploadPanel({ prospectId }: { prospectId: string }) {
  const client = useQueryClient();
  const [rows, setRows] = useState<UploadRow[]>([]);
  // Abort controllers live outside React state; file bytes are never stored in state.
  const controllers = useRef(new Map<string, AbortController>());
  const input = useRef<HTMLInputElement>(null);

  const patch = (key: string, change: Partial<UploadRow>) =>
    setRows((current) => current.map((r) => (r.key === key ? { ...r, ...change } : r)));

  const start = (file: File) => {
    const key = crypto.randomUUID();
    const problem = localProblem(file);
    setRows((current) => [
      {
        key,
        name: file.name,
        progress: 0,
        phase: problem ? "error" : "uploading",
        error: problem ?? undefined,
      },
      ...current,
    ]);
    if (problem) return;
    const controller = new AbortController();
    controllers.current.set(key, controller);
    uploadDocument(prospectId, file, (progress) => patch(key, { progress }), controller.signal)
      .then((accepted) => {
        patch(key, { phase: "processing", progress: 100, jobId: accepted.job_id });
        void client.invalidateQueries({ queryKey: documentKeys.list(prospectId) });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) {
          patch(key, { phase: "cancelled" });
          return;
        }
        const api = error instanceof ApiError ? error : null;
        patch(key, {
          phase: "error",
          error: api?.message ?? (error instanceof Error ? error.message : "Upload failed"),
          requestId: api?.requestId,
        });
      })
      .finally(() => {
        controllers.current.delete(key);
        // A presigned row may exist even when the upload did not finish.
        void client.invalidateQueries({ queryKey: documentKeys.list(prospectId) });
      });
  };

  return (
    <div className="card t1-upload">
      <h3>Upload documents</h3>
      <p className="muted small">
        PDF, DOCX, XLSX, PPTX, CSV or TXT, up to 25 MB each. Files go straight to private storage
        and are checked before anything is extracted.
      </p>
      <label className="button primary t1-file-button">
        Choose files
        <input
          ref={input}
          type="file"
          multiple
          className="sr-only"
          accept={ALLOWED_EXTENSIONS.join(",")}
          aria-label="Choose files to upload"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = ""; // the same file can be chosen again later
            files.forEach(start);
          }}
        />
      </label>
      {rows.length > 0 && (
        <ul className="t1-uploads" aria-label="Uploads in progress">
          {rows.map((row) => (
            <li key={row.key} data-testid="upload-row">
              <span className="t1-name">{row.name}</span>
              {row.phase === "uploading" && (
                <span className="t1-inline">
                  <span
                    className="progress t1-progress"
                    role="progressbar"
                    aria-label={`Uploading ${row.name}`}
                    aria-valuenow={row.progress}
                    aria-valuemin={0}
                    aria-valuemax={100}
                  >
                    <span style={{ width: `${row.progress}%` }} />
                  </span>
                  <span className="muted small">{row.progress}%</span>
                  <button type="button" onClick={() => controllers.current.get(row.key)?.abort()}>
                    Cancel
                  </button>
                </span>
              )}
              {row.phase === "processing" && row.jobId && (
                <ProcessingStatus
                  prospectId={prospectId}
                  jobId={row.jobId}
                  onFinished={() => setRows((c) => c.filter((r) => r.key !== row.key))}
                />
              )}
              {row.phase === "cancelled" && <span className="muted small">Cancelled</span>}
              {row.phase === "error" && (
                <span role="alert" className="field-error">
                  {row.error}
                  {row.requestId && <span className="muted small"> (ref {row.requestId})</span>}
                  <button
                    type="button"
                    className="t1-link"
                    onClick={() => setRows((c) => c.filter((r) => r.key !== row.key))}
                  >
                    Dismiss
                  </button>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
