import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";

type S = components["schemas"];
export type ProposalOut = S["ProposalOut"];
export type ProposalDetail = S["ProposalDetail"];
export type ProposalContent = S["ProposalContent"];
export type Claim = S["Claim"];
export type EvidenceRef = S["EvidenceRef"];
export type Estimate = S["EstimateResult"];
export type RevisionSummary = S["RevisionSummary"];
export type ArtifactSet = S["ArtifactSet"];
export type ArtifactOut = S["ArtifactOut"];
export type DraftEdit = S["ProposalDraftEdit"];
export type JobAccepted = S["JobAccepted"];

export const proposalKeys = {
  all: ["proposals"] as const,
  forLead: (leadId: string) => ["proposals", "lead", leadId] as const,
  detail: (id: string) => ["proposals", "detail", id] as const,
  revisions: (id: string) => ["proposals", "revisions", id] as const,
  artifacts: (id: string, revision: number) => ["proposals", "artifacts", id, revision] as const,
};

/** Presigned URLs live 5 minutes; treat them as stale well before that. */
const ARTIFACT_STALE_MS = 3 * 60_000;

export function useLeadProposals(leadId: string) {
  return useQuery({
    queryKey: proposalKeys.forLead(leadId),
    queryFn: ({ signal }) =>
      apiRequest<Page<ProposalOut>>(`/prospects/${leadId}/proposals?limit=25`, { signal }),
  });
}

export function useProposal(id: string | null) {
  return useQuery({
    queryKey: proposalKeys.detail(id ?? "none"),
    queryFn: ({ signal }) => apiRequest<ProposalDetail>(`/proposals/${id}`, { signal }),
    enabled: !!id,
  });
}

export function useRevisions(id: string) {
  return useQuery({
    queryKey: proposalKeys.revisions(id),
    queryFn: ({ signal }) =>
      apiRequest<Page<RevisionSummary>>(`/proposals/${id}/revisions?limit=50`, { signal }),
  });
}

export function useArtifacts(id: string, revision: number) {
  return useQuery({
    queryKey: proposalKeys.artifacts(id, revision),
    queryFn: ({ signal }) =>
      apiRequest<ArtifactSet>(`/proposals/${id}/artifacts?revision_number=${revision}`, {
        signal,
      }),
    staleTime: ARTIFACT_STALE_MS,
    gcTime: ARTIFACT_STALE_MS,
    refetchInterval: ARTIFACT_STALE_MS,
    placeholderData: keepPreviousData,
  });
}

export function useCreateProposal(leadId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<ProposalDetail>(`/prospects/${leadId}/proposals`, { method: "POST", json: {} }),
    onSuccess: (proposal) => {
      client.setQueryData(proposalKeys.detail(proposal.id), proposal);
      void client.invalidateQueries({ queryKey: proposalKeys.forLead(leadId) });
    },
  });
}

export function useEditDraft(proposal: ProposalDetail) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: DraftEdit) =>
      apiRequest<ProposalDetail>(`/proposals/${proposal.id}/draft`, {
        method: "PATCH",
        json: body,
        headers: { "If-Match": `W/"${proposal.version}"` },
      }),
    onSuccess: (updated) => {
      client.setQueryData(proposalKeys.detail(updated.id), updated);
      void client.invalidateQueries({ queryKey: proposalKeys.revisions(updated.id) });
      void client.invalidateQueries({ queryKey: proposalKeys.forLead(updated.prospect_id) });
    },
  });
}

export function useRender(proposalId: string) {
  return useMutation({
    mutationFn: (revision: number) =>
      apiRequest<JobAccepted>(`/proposals/${proposalId}/generate-artifacts`, {
        method: "POST",
        json: { revision_number: revision },
        // A fresh key per click: a network retry of this request replays, a new click renders.
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
  });
}
