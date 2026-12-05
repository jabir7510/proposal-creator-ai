import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";

import { apiRequest } from "../api/client";

interface Health {
  status: string;
  checks: Record<string, string>;
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { staleTime: 30_000, gcTime: 300_000, retry: 1 } },
  });
}

function SystemStatus() {
  const { data, isPending, isError } = useQuery({
    queryKey: ["health", "ready"],
    queryFn: ({ signal }) => apiRequest<Health>("/health/ready", { signal }),
    retry: false,
  });
  if (isPending) return <p>Checking services…</p>;
  if (isError) return <p role="alert">Services unavailable</p>;
  return <p>Services: {data.status}</p>;
}

export function App({ client = createQueryClient() }: { client?: QueryClient }) {
  return (
    <QueryClientProvider client={client}>
      <main>
        <h1>AInsurtech Proposal AI</h1>
        <p>Demonstration system — subject to AInsurtech review and approval.</p>
        <SystemStatus />
      </main>
    </QueryClientProvider>
  );
}
