import { Suspense } from "react";
import { Link, Outlet, useLocation, useParams } from "react-router";

import { ErrorState, Skeleton, StatusBadge } from "../../components/ui";
import { guideKeyFor } from "../guide/content";
import { WorkflowSteps } from "../guide/WorkflowSteps";
import { useLead } from "./api";

/** Lead page shell: header and workflow steps; each step is a lazily loaded child route. */
export default function LeadLayout() {
  const { id = "" } = useParams();
  const { pathname } = useLocation();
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
      <nav aria-label="Lead workflow">
        <WorkflowSteps
          leadId={id}
          status={lead.data.status}
          current={guideKeyFor(pathname) ?? "overview"}
        />
      </nav>
      <Suspense fallback={<Skeleton rows={5} />}>
        <Outlet />
      </Suspense>
    </section>
  );
}
