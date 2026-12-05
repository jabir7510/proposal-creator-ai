import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";
import { uploadToPresignedUrl } from "../../api/upload";
import type { Job } from "../../hooks/useJobProgress";

type S = components["schemas"];
export type DocumentOut = S["DocumentOut"];
export type CrawlPageOut = S["CrawlPageOut"];
export type JobAccepted = S["JobAccepted"];
type PresignResponse = S["PresignResponse"];

export const ALLOWED_EXTENSIONS = [".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".txt"];
/** Mirrors the server default (UPLOAD_MAX_BYTES); the server re-checks everything. */
export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;

export const documentKeys = {
  all: (prospectId: string) => ["documents", prospectId] as const,
  list: (prospectId: string) => ["documents", prospectId, "list"] as const,
  crawlPages: (prospectId: string, jobId: string | null) =>
    ["documents", prospectId, "crawl-pages", jobId ?? "all"] as const,
  crawlJobs: (prospectId: string) => ["documents", prospectId, "crawl-jobs"] as const,
};

export function useDocuments(prospectId: string) {
  return useInfiniteQuery({
    queryKey: documentKeys.list(prospectId),
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "25" });
      if (pageParam) params.set("cursor", pageParam);
      return apiRequest<Page<DocumentOut>>(`/prospects/${prospectId}/documents?${params}`, {
        signal,
      });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

export function useDeleteDocument(prospectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (documentId: string) =>
      apiRequest<JobAccepted>(`/prospects/${prospectId}/documents/${documentId}`, {
        method: "DELETE",
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: documentKeys.list(prospectId) }),
  });
}

export function useDownloadDocument(prospectId: string) {
  return useMutation({
    mutationFn: (documentId: string) =>
      apiRequest<{ url: string }>(`/prospects/${prospectId}/documents/${documentId}/download-url`, {
        method: "POST",
      }),
    // The URL is short-lived and serves the file as an attachment, so the page stays put.
    onSuccess: ({ url }) => window.location.assign(url),
  });
}

/**
 * Presign -> direct PUT to storage (XHR: progress and abort; no bearer token) -> complete.
 * The Idempotency-Key makes a retried completion safe.
 */
export async function uploadDocument(
  prospectId: string,
  file: File,
  onProgress: (percent: number) => void,
  signal: AbortSignal,
): Promise<JobAccepted> {
  const presign = await apiRequest<PresignResponse>(`/prospects/${prospectId}/uploads/presign`, {
    method: "POST",
    json: { filename: file.name, size_bytes: file.size },
    signal,
  });
  await uploadToPresignedUrl(
    presign.upload_url,
    file,
    presign.headers["Content-Type"] ?? "application/octet-stream",
    onProgress,
    signal,
  );
  return apiRequest<JobAccepted>(`/prospects/${prospectId}/uploads/complete`, {
    method: "POST",
    json: { document_id: presign.document_id },
    headers: { "Idempotency-Key": crypto.randomUUID() },
    signal,
  });
}

export function useCrawlJobs(prospectId: string) {
  return useQuery({
    queryKey: documentKeys.crawlJobs(prospectId),
    queryFn: async ({ signal }) => {
      const page = await apiRequest<Page<Job>>(`/prospects/${prospectId}/jobs?limit=50`, {
        signal,
      });
      return page.items.filter((j) => j.job_type === "website_crawl");
    },
  });
}

export function useStartCrawl(prospectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<JobAccepted>(`/prospects/${prospectId}/crawl-jobs`, {
        method: "POST",
        json: {},
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: documentKeys.crawlJobs(prospectId) }),
  });
}

export function useCrawlPages(prospectId: string, jobId: string | null) {
  return useInfiniteQuery({
    queryKey: documentKeys.crawlPages(prospectId, jobId),
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "25" });
      if (jobId) params.set("job_id", jobId);
      if (pageParam) params.set("cursor", pageParam);
      return apiRequest<Page<CrawlPageOut>>(`/prospects/${prospectId}/crawl-pages?${params}`, {
        signal,
      });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: jobId !== null,
    placeholderData: keepPreviousData,
  });
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
