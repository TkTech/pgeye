import { lazy, Suspense } from 'react';
import { QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  createBrowserRouter,
  Navigate,
  Outlet,
  RouterProvider,
  useLocation,
  type RouteObject,
} from 'react-router-dom';
import * as Sentry from '@sentry/react';

import './i18n';
import './index.scss';
import 'bootstrap';

import Layout from './Layout';
import OrgSettingsPage from './pages/org/OrgSettings';
import { orgSections } from './pages/org/sections';
import { AuthProvider } from './contexts/AuthProvider';
import { useAuth } from './contexts/AuthContext';
import { useAnalytics } from './lib/analytics';
import { ThemeProvider } from './contexts/ThemeProvider';
import { Spinner } from './components/common/Spinner';

import LoginPage, { AdminLoginPage } from './pages/Login';
import SignupPage from './pages/Signup';
const ForgotPage = lazy(() => import('./pages/Forgot'));
const ResetPage = lazy(() => import('./pages/Reset'));
const VerifyPage = lazy(() => import('./pages/Verify'));
const ProfilePage = lazy(() => import('./pages/Profile'));
const AcceptInvitationPage = lazy(() => import('./pages/AcceptInvitation'));
const NotFoundPage = lazy(() => import('./pages/NotFound'));
const ErrorBoundaryPage = lazy(() => import('./pages/ErrorBoundary'));
const TargetsPage = lazy(() => import('./pages/Targets'));
const AddTargetPage = lazy(() => import('./pages/AddTarget'));
const BackendsPage = lazy(() => import('./pages/t/Backends'));
const LocksPage = lazy(() => import('./pages/t/Locks'));
const OverviewPage = lazy(() => import('./pages/t/Overview'));
const IndexRecommendation = lazy(() => import('./pages/t/IndexRecommendation'));
const AdvisorPage = lazy(() => import('./pages/t/Advisor'));
const PlannerPage = lazy(() => import('./pages/t/Planner'));
const QueriesPage = lazy(() => import('./pages/t/Queries'));
const QueryDetailPage = lazy(() => import('./pages/t/QueryDetail'));
const TablesPage = lazy(() => import('./pages/t/Tables'));
const TableDetailPage = lazy(() => import('./pages/t/TableDetail'));
const IndexesPage = lazy(() => import('./pages/t/Indexes'));
const IndexDetailPage = lazy(() => import('./pages/t/IndexDetail'));
const StatisticsPage = lazy(() => import('./pages/t/Statistics'));
const VacuumPage = lazy(() => import('./pages/t/Vacuum'));
const VacuumDetailPage = lazy(() => import('./pages/t/VacuumDetail'));
const IoPage = lazy(() => import('./pages/t/Io'));
const ReplicationPage = lazy(() => import('./pages/t/Replication'));
const ConfigurationPage = lazy(() => import('./pages/t/Configuration'));
const TimescalePage = lazy(() => import('./pages/t/Timescale'));
const TargetSettingsPage = lazy(() => import('./pages/t/Settings'));
import { useListTargets } from './lib/generated/targets/targets';
import { getBootstrapQueryKey } from './lib/generated/auth/auth';
import { ApiError } from './lib/fetcher';

import { scrubSentryEvent } from './lib/sentryPrivacy';

if (import.meta.env.PROD) {
  window.addEventListener('vite:preloadError', () => {
    if (!navigator.onLine) return;
    const key = 'pgeye.lastChunkReload';
    const now = Date.now();
    try {
      if (now - Number(sessionStorage.getItem(key)) < 60_000) return;
      sessionStorage.setItem(key, String(now));
    } catch {
      return;
    }
    window.location.reload();
  });
}

const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: (error) => {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        void queryClient.invalidateQueries({ queryKey: getBootstrapQueryKey() });
      }
    },
  }),
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

function AuthGate() {
  const { loading, user } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="d-flex align-items-center justify-content-center vh-100">
        <Spinner size="lg" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace state={{ from: location }} />;
  return <Outlet />;
}

function GuestOnly() {
  const { loading, user } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="d-flex align-items-center justify-content-center vh-100">
        <Spinner size="lg" />
      </div>
    );
  }
  if (user) {
    const from = (
      location.state as { from?: { pathname: string; search: string; hash: string } } | null
    )?.from;
    return <Navigate to={from ?? '/'} replace />;
  }
  return <Outlet />;
}

function RootRedirect() {
  const { data: targets } = useListTargets();
  if (!targets) return null;
  const first = targets[0];
  if (!first) return <Navigate to="/targets" replace />;
  return <Navigate to={`/t/${first.id}/overview`} replace />;
}

const appRoutes: RouteObject[] = [
  {
    element: <GuestOnly />,
    errorElement: <ErrorBoundaryPage />,
    children: [
      { path: '/login', element: <LoginPage /> },
      { path: '/signup', element: <SignupPage /> },
    ],
  },
  { path: '/admin-login', element: <AdminLoginPage />, errorElement: <ErrorBoundaryPage /> },
  { path: '/forgot', element: <ForgotPage />, errorElement: <ErrorBoundaryPage /> },
  { path: '/reset', element: <ResetPage />, errorElement: <ErrorBoundaryPage /> },
  { path: '/verify-email', element: <VerifyPage />, errorElement: <ErrorBoundaryPage /> },
  { path: '/accept-invite/:token', element: <AcceptInvitationPage />, errorElement: <ErrorBoundaryPage /> },
  {
    element: <AuthGate />,
    errorElement: <ErrorBoundaryPage />,
    children: [
      {
        element: <Layout />,
        errorElement: <ErrorBoundaryPage />,
        children: [
          { path: '/', element: <RootRedirect /> },
          { path: '/profile', element: <ProfilePage /> },
          { path: '/org', element: <Navigate to="/org/general" replace /> },
          ...orgSections.map((section) => ({
            path: `/org/${section.slug}`,
            element: <OrgSettingsPage section={section} />,
          })),
          { path: '/targets', element: <TargetsPage /> },
          { path: '/targets/new', element: <AddTargetPage /> },
          { path: '/t/:targetId', element: <Navigate to="overview" replace /> },
          { path: '/t/:targetId/backends', element: <BackendsPage /> },
          { path: '/t/:targetId/locks', element: <LocksPage /> },
          { path: '/t/:targetId/overview', element: <OverviewPage /> },
          { path: '/t/:targetId/planner', element: <PlannerPage /> },
          { path: '/t/:targetId/queries/:fingerprint/planner', element: <PlannerPage /> },
          { path: '/t/:targetId/queries', element: <QueriesPage /> },
          { path: '/t/:targetId/queries/:fingerprint', element: <QueryDetailPage /> },
          { path: '/t/:targetId/tables', element: <TablesPage /> },
          {
            path: '/t/:targetId/tables/:database/:schema_name/:relation',
            element: <TableDetailPage />,
          },
          { path: '/t/:targetId/indexes/recommendations/:recommendationId', element: <IndexRecommendation /> },
          { path: '/t/:targetId/advisor', element: <AdvisorPage /> },
          { path: '/t/:targetId/indexes', element: <IndexesPage /> },
          {
            path: '/t/:targetId/indexes/:database/:schema_name/:relation/:index_name',
            element: <IndexDetailPage />,
          },
          { path: '/t/:targetId/statistics', element: <StatisticsPage /> },
          { path: '/t/:targetId/vacuum', element: <VacuumPage /> },
          {
            path: '/t/:targetId/vacuum/runs/:database/:schema_name/:relation/:pid/:started',
            element: <VacuumDetailPage />,
          },
          { path: '/t/:targetId/io', element: <IoPage /> },
          { path: '/t/:targetId/replication', element: <ReplicationPage /> },
          { path: '/t/:targetId/timescale', element: <TimescalePage /> },
          { path: '/t/:targetId/configuration', element: <ConfigurationPage /> },
          { path: '/t/:targetId/settings', element: <TargetSettingsPage /> },
        ],
      },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
];

const sentryDsn = document.querySelector<HTMLMetaElement>('meta[name="sentry-dsn"]')?.content;
if (import.meta.env.PROD && sentryDsn) {
  Sentry.init({
    dsn: sentryDsn,
    environment: import.meta.env.MODE,
    tracesSampleRate: 0,
    sendDefaultPii: false,
    beforeSend: (event) => scrubSentryEvent(event, appRoutes),
  });
}

function AnalyticsRoot() {
  useAnalytics(appRoutes);
  return <Outlet />;
}

const router = createBrowserRouter([{ element: <AnalyticsRoot />, children: appRoutes }], {
  basename: '/app',
});

export function App() {
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <Suspense
            fallback={
              <div className="d-flex align-items-center justify-content-center vh-100">
                <Spinner size="lg" />
              </div>
            }
          >
            <RouterProvider router={router} />
          </Suspense>
        </AuthProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
