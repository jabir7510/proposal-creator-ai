/** The single place that talks to the backend: auth header, request IDs and error mapping. */

export interface ApiErrorBody {
  code: string;
  message: string;
  request_id?: string | null;
  details?: unknown;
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
}

let accessToken: string | null = null;

/** Tokens live in memory only, never in localStorage. */
export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export interface RequestOptions extends Omit<RequestInit, "body"> {
  json?: unknown;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { json, headers, ...init } = options;
  const finalHeaders = new Headers(headers);
  finalHeaders.set("X-Request-ID", crypto.randomUUID().replaceAll("-", ""));
  if (accessToken) finalHeaders.set("Authorization", `Bearer ${accessToken}`);
  if (json !== undefined) finalHeaders.set("Content-Type", "application/json");

  const response = await fetch(`/api/v1${path}`, {
    ...init,
    headers: finalHeaders,
    credentials: "same-origin",
    body: json === undefined ? undefined : JSON.stringify(json),
  });
  if (response.status === 204) return undefined as T;
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = (body as { error?: ApiErrorBody } | null)?.error;
    throw new ApiError(
      response.status,
      error ?? { code: "http_error", message: response.statusText },
    );
  }
  return body as T;
}
