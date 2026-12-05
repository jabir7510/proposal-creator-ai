import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type {
  ContactIn,
  ContactOut,
  DashboardSummary,
  Page,
  ProspectCreate,
  ProspectDetail,
  ProspectSummary,
  ProspectUpdate,
} from "../../api/types";

export const leadKeys = {
  all: ["leads"] as const,
  list: (filters: { q: string; status: string }) => ["leads", "list", filters] as const,
  detail: (id: string) => ["leads", "detail", id] as const,
  dashboard: ["dashboard"] as const,
};

export function useLeadList(filters: { q: string; status: string }) {
  return useInfiniteQuery({
    queryKey: leadKeys.list(filters),
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "25" });
      if (filters.q) params.set("q", filters.q);
      if (filters.status) params.set("status", filters.status);
      if (pageParam) params.set("cursor", pageParam);
      return apiRequest<Page<ProspectSummary>>(`/prospects?${params}`, { signal });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

export function fetchLead(id: string, signal?: AbortSignal) {
  return apiRequest<ProspectDetail>(`/prospects/${id}`, { signal });
}

export function useLead(id: string) {
  return useQuery({
    queryKey: leadKeys.detail(id),
    queryFn: ({ signal }) => fetchLead(id, signal),
  });
}

export function useDashboard() {
  return useQuery({
    queryKey: leadKeys.dashboard,
    queryFn: ({ signal }) => apiRequest<DashboardSummary>("/dashboard/summary", { signal }),
  });
}

export function useCreateLead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ProspectCreate) =>
      apiRequest<ProspectDetail>("/prospects", { method: "POST", json: body }),
    onSuccess: (lead) => {
      client.setQueryData(leadKeys.detail(lead.id), lead);
      void client.invalidateQueries({ queryKey: ["leads", "list"] });
      void client.invalidateQueries({ queryKey: leadKeys.dashboard });
    },
  });
}

export function useUpdateLead(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ version, body }: { version: number; body: ProspectUpdate }) =>
      apiRequest<ProspectDetail>(`/prospects/${id}`, {
        method: "PATCH",
        json: body,
        headers: { "If-Match": `W/"${version}"` },
      }),
    onSuccess: (lead) => {
      client.setQueryData(leadKeys.detail(id), lead);
      void client.invalidateQueries({ queryKey: ["leads", "list"] });
      void client.invalidateQueries({ queryKey: leadKeys.dashboard });
    },
  });
}

export function useAddContact(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ContactIn) =>
      apiRequest<ContactOut>(`/prospects/${id}/contacts`, { method: "POST", json: body }),
    onSuccess: () => client.invalidateQueries({ queryKey: leadKeys.detail(id) }),
  });
}
