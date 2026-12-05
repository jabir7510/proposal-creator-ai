import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest, csrfHeader, refreshSession, setAccessToken } from "../../api/client";
import type { Me, Permission, TokenOut } from "../../api/types";

export const sessionKey = ["session"] as const;

/**
 * Drops the token and every cached server response except the session entry, which is set to
 * null in place. Clearing the whole cache would detach mounted observers from the session query,
 * leaving the signed-in view on screen.
 */
export function signOutLocally(client: QueryClient): void {
  setAccessToken(null);
  client.setQueryData(sessionKey, null);
  client.removeQueries({ predicate: (q) => q.queryKey[0] !== sessionKey[0] });
}

/** Restores a session from the refresh cookie on page load. Returns null when signed out. */
export function useSession() {
  return useQuery({
    queryKey: sessionKey,
    queryFn: async () => ((await refreshSession())?.me as Me | undefined) ?? null,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
  });
}

export function useCan(permission: Permission): boolean {
  const { data } = useSession();
  return !!data?.permissions.includes(permission);
}

export function useLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string }) =>
      apiRequest<TokenOut>("/auth/login", { method: "POST", json: body, noRefresh: true }),
    onSuccess: (tokens) => {
      setAccessToken(tokens.access_token);
      client.setQueryData(sessionKey, tokens.me);
    },
  });
}

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<void>("/auth/logout", { method: "POST", headers: csrfHeader(), noRefresh: true }),
    onSettled: () => signOutLocally(client),
  });
}
