import { Suspense } from "react";
import { NavLink, Outlet } from "react-router";

import { ErrorBoundary } from "../components/ErrorBoundary";
import { Skeleton } from "../components/ui";
import { useCan, useLogout, useSession } from "../features/auth/session";

export function Layout() {
  const { data: me } = useSession();
  const logout = useLogout();
  const isAdmin = useCan("user:manage");
  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">
          <span className="brand-a">A</span>Insurtech <span className="muted">Proposal AI</span>
        </span>
        <nav aria-label="Main">
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/leads">Leads</NavLink>
          <NavLink to="/admin/capabilities">Capabilities</NavLink>
          {isAdmin && <NavLink to="/admin/rate-cards">Rate cards</NavLink>}
          {isAdmin && <NavLink to="/admin/users">Users</NavLink>}
        </nav>
        <div className="user">
          <span>
            {me?.user.full_name} <span className="muted small">({me?.role})</span>
          </span>
          <button type="button" className="link" onClick={() => logout.mutate()}>
            Sign out
          </button>
        </div>
      </header>
      <p className="demo-banner">
        Demonstration system — subject to AInsurtech review and approval. Use synthetic data only.
      </p>
      <main className="content">
        <ErrorBoundary>
          <Suspense fallback={<Skeleton rows={5} />}>
            <Outlet />
          </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}
