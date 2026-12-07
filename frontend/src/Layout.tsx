import { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link, matchPath, NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  Building2,
  Database,
  FlaskConical,
  Gauge,
  HardDrive,
  ListTree,
  LockKeyhole,
  LogOut,
  Network,
  Radio,
  Search,
  Settings,
  ShieldAlert,
  Sigma,
  SlidersHorizontal,
  Sparkles,
  Table,
  UserCircle,
} from 'lucide-react';

import { orgSections, canManageOrg, canOpenOrgSection } from './pages/org/sections';
import { StatusBadge } from './components/common/StatusBadge';
import { useAuth } from './contexts/AuthContext';
import { GlobalFetchError } from './components/common/GlobalFetchError';
import { Sidebar, SidebarGroup } from './components/layout/Sidebar';
import { OrgSwitcher } from './components/layout/OrgSwitcher';
import { TargetSelector } from './components/layout/TargetSelector';
import { ThemeToggle } from './components/layout/ThemeToggle';
import { Topbar } from './components/layout/Topbar';
import { VerifyBanner } from './components/layout/VerifyBanner';
import { logout } from './lib/allauth';
import { TimeRangeProvider } from './contexts/TimeRangeProvider';
import { useGetAdvisorSummary } from './lib/generated/advisors/advisors';
import { useServerExtensions } from './lib/generated/collection/collection';
import { REFETCH } from './lib/refetchIntervals';

interface NavItem {
  to: string;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
  badge?: React.ReactNode;
}

function AdvisorCountBadge({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const summary = useGetAdvisorSummary(
    { target_id: targetId },
    { query: { refetchInterval: REFETCH.CONFIG } },
  );
  const count = summary.data?.counts.total ?? 0;
  if (count === 0) return null;

  return (
    <StatusBadge className="ms-auto">
      <span aria-hidden="true">{count}</span>
      <span className="visually-hidden">{t('advisor.catalog.openCount', { count })}</span>
    </StatusBadge>
  );
}

export default function Layout() {
  const { t } = useTranslation();
  const { user, refetch, activeOrg, organizations } = useAuth();
  const org = organizations.find((item) => item.slug === activeOrg);
  const { targetId } = useParams<{ targetId?: string }>();
  const { pathname } = useLocation();
  const paused = org?.limits.ingest_enabled === false;
  const monitoringPage = pathname === '/' || pathname.startsWith('/targets') || pathname.startsWith('/t/');
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [loggingOut, setLoggingOut] = useState(false);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const menuOpen = menuFor === pathname;
  const base = `/t/${targetId}`;
  const scopedLab = !!matchPath('/t/:targetId/queries/:fingerprint/planner', pathname);
  const queryLab = scopedLab || !!matchPath('/t/:targetId/planner', pathname);

  const extQuery = useServerExtensions(targetId ?? '', {
    query: { enabled: Boolean(targetId) && !paused, refetchInterval: REFETCH.CONFIG },
  });
  const hasTimescaledb = useMemo(() => {
    const items = extQuery.data?.items ?? [];
    return items.some((e) => e.name === 'timescaledb');
  }, [extQuery.data]);

  const items: NavItem[] = useMemo(() => {
    if (!targetId || paused) return [];
    const base = `/t/${targetId}`;
    const out: NavItem[] = [
      { to: `${base}/overview`, label: t('overview.title'), icon: Gauge },
      {
        to: `${base}/advisor`,
        label: t('advisor.title'),
        icon: ShieldAlert,
        badge: <AdvisorCountBadge targetId={targetId} />,
      },
      { to: `${base}/queries`, label: t('nav.queries'), icon: Search },
      { to: `${base}/backends`, label: t('backends.title'), icon: Network },
      { to: `${base}/locks`, label: t('locks.title'), icon: LockKeyhole },
      { to: `${base}/tables`, label: t('tables.title'), icon: Table },
      { to: `${base}/indexes`, label: t('indexes.title'), icon: ListTree },
      { to: `${base}/statistics`, label: t('statistics.title'), icon: Sigma },
      { to: `${base}/vacuum`, label: t('vacuum.title'), icon: Sparkles },
      { to: `${base}/io`, label: t('io.title'), icon: HardDrive },
      { to: `${base}/replication`, label: t('replication.title'), icon: Radio },
    ];
    if (hasTimescaledb) {
      out.push({
        to: `${base}/timescale`,
        label: t('timescale.title'),
        icon: Database,
      });
    }
    return out;
  }, [targetId, t, hasTimescaledb, paused]);

  const onLogout = async () => {
    setLoggingOut(true);
    try {
      await logout();
    } catch {
      // Clear cached tenant data even if the logout request fails.
    }
    qc.clear(); // drop every tenant's cached data before the next login
    refetch();
    navigate('/login');
    setLoggingOut(false);
  };

  const unverified = user && !user.email_verified;

  return (
    <TimeRangeProvider>
      <div className="d-flex flex-column h-100">
        <a href="#pg-main" className="pg-skip-link">
          {t('nav.skipToContent')}
        </a>
        <Topbar
          menuOpen={menuOpen}
          onToggleMenu={() => setMenuFor(menuOpen ? null : pathname)}
        />
        <div className="d-flex flex-column flex-md-row flex-grow-1 pg-shell">
          <Sidebar open={menuOpen}>
            <OrgSwitcher />

            {!paused && (
              <div className="px-3 pb-2 pt-2">
                <TargetSelector />
              </div>
            )}

            {items.length > 0 ? (
              <div className="d-flex flex-column">
                {items.map(({ to, label, icon: Icon, badge }) => (
                  <NavLink key={to} to={to} end={scopedLab && to === `${base}/queries`} className="pg-sidebar-link">
                    <Icon size={16} />
                    <span>{label}</span>
                    {badge}
                  </NavLink>
                ))}
                <Link to={`${base}/planner`} aria-current={queryLab ? 'page' : undefined}
                  className={'pg-sidebar-link' + (queryLab ? ' active' : '')}>
                  <FlaskConical size={16} /> <span>{t('planner.title')}</span>
                  <StatusBadge tone="info" className="ms-auto">{t('common.beta')}</StatusBadge>
                </Link>
                <NavLink to={`${base}/configuration`} className="pg-sidebar-link">
                  <SlidersHorizontal size={16} /> {t('configuration.title')}
                </NavLink>
                <NavLink to={`${base}/settings`} className="pg-sidebar-link">
                  <Settings size={16} /> {t('nav.targetSettings')}
                </NavLink>
              </div>
            ) : null}

            <div className="mt-auto pt-2">
              {org && (
                <SidebarGroup label={t('nav.orgSettings')} icon={Building2} active={pathname.startsWith('/org/')}>
                  {orgSections.filter((section) => canOpenOrgSection(section, org)).map((section) => (
                    <NavLink key={section.slug} to={`/org/${section.slug}`} className="pg-sidebar-link ps-4" end>
                      {section.label(t)}
                      {section.upgrade?.(org.limits, t) && (
                        <StatusBadge className="ms-auto">{t('org.upgrade.badge')}</StatusBadge>
                      )}
                    </NavLink>
                  ))}
                </SidebarGroup>
              )}
              <NavLink to="/profile" className="pg-sidebar-link">
                <UserCircle size={16} />
                <span className="text-truncate">
                  {user?.email}
                </span>
              </NavLink>
              <div className="d-flex align-items-center justify-content-between px-3 py-2">
                <button
                  type="button"
                  className="btn btn-sm btn-link d-flex align-items-center gap-2 p-0 text-start text-decoration-none"
                  onClick={onLogout}
                  disabled={loggingOut}
                >
                  <LogOut size={14} />
                  <span>{t('nav.logout')}</span>
                </button>
                <ThemeToggle />
              </div>
            </div>
          </Sidebar>

          <main id="pg-main" tabIndex={-1} className="pg-main flex-grow-1 overflow-auto">
            {unverified ? <VerifyBanner /> : null}
            <div className="pg-workspace">
              <GlobalFetchError />
              {paused && monitoringPage ? (
                <div className="alert alert-warning">
                  {t('org.billing.ingestPaused')}{' '}
                  {canManageOrg(org) && <Link to="/org/billing">{t('org.billing.managePortal')}</Link>}
                </div>
              ) : <Outlet />}
            </div>
          </main>
        </div>
      </div>
    </TimeRangeProvider>
  );
}
