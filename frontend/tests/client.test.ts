import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiRequest, setAccessToken } from "../src/api/client";

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

describe("apiRequest", () => {
  it("sends auth and request id headers", async () => {
    const fetchMock = mockFetch(200, { ok: true });
    setAccessToken("token-1");
    await apiRequest("/me");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const headers = new Headers(init.headers);
    expect(url).toBe("/api/v1/me");
    expect(headers.get("Authorization")).toBe("Bearer token-1");
    expect(headers.get("X-Request-ID")).toMatch(/^[a-f0-9]{32}$/);
  });

  it("maps the error envelope", async () => {
    mockFetch(404, {
      error: { code: "not_found", message: "Prospect not found", request_id: "r1" },
    });
    await expect(apiRequest("/prospects/x")).rejects.toMatchObject({
      status: 404,
      code: "not_found",
      requestId: "r1",
    });
    await expect(apiRequest("/prospects/x")).rejects.toBeInstanceOf(ApiError);
  });
});
