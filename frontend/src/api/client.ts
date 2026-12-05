/**
 * The only module that talks to the backend: auth header, refresh, request IDs, timeouts and
 * error mapping. Access tokens live in memory only.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  request_id?: string | null;
  details?: { field: string; message: string }[] | unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string | null;
  readonly details?: unknown;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.code;
    this.requestId = body.request_id;
    this.details = body.details;
  }

  get fieldErrors(): Record<string, string> {
    if (!Array.isArray(this.details)) return {};
    const out: Record<string, string> = {};
    for (const d of this.details as { field?: string; message?: string }[]) {
      if (d.field && d.message) out[d.field.replace(/^body\./, "")] = d.message;
    }
    return out;
  }
}

const DEFAULT_TIMEOUT_MS = 20_000;
let accessToken: string | null = null;
let onSessionExpired: () => void = () => undefined;

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function getAccessToken(): string | null {
  return accessToken;
}

export function setSessionExpiredHandler(handler: () => void): void {
  onSessionExpired = handler;
}

function readCookie(name: string): string | null {
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : null;
}

export interface RequestOptions extends Omit<RequestInit, "body"> {
  json?: unknown;
  timeoutMs?: number;
  /** Internal: skip the refresh-and-retry step. */
  noRefresh?: boolean;
}

async function send(path: string, options: RequestOptions): Promise<Response> {
  const { json, headers, timeoutMs = DEFAULT_TIMEOUT_MS, signal, noRefresh: _n, ...init } = options;
  const finalHeaders = new Headers(headers);
  finalHeaders.set("X-Request-ID", crypto.randomUUID().replaceAll("-", ""));
  if (accessToken && !finalHeaders.has("Authorization")) {
    finalHeaders.set("Authorization", `Bearer ${accessToken}`);
  }
  if (json !== undefined) finalHeaders.set("Content-Type", "application/json");
  const signals = [AbortSignal.timeout(timeoutMs), ...(signal ? [signal] : [])];
  try {
    return await fetch(`/api/v1${path}`, {
      ...init,
      headers: finalHeaders,
      credentials: "same-origin",
      signal: AbortSignal.any(signals),
      body: json === undefined ? undefined : JSON.stringify(json),
    });
  } catch (error) {
    if (signal?.aborted) throw error; // caller cancelled: let TanStack Query handle it
    const timedOut = error instanceof DOMException && error.name === "TimeoutError";
    throw new ApiError(0, {
      code: timedOut ? "timeout" : "network_error",
      message: timedOut ? "The server took too long to respond." : "Cannot reach the server.",
    });
  }
}

async function parse<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = (body as { error?: ApiErrorBody } | null)?.error;
    throw new ApiError(
      response.status,
      error ?? { code: "http_error", message: `Unexpected response (${response.status})` },
    );
  }
  if (body === null)
    throw new ApiError(response.status, { code: "invalid_response", message: "Invalid response" });
  return body as T;
}

export interface TokenResponse {
  access_token: string;
  expires_in: number;
  me: unknown;
}

let refreshInFlight: Promise<TokenResponse | null> | null = null;

async function doRefresh(): Promise<TokenResponse | null> {
  const csrf = readCookie("pa_csrf");
  if (!csrf) return null;
  const response = await send("/auth/refresh", {
    method: "POST",
    headers: { "X-CSRF-Token": csrf, Authorization: "" },
  });
  if (!response.ok) return null;
  const tokens = await parse<TokenResponse>(response);
  accessToken = tokens.access_token;
  return tokens;
}

/**
 * Single-flight per tab, and serialised across tabs with the Web Locks API: two refreshes with
 * the same cookie would look like token theft and revoke the session.
 */
export function refreshSession(): Promise<TokenResponse | null> {
  if (refreshInFlight) return refreshInFlight;
  const run: Promise<TokenResponse | null> = navigator.locks
    ? new Promise((resolve, reject) => {
        // The lock is held until the refresh settles.
        void navigator.locks.request("pa-refresh", () => doRefresh().then(resolve, reject));
      })
    : doRefresh();
  const flight = run.finally(() => {
    refreshInFlight = null;
  });
  refreshInFlight = flight;
  return flight;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const tokenUsed = accessToken;
  let response = await send(path, options);
  if (response.status === 401 && !options.noRefresh && tokenUsed) {
    // Another request may already have refreshed; only refresh if the token is unchanged.
    const ok = accessToken !== tokenUsed || (await refreshSession()) !== null;
    if (!ok) {
      accessToken = null;
      onSessionExpired();
    } else {
      response = await send(path, options);
    }
  }
  return parse<T>(response);
}

export function csrfHeader(): Record<string, string> {
  const csrf = readCookie("pa_csrf");
  return csrf ? { "X-CSRF-Token": csrf } : {};
}
