import { useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useEffect, useState } from "react";
import { Link } from "react-router";

import {
  Empty,
  ErrorState,
  Skeleton,
  StatusBadge,
  formatDate,
  statusLabel,
} from "../../components/ui";
import { useCan } from "../auth/session";
import { fetchLead, leadKeys, useLeadList } from "./api";

const STATUSES = [
  "new",
  "qualified",
  "in_analysis",
  "analysis_ready",
  "proposal_in_progress",
  "proposal_sent",
  "closed_won",
  "closed_lost",
  "archived",
];

function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

export default function LeadsPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const q = useDeferredValue(useDebounced(search.trim(), 300));
  const list = useLeadList({ q, status });
  const canCreate = useCan("prospect:write");
  const client = useQueryClient();
  const prefetch = (id: string) =>
    client.prefetchQuery({
      queryKey: leadKeys.detail(id),
      queryFn: ({ signal }) => fetchLead(id, signal),
    });
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section>
      <div className="page-head">
        <h1>Leads</h1>
        {canCreate && (
          <Link className="button primary" to="/leads/new">
            New lead
          </Link>
        )}
      </div>
      <div className="filters">
        <label>
          <span className="sr-only">Search company</span>
          <input
            type="search"
            placeholder="Search company…"
            value={search}
            maxLength={100}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <label>
          <span className="sr-only">Status</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {statusLabel(s)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {list.isPending ? (
        <Skeleton rows={6} />
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => list.refetch()} />
      ) : rows.length === 0 ? (
        <Empty>{q || status ? "No leads match these filters." : "No leads yet."}</Empty>
      ) : (
        <>
          <table className="table" aria-busy={list.isFetching}>
            <thead>
              <tr>
                <th>Company</th>
                <th>Industry</th>
                <th>Source</th>
                <th>Status</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => (
                <tr key={p.id}>
                  <td>
                    <Link to={`/leads/${p.id}`} onMouseEnter={() => prefetch(p.id)}>
                      {p.company_name}
                    </Link>
                  </td>
                  <td>{p.industry ?? "—"}</td>
                  <td>{p.lead_source === "chatbot" ? "Chat" : "Manual"}</td>
                  <td>
                    <StatusBadge status={p.status} />
                  </td>
                  <td>{formatDate(p.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {list.hasNextPage && (
            <button
              type="button"
              onClick={() => list.fetchNextPage()}
              disabled={list.isFetchingNextPage}
            >
              {list.isFetchingNextPage ? "Loading…" : "Load more"}
            </button>
          )}
        </>
      )}
    </section>
  );
}
