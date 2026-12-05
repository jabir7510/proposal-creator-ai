import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation } from "react-router";

import { setSessionExpiredHandler } from "../api/client";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { Skeleton } from "../components/ui";
import { signOutLocally, useCan, useSession } from "../features/auth/session";
import { Layout } from "./Layout";

const LoginPage = lazy(() => import("../features/auth/LoginPage"));
const ForgotPasswordPage = lazy(() =>
  import("../features/auth/PasswordResetPages").then((m) => ({ default: m.ForgotPasswordPage })),
);
const ResetPasswordPage = lazy(() =>
  import("../features/auth/PasswordResetPages").then((m) => ({ default: m.ResetPasswordPage })),
);
const DashboardPage = lazy(() => import("../features/dashboard/DashboardPage"));
const LeadsPage = lazy(() => import("../features/leads/LeadsPage"));
const NewLeadPage = lazy(() => import("../features/leads/NewLeadPage"));
const LeadDetailPage = lazy(() => import("../features/leads/LeadDetailPage"));
const IntakePage = lazy(() => import("../features/chat/IntakePage"));
const UsersPage = lazy(() => import("../features/admin/UsersPage"));
const LeadLayout = lazy(() => import("../features/leads/LeadLayout"));
const DocumentsTab = lazy(() => import("../features/documents/DocumentsTab"));
const AnalysisTab = lazy(() => import("../features/analysis/AnalysisTab"));
const EstimateTab = lazy(() => import("../features/estimate/EstimateTab"));
const ProposalTab = lazy(() => import("../features/proposal/ProposalTab"));
const ApprovalPage = lazy(() => import("../features/approval/ApprovalPage"));
const CapabilitiesPage = lazy(() => import("../features/catalog/CapabilitiesPage"));
const GuidePage = lazy(() => import("../features/guide/GuidePage"));
const RateCardsPage = lazy(() => import("../features/ratecards/RateCardsPage"));

function RequireAuth() {
  const { data: me, isPending } = useSession();
  const location = useLocation();
  if (isPending) return <Skeleton rows={4} />;
  if (!me) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <Outlet />;
}

function RequireAdmin() {
  return useCan("user:manage") ? <Outlet /> : <Navigate to="/" replace />;
}

function Public() {
  return (
    <ErrorBoundary>
      <Suspense fallback={<Skeleton rows={4} />}>
        <Outlet />
      </Suspense>
    </ErrorBoundary>
  );
}

const router = createBrowserRouter([
  {
    element: <Public />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/forgot-password", element: <ForgotPasswordPage /> },
      { path: "/reset-password", element: <ResetPasswordPage /> },
      { path: "/intake", element: <IntakePage /> },
    ],
  },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <Layout />,
        children: [
          { path: "/", element: <DashboardPage /> },
          { path: "/leads", element: <LeadsPage /> },
          { path: "/leads/new", element: <NewLeadPage /> },
          {
            path: "/leads/:id",
            element: <LeadLayout />,
            children: [
              { index: true, element: <LeadDetailPage /> },
              { path: "documents", element: <DocumentsTab /> },
              { path: "analysis", element: <AnalysisTab /> },
              { path: "estimate", element: <EstimateTab /> },
              { path: "proposal", element: <ProposalTab /> },
            ],
          },
          { path: "/proposals/:proposalId/approval", element: <ApprovalPage /> },
          { path: "/admin/capabilities", element: <CapabilitiesPage /> },
          { path: "/guide", element: <GuidePage /> },
          {
            element: <RequireAdmin />,
            children: [
              { path: "/admin/users", element: <UsersPage /> },
              { path: "/admin/rate-cards", element: <RateCardsPage /> },
            ],
          },
          { path: "*", element: <p>Page not found.</p> },
        ],
      },
    ],
  },
]);

export function App({ client }: { client: QueryClient }) {
  useEffect(() => {
    setSessionExpiredHandler(() => signOutLocally(client));
  }, [client]);
  return (
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}
