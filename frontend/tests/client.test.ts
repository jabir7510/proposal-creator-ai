import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  apiRequest,
  refreshSession,
  setAccessToken,
  setSessionExpiredHandler,
} from "../src/api/client";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

function installFetch(handler: Handler) {
  const fn = vi.fn(async (url: string, init: RequestInit) => handler(url, init));
  vi.stubGlobal("fetch", fn);
  return fn;
}

beforeEach(() => {
  document.cookie = "pa_csrf=csrf-1";
});

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
  setSessionExpiredHandler(() => undefined);
});

describe("apiRequest", () => {
  it("sends auth and request id headers", async () => {
    const fetchMock = installFetch(() => json(200, { ok: true }));
    setAccessToken("token-1");
    await apiRequest("/me");
    const [url, init] = fetchMock.mock.calls[0]!;
    const headers = new Headers(init.headers);
    expect(url).toBe("/api/v1/me");
    expect(headers.get("Authorization")).toBe("Bearer token-1");
    expect(headers.get("X-Request-ID")).toMatch(/^[a-f0-9]{32}$/);
  });

  it("maps the error envelope and 422 field errors", async () => {
    installFetch(() =>
      json(422, {
        error: {
          code: "validation_error",
          message: "Request validation failed",
          request_id: "r1",
          details: [{ field: "body.website", message: "must use http or https" }],
        },
      }),
    );
    const error = (await apiRequest("/prospects").catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.requestId).toBe("r1");
    expect(error.fieldErrors).toEqual({ website: "must use http or https" });
  });

  it("maps network failures and non-JSON responses", async () => {
    installFetch(() => {
      throw new TypeError("Failed to fetch");
    });
    await expect(apiRequest("/me")).rejects.toMatchObject({ code: "network_error", status: 0 });
    installFetch(() => new Response("<html>bad gateway</html>", { status: 502 }));
    await expect(apiRequest("/me")).rejects.toMatchObject({ code: "http_error", status: 502 });
  });

  it("refreshes once for concurrent 401s and retries each request once", async () => {
    let refreshes = 0;
    installFetch(async (url, init) => {
      if (url.endsWith("/auth/refresh")) {
        refreshes += 1;
        await new Promise((r) => setTimeout(r, 10));
        return json(200, { access_token: "new", expires_in: 1800, me: {} });
      }
      const auth = new Headers(init.headers).get("Authorization");
      return auth === "Bearer new"
        ? json(200, { ok: true })
        : json(401, { error: { code: "x", message: "x" } });
    });
    setAccessToken("expired");
    const results = await Promise.all([apiRequest("/a"), apiRequest("/b"), apiRequest("/c")]);
    expect(results).toEqual([{ ok: true }, { ok: true }, { ok: true }]);
    expect(refreshes).toBe(1);
  });

  it("signs out when refresh fails, without looping", async () => {
    const expired = vi.fn();
    setSessionExpiredHandler(expired);
    const fetchMock = installFetch(() =>
      json(401, { error: { code: "x", message: "Session expired" } }),
    );
    setAccessToken("expired");
    await expect(apiRequest("/me")).rejects.toMatchObject({ status: 401 });
    expect(expired).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2); // original + one refresh, no retry loop
  });

  it("does not refresh without a CSRF cookie", async () => {
    document.cookie = "pa_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    const fetchMock = installFetch(() => json(200, {}));
    expect(await refreshSession()).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
