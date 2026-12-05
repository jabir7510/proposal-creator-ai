import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { ApiError, apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";

type S = components["schemas"];
export type AnalysisLatest = S["AnalysisLatest"];
export type AnalysisRun = S["AnalysisRunOut"];
export type AnalysisSummary = S["AnalysisSummary"];
export type Claim = S["Claim"];
export type EvidenceRef = S["EvidenceRef"];
export type Fit = S["FitOut"];
export type Requirement = S["RequirementOut"];
export type RequirementUpdate = S["RequirementUpdate"];
export type RequirementPriority = S["RequirementPriority"];
export type Evidence = S["EvidenceOut"];
export type JobAccepted = S["JobAccepted"];

/** Shape of `AnalysisLatest.profile` (stored as JSON; validated server side). */
export interface ProfileClaim {
  text: string;
  basis: string;
  evidence_ids?: string[];
}
export interface ProfileField {
  name: string;
  value: string;
  basis: "fact" | "inference";
  evidence_ids?: string[];
  confidence: number;
}
export interface Profile {
  company_summary?: ProfileClaim[];
  fields?: ProfileField[];
  pain_points?: ProfileClaim[];
  objectives?: ProfileClaim[];
  missing_information?: string[];
}

export const analysisKeys = {
  all: (prospectId: string) => ["analysis", prospectId] as const,
  latest: (prospectId: string) => ["analysis", prospectId, "latest"] as const,
  requirements: (prospectId: string) => ["analysis", prospectId, "requirements"] as const,
  evidence: (id: string) => ["evidence", id] as const,
};

/** Latest run for a lead; `null` when analysis has never run (404 `no_analysis`). */
export function useAnalysisLatest(prospectId: string) {
  return useQuery({
    queryKey: analysisKeys.latest(prospectId),
    queryFn: async ({ signal }) => {
      try {
        return await apiRequest<AnalysisLatest>(`/prospects/${prospectId}/analysis/latest`, {
          signal,
        });
      } catch (error) {
        if (error instanceof ApiError && error.code === "no_analysis") return null;
        throw error;
      }
    },
  });
}

export function useRequirements(prospectId: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: analysisKeys.requirements(prospectId),
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: "25" });
      if (pageParam) params.set("cursor", pageParam);
      return apiRequest<Page<Requirement>>(`/prospects/${prospectId}/requirements?${params}`, {
        signal,
      });
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useRunAnalysis(prospectId: string) {
  return useMutation({
    mutationFn: () =>
      apiRequest<JobAccepted>(`/prospects/${prospectId}/analysis-runs`, {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
  });
}

/** Saves a requirement with If-Match; no optimistic update, the server response is the truth. */
export function useUpdateRequirement(prospectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ req, body }: { req: Requirement; body: RequirementUpdate }) =>
      apiRequest<Requirement>(`/requirements/${req.id}`, {
        method: "PATCH",
        json: body,
        headers: { "If-Match": `W/"${req.version}"` },
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: analysisKeys.requirements(prospectId) }),
    onError: (error) => {
      // Stale version or wrong state: reload so the user sees what changed.
      if (error instanceof ApiError && (error.status === 412 || error.status === 409)) {
        void client.invalidateQueries({ queryKey: analysisKeys.requirements(prospectId) });
      }
    },
  });
}

export function useEvidence(id: string | null) {
  return useQuery({
    queryKey: analysisKeys.evidence(id ?? "none"),
    queryFn: ({ signal }) => apiRequest<Evidence>(`/evidence/${id}`, { signal }),
    enabled: !!id,
    staleTime: Infinity, // evidence rows are immutable
  });
}
