import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { sessionKey, signOutLocally, useSession } from "../src/features/auth/session";

function Who() {
  const { data } = useSession();
  return <p>{data ? "signed in" : "signed out"}</p>;
}

it("sign-out updates mounted views and drops other cached data", async () => {
  const client = new QueryClient();
  client.setQueryData(sessionKey, { user: { full_name: "x" } });
  client.setQueryData(["leads", "list"], { items: [1] });
  render(
    <QueryClientProvider client={client}>
      <Who />
    </QueryClientProvider>,
  );
  expect(screen.getByText("signed in")).toBeInTheDocument();
  act(() => signOutLocally(client));
  expect(await screen.findByText("signed out")).toBeInTheDocument();
  expect(client.getQueryData(["leads", "list"])).toBeUndefined();
});
