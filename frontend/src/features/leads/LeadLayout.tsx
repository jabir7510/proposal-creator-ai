import { Suspense } from "react";
import { Link, NavLink, Outlet, useParams } from "react-router";

import { ErrorState, Skeleton, StatusBadge } from "../../components/ui";
import { useLead } from "./api";

const TABS = [
  ["", "Overview"],
  ["documents", "Documents"],
  ["analysis", "Analysis"],
  ["estimate", "Estimate"],
  ["proposal", "Proposal"],
] as const;

/** Lead page shell: header and tabs; each tab is a lazily loaded child route. */
export default function LeadLayout() {
  const { id = "" } = useParams();
  const lead = useLead(id);
  if (lead.isPending) return <Skeleton rows={6} />;
  if (lead.isError) return <ErrorState error={lead.error} onRetry={() => lead.refetch()} />;
  return (
    <section>
      <p>
        <Link to="/leads">← Leads</Link>
      </p>
      <div className="page-head">
        <h1>{lead.data.company_name}</h1>
        <StatusBadge status={lead.data.status} />
      </div>
      <nav className="tabs" aria-label="Lead sections">
        {TABS.map(([path, label]) => (
          <NavLink key={label} to={path ? `/leads/${id}/${path}` : `/leads/${id}`} end>
            {label}
          </NavLink>
        ))}
      </nav>
      <Suspense fallback={<Skeleton rows={5} />}>
        <Outlet />
      </Suspense>
    </section>
  );
}
