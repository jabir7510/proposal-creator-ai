import { Link } from "react-router";

import {
  Empty,
  ErrorState,
  Skeleton,
  StatusBadge,
  formatDate,
  statusLabel,
} from "../../components/ui";
import { useDashboard } from "../leads/api";

export default function DashboardPage() {
  const { data, isPending, isError, error, refetch } = useDashboard();
  if (isPending) return <Skeleton rows={4} />;
  if (isError) return <ErrorState error={error} onRetry={() => refetch()} />;
  const counts = Object.entries(data.prospects_by_status);
  return (
    <section>
      <h1>Dashboard</h1>
      <div className="stats">
        <div className="stat">
          <span className="stat-value">{data.total_prospects}</span>
          <span className="stat-label">Leads</span>
        </div>
        {counts.map(([status, count]) => (
          <div className="stat" key={status}>
            <span className="stat-value">{count}</span>
            <span className="stat-label">{statusLabel(status)}</span>
          </div>
        ))}
      </div>
      <h2>Recent leads</h2>
      {data.recent_prospects.length === 0 ? (
        <Empty>
          No leads yet. <Link to="/leads/new">Create the first one</Link>.
        </Empty>
      ) : (
        <ul className="recent">
          {data.recent_prospects.map((p) => (
            <li key={p.id}>
              <Link to={`/leads/${p.id}`}>{p.company_name}</Link> <StatusBadge status={p.status} />
              <span className="muted small"> · {formatDate(p.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
