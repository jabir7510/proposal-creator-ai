import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";

import { ApiError, apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";

type S = components["schemas"];
export type Capability = S["CapabilityOut"];
export type CapabilityStatus = S["CapabilityStatus"];
export type CapabilityReview = S["CapabilityReview"];
export type JobAccepted = S["JobAccepted"];

export const catalogKeys = {
  all: ["catalog"] as const,
  lists: ["catalog", "list"] as const,
  list: (status: string) => ["catalog", "list", { status }] as const,
};

export function useCapabilities(status: CapabilityStatus | "") {
  return useInfiniteQuery({
    queryKey: catalogKeys.list(status),
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "25" });
      if (status) params.set("status", status);
      if (pageParam) params.set("cursor", pageParam);
      return apiRequest<Page<Capability>>(`/admin/capabilities?${params}`, { signal });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

/** Approve or reject a draft with If-Match; never optimistic (approval is not reversible). */
export function useReviewCapability() {
  const client = useQueryClient();
  const refresh = () => client.invalidateQueries({ queryKey: catalogKeys.lists });
  return useMutation({
    mutationFn: ({ cap, body }: { cap: Capability; body: CapabilityReview }) =>
      apiRequest<Capability>(`/admin/capabilities/${cap.id}/review`, {
        method: "POST",
        json: body,
        headers: { "If-Match": `W/"${cap.version}"` },
      }),
    onSuccess: refresh,
    onError: (error) => {
      if (error instanceof ApiError && (error.status === 409 || error.status === 412)) {
        void refresh();
      }
    },
  });
}

export function useImportCatalogue() {
  return useMutation({
    mutationFn: () =>
      apiRequest<JobAccepted>("/admin/capabilities/import-jobs", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
  });
}

export function useScrapeCatalogue() {
  return useMutation({
    mutationFn: (body: { base_url?: string; update_existing?: boolean } = {}) =>
      apiRequest<JobAccepted>("/admin/capabilities/scrape-jobs", {
        method: "POST",
        json: body,
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
  });
}
