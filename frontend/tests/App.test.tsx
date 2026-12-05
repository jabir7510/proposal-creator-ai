import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App, createQueryClient } from "../src/app/App";

afterEach(() => vi.unstubAllGlobals());

it("shows service status and the demo label", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ status: "ok", checks: {} }), { status: 200 })),
  );
  render(<App client={createQueryClient()} />);
  expect(screen.getByText(/subject to AInsurtech review/)).toBeInTheDocument();
  expect(await screen.findByText("Services: ok")).toBeInTheDocument();
});
