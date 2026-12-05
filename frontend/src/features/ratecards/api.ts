import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";
import { ifMatch } from "../estimate/api";

type S = components["schemas"];
export type RateCardSummary = S["RateCardSummary"];
export type RateCardDetail = S["RateCardDetail"];
export type RateCardCreate = S["RateCardCreate"];
export type RateCardUpdate = S["RateCardUpdate"];

export const rateCardKeys = {
  all: ["rate-cards"] as const,
  list: ["rate-cards", "list"] as const,
  detail: (id: string) => ["rate-cards", "detail", id] as const,
};

export function useRateCards() {
  return useQuery({
    queryKey: rateCardKeys.list,
    queryFn: ({ signal }) =>
      apiRequest<Page<RateCardSummary>>("/admin/rate-cards?limit=100", { signal }),
    placeholderData: keepPreviousData,
  });
}

export function useRateCard(id: string | null) {
  return useQuery({
    queryKey: rateCardKeys.detail(id ?? "none"),
    queryFn: ({ signal }) => apiRequest<RateCardDetail>(`/admin/rate-cards/${id}`, { signal }),
    enabled: !!id,
  });
}

export type RateCardAction =
  | { kind: "create"; body: RateCardCreate }
  | { kind: "update"; card: RateCardDetail; body: RateCardUpdate }
  | { kind: "approve" | "retire" | "delete"; card: RateCardDetail }
  | { kind: "new-version"; card: RateCardDetail };

function run(action: RateCardAction): Promise<RateCardDetail | undefined> {
  switch (action.kind) {
    case "create":
      return apiRequest<RateCardDetail>("/admin/rate-cards", { method: "POST", json: action.body });
    case "update":
      return apiRequest<RateCardDetail>(`/admin/rate-cards/${action.card.id}`, {
        method: "PATCH",
        json: action.body,
        headers: ifMatch(action.card.version),
      });
    case "new-version":
      return apiRequest<RateCardDetail>(`/admin/rate-cards/${action.card.id}/new-version`, {
        method: "POST",
      });
    case "delete":
      return apiRequest<undefined>(`/admin/rate-cards/${action.card.id}`, {
        method: "DELETE",
        headers: ifMatch(action.card.version),
      });
    default:
      return apiRequest<RateCardDetail>(`/admin/rate-cards/${action.card.id}/${action.kind}`, {
        method: "POST",
        headers: ifMatch(action.card.version),
      });
  }
}

export function useRateCardAction(onDone: (card: RateCardDetail | undefined) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: (card) => {
      if (card) client.setQueryData(rateCardKeys.detail(card.id), card);
      // Approving one card can retire another, and estimates may now be outdated.
      void client.invalidateQueries({ queryKey: rateCardKeys.list });
      void client.invalidateQueries({ queryKey: ["estimates"] });
      onDone(card);
    },
  });
}
