import { Suspense } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { ErrorBoundary } from "../components/ErrorBoundary";
import { Skeleton } from "../components/ui";
import { useCan, useLogout, useSession } from "../features/auth/session";
import { CurrencySelect } from "../features/currency/CurrencyControls";
import { guideKeyFor } from "../features/guide/content";
import { InfoButton } from "../features/guide/InfoButton";

export function Layout() {
  const { data: me } = useSession();
  const logout = useLogout();
  const isAdmin = useCan("user:manage");
  const guideKey = guideKeyFor(useLocation().pathname);
  const initials = (me?.user.full_name ?? "")
    .split(" ")
    .map((w) => w[0])
    .slice(0, 2)
    .join("");
  return (
    <div className="shell">
      <header className="sidebar">
        <span className="brand">
          <span className="brand-a">A</span>Insurtech <span className="brand-sub">Proposal AI</span>
        </span>
        <nav aria-label="Main">
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/leads">Leads</NavLink>
          <NavLink to="/admin/capabilities">Capabilities</NavLink>
          {isAdmin && <NavLink to="/admin/rate-cards">Rate cards</NavLink>}
          {isAdmin && <NavLink to="/admin/users">Users</NavLink>}
          <NavLink to="/guide">Guide</NavLink>
        </nav>
        <CurrencySelect />
        <div className="user">
          <span className="avatar" aria-hidden="true">
            {initials}
          </span>
          <span className="user-name">
            {me?.user.full_name}{" "}
            <span className="user-role">
              {me?.role === "super_admin" ? "Super Admin" : "Staff"}
            </span>
          </span>
          <button type="button" className="link" onClick={() => logout.mutate()}>
            Sign out
          </button>
        </div>
      </header>
      <main className="content">
        {guideKey && (
          <div className="page-help">
            <InfoButton key={guideKey} guideKey={guideKey} />
          </div>
        )}
        <ErrorBoundary>
          <Suspense fallback={<Skeleton rows={5} />}>
            <Outlet />
          </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}
