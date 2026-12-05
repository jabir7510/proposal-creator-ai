import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";

type S = components["schemas"];
export type ApprovalView = S["ApprovalView"];
export type ApprovalEvent = S["ApprovalEventOut"];
export type EmailDelivery = S["EmailDeliveryOut"];
export type EmailDraftIn = S["EmailDraftIn"];
export type EmailSendAccepted = S["EmailSendAccepted"];

export const approvalKeys = {
  all: (proposalId: string) => ["approval", proposalId] as const,
  view: (proposalId: string) => ["approval", proposalId, "view"] as const,
  deliveries: (proposalId: string) => ["approval", proposalId, "deliveries"] as const,
};

const IN_FLIGHT = new Set(["queued", "sending"]);

export function useApprovalView(proposalId: string) {
  return useQuery({
    queryKey: approvalKeys.view(proposalId),
    queryFn: ({ signal }) =>
      apiRequest<ApprovalView>(`/proposals/${proposalId}/approval`, { signal }),
    // Presigned links expire after 5 minutes: refresh well before that.
    staleTime: 60_000,
    refetchInterval: (q) => (IN_FLIGHT.has(q.state.data?.email?.status ?? "") ? 3000 : 240_000),
  });
}

export function useDeliveries(proposalId: string) {
  return useQuery({
    queryKey: approvalKeys.deliveries(proposalId),
    queryFn: ({ signal }) =>
      apiRequest<Page<EmailDelivery>>(`/proposals/${proposalId}/email-deliveries?limit=25`, {
        signal,
      }),
  });
}

function useInvalidate(proposalId: string) {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: approvalKeys.all(proposalId) });
}

export function useSaveDraft(proposalId: string) {
  const invalidate = useInvalidate(proposalId);
  return useMutation({
    mutationFn: (body: EmailDraftIn) =>
      apiRequest<EmailDelivery>(`/proposals/${proposalId}/email-draft`, {
        method: "PUT",
        json: body,
      }),
    onSuccess: invalidate,
  });
}

export type Decision = "submit" | "approve" | "reject";

/** Never optimistic: the page updates only from the server's answer. */
export function useDecision(proposalId: string) {
  const invalidate = useInvalidate(proposalId);
  return useMutation({
    mutationFn: ({ decision, comment }: { decision: Decision; comment?: string }) =>
      apiRequest<ApprovalEvent>(`/proposals/${proposalId}/${decision}`, {
        method: "POST",
        json: { comment: comment?.trim() ? comment.trim() : null },
      }),
    onSettled: invalidate,
  });
}

export function useSendEmail(proposalId: string) {
  const invalidate = useInvalidate(proposalId);
  return useMutation({
    mutationFn: ({ deliveryId, key }: { deliveryId: string; key: string }) =>
      apiRequest<EmailSendAccepted>(
        `/proposals/${proposalId}/email-deliveries/${deliveryId}/send`,
        {
          method: "POST",
          headers: { "Idempotency-Key": key },
        },
      ),
    onSettled: invalidate,
  });
}

export function useCancelEmail(proposalId: string) {
  const invalidate = useInvalidate(proposalId);
  return useMutation({
    mutationFn: (deliveryId: string) =>
      apiRequest<EmailDelivery>(`/proposals/${proposalId}/email-deliveries/${deliveryId}/cancel`, {
        method: "POST",
      }),
    onSettled: invalidate,
  });
}

/** Records the confirmed outcome of an email whose delivery was uncertain. Never resends. */
export function useResolveReview(proposalId: string) {
  const invalidate = useInvalidate(proposalId);
  return useMutation({
    mutationFn: (v: { deliveryId: string; delivered: boolean; note: string }) =>
      apiRequest<EmailDelivery>(
        `/proposals/${proposalId}/email-deliveries/${v.deliveryId}/resolve-review`,
        { method: "POST", json: { delivered: v.delivered, note: v.note } },
      ),
    onSettled: invalidate,
  });
}
