import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import type { Page } from "../../api/types";

type S = components["schemas"];
export type EstimateDetail = S["EstimateDetail"];
export type TaskOut = S["TaskOut"];
export type TaskUpdate = S["TaskUpdate"];
export type TaskCreate = S["TaskCreate"];
export type RoleOut = S["RoleOut"];
export type Seniority = S["Seniority"];
export type JobAccepted = S["JobAccepted"];

export const SENIORITIES: Seniority[] = ["junior", "mid", "senior", "lead", "specialist"];

export const estimateKeys = {
  all: ["estimates"] as const,
  current: (prospectId: string) => ["estimates", "current", prospectId] as const,
  roles: ["estimation", "roles"] as const,
};

/** If-Match value for an entity version (the API's weak ETag). */
export const ifMatch = (version: number) => ({ "If-Match": `W/"${version}"` });

/** Decimals arrive as strings; null money means "commercial estimate pending". */
export function formatMoney(value: string | null | undefined, currency: string): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(Number(value));
}

export function formatNumber(value: string | number, digits = 2): string {
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: digits }).format(Number(value));
}

/** Only the fields whose value differs from the saved row (autosave sends dirty fields only). */
export function dirtyFields<T extends object>(saved: T, edited: Partial<T>): Partial<T> {
  const out: Partial<T> = {};
  for (const key of Object.keys(edited) as (keyof T)[]) {
    if (!sameValue(edited[key], saved[key])) out[key] = edited[key];
  }
  return out;
}

const NUMERIC = /^\s*-?\d+(\.\d+)?\s*$/;

/** "40" equals "40.00" (the API returns Decimals with two places); arrays compare by items. */
function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b)) return a.join(",") === b.join(",");
  if (typeof a === "string" && typeof b === "string" && NUMERIC.test(a) && NUMERIC.test(b)) {
    return Number(a) === Number(b);
  }
  return a === b;
}

export function useCurrentEstimate(prospectId: string) {
  return useQuery({
    queryKey: estimateKeys.current(prospectId),
    queryFn: ({ signal }) =>
      apiRequest<EstimateDetail>(`/prospects/${prospectId}/estimates/current`, { signal }),
  });
}

export function useRoles() {
  return useQuery({
    queryKey: estimateKeys.roles,
    queryFn: ({ signal }) => apiRequest<Page<RoleOut>>("/estimation/roles", { signal }),
    staleTime: 300_000,
  });
}

export function useDraftEstimate(prospectId: string) {
  return useMutation({
    mutationFn: (mode: "auto" | "template") =>
      apiRequest<JobAccepted>(`/prospects/${prospectId}/estimates/draft`, {
        method: "POST",
        json: { mode },
        headers: { "Idempotency-Key": crypto.randomUUID() },
      }),
  });
}

export interface EstimateWrite {
  path: string; // relative to the estimate, e.g. "/tasks/<id>" or ""
  method: "POST" | "PATCH" | "DELETE";
  json?: unknown;
}

/**
 * Every estimate write sends If-Match with the cached version and returns the full,
 * recalculated estimate, which replaces the cache entry (no refetch needed).
 */
export function useEstimateWrite(prospectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ estimate, write }: { estimate: EstimateDetail; write: EstimateWrite }) =>
      apiRequest<EstimateDetail>(`/prospects/${prospectId}/estimates/${estimate.id}${write.path}`, {
        method: write.method,
        json: write.json,
        headers: ifMatch(estimate.version),
      }),
    onSuccess: (estimate) => client.setQueryData(estimateKeys.current(prospectId), estimate),
  });
}
