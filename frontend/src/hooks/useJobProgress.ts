import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { apiRequest, getAccessToken } from "../api/client";
import type { components } from "../api/schema";

export type Job = components["schemas"]["JobOut"];
const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);
export const jobKey = (id: string) => ["jobs", id] as const;

/**
 * Live job status. Reads the persisted job first, then follows the SSE stream (fetch-based, so
 * the bearer token can be sent). Reconnects with backoff and falls back to polling. Stops at a
 * terminal state and then calls `onDone` once, so callers invalidate only what changed.
 */
export function useJobProgress(jobId: string | null | undefined, onDone?: (job: Job) => void) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: jobKey(jobId ?? "none"),
    queryFn: ({ signal }) => apiRequest<Job>(`/jobs/${jobId}`, { signal }),
    enabled: !!jobId,
    // Polling fallback while the stream is down; off once terminal.
    refetchInterval: (q) => (q.state.data && TERMINAL.has(q.state.data.status) ? false : 5000),
  });
  const done = useRef<string | null>(null);
  const onDoneRef = useRef(onDone);
  useEffect(() => {
    onDoneRef.current = onDone;
  });

  const status = query.data?.status;
  useEffect(() => {
    if (!jobId || !status || TERMINAL.has(status)) return;
    const controller = new AbortController();
    let attempt = 0;
    const run = async () => {
      while (!controller.signal.aborted) {
        try {
          const response = await fetch(`/api/v1/jobs/${jobId}/events`, {
            headers: {
              Authorization: `Bearer ${getAccessToken() ?? ""}`,
              Accept: "text/event-stream",
            },
            signal: controller.signal,
          });
          if (!response.ok || !response.body) throw new Error(String(response.status));
          attempt = 0;
          const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
          let buffer = "";
          for (;;) {
            const { value, done: end } = await reader.read();
            if (end) break;
            buffer += value;
            let split: number;
            while ((split = buffer.indexOf("\n\n")) >= 0) {
              const frame = buffer.slice(0, split);
              buffer = buffer.slice(split + 2);
              const data = frame.split("\n").find((l) => l.startsWith("data: "));
              if (frame.includes("event: job") && data) {
                const job = JSON.parse(data.slice(6)) as Job;
                client.setQueryData(jobKey(jobId), job);
                if (TERMINAL.has(job.status)) return;
              }
            }
          }
        } catch {
          if (controller.signal.aborted) return;
        }
        attempt += 1;
        await new Promise((r) => setTimeout(r, Math.min(30_000, 1000 * 2 ** attempt)));
      }
    };
    void run();
    return () => controller.abort();
  }, [jobId, status, client]);

  useEffect(() => {
    const job = query.data;
    if (job && TERMINAL.has(job.status) && done.current !== job.id) {
      done.current = job.id;
      onDoneRef.current?.(job);
    }
  }, [query.data]);

  return query;
}

export function isTerminal(job: Job | undefined): boolean {
  return !!job && TERMINAL.has(job.status);
}
