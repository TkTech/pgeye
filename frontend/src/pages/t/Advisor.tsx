import { useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import { oneOf } from '@/lib/i18nKeys';
import { CATEGORIES, SUBJECT_PAGES, SUBJECT_TYPES } from '@/components/advisors/vocab';
import { useInfiniteQuery } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowUpRight,
  BellOff,
  Bell,
  ChevronDown,
  ChevronRight,
  ShieldCheck,
} from 'lucide-react';

import {
  listFindings,
  useGetAdvisorSummary,
  useGetAdvisorTimeline,
  useGetFinding, useListFindingIgnores, useDeleteFindingIgnore,
  useIgnoreFinding,
  useUnignoreFinding,
} from '@/lib/generated/advisors/advisors';
import type { FindingOut } from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { FormMessage } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';
import { fmtDuration, fmtRelative } from '@/lib/format';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { Spinner } from '@/components/common/Spinner';
import { LevelBadge } from '@/components/advisors/LevelBadge';
import { MetricCard } from '@/components/charts/MetricCard';
import { trend } from '@/components/charts/trend';
import { FindingsTimeline } from '@/components/advisors/FindingsTimeline';
import { Remediation, type RemediationBlock } from '@/components/advisors/Remediation';
import { RuleCatalog } from '@/components/advisors/RuleCatalog';
import { useGetCurrentOrg } from '@/lib/generated/orgs/orgs';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';

const LEVELS = ['alarm', 'suggestion', 'info'] as const;
const LEVEL_TONE = { alarm: 'danger', suggestion: 'warning', info: undefined } as const;
const STATUSES = ['open', 'ignored', 'resolved'] as const;
const RULES_VIEW = 'rules';

export default function AdvisorPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const [params, setParams] = useSearchParams();
  const linkedId = params.get('finding') ?? '';
  const [expanded, setExpanded] = useState<string | null>(null);
  const allServers = params.get('scope') === 'organization';
  const scopeId = allServers ? undefined : targetId;

  const level = params.get('level') ?? '';
  const status = params.get('status') ?? 'open';
  const category = params.get('category') ?? '';

  const summary = useGetAdvisorSummary(
    { ...(scopeId && { target_id: scopeId }) },
    { query: { refetchInterval: REFETCH.MEDIUM } },
  );
  const ignore = useIgnoreFinding();
  const unignore = useUnignoreFinding();

  const setParam = (key: string, value: string) => {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete('finding');
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  };

  const showCatalog = status === RULES_VIEW;
  const q = params.get('q') ?? '';
  const linked = useGetFinding(linkedId, { query: { enabled: Boolean(linkedId) } });
  const org = useGetCurrentOrg();
  const canManage = Boolean(org.data && org.data.role !== 'viewer');
  const ignores = useListFindingIgnores({ ...(scopeId && { target_id: scopeId }) }, { query: { enabled: status === 'ignored' } });
  const removeIgnore = useDeleteFindingIgnore();

  const query = useInfiniteQuery({
    enabled: !showCatalog,
    queryKey: ['findings', scopeId, level, status, category, q],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) =>
      listFindings(
        {
          ...(scopeId && { target_id: scopeId }),
          status, q,
          ...(level ? { level } : {}),
          ...(category ? { category } : {}),
          ...(pageParam ? { cursor: pageParam } : {}),
          limit: 50,
        },
        { signal },
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: pollFirstPage(REFETCH.MEDIUM),
  });

  const listed: FindingOut[] = useMemo(
    () => (query.data?.pages ?? []).flatMap((p) => p.items),
    [query.data],
  );

  const pinned = (allServers || linked.data?.target_id === targetId) ? linked.data : undefined;
  const findings = pinned ? [pinned, ...listed.filter((f) => f.id !== pinned.id)] : listed;
  const counts = summary.data?.counts;
  const timeline = useGetAdvisorTimeline(
    { ...(scopeId && { target_id: scopeId }), days: 30 },
    { query: { refetchInterval: REFETCH.SLOW } },
  ).data;
  const levelTrends = useMemo(() => ({
    alarm: trend(timeline?.points, (p) => p.alarm),
    suggestion: trend(timeline?.points, (p) => p.suggestion),
    info: trend(timeline?.points, (p) => p.info),
  }), [timeline]);
  const categories = summary.data?.by_category ?? [];

  const refetchBoth = () => {
    void query.refetch();
    void summary.refetch();
    if (linkedId) void linked.refetch();
    if (status === 'ignored') void ignores.refetch();
  };
  const [snoozeDays, setSnoozeDays] = useState(0);
  const onIgnore = (finding: FindingOut) => {
    const reason = window.prompt(t('advisor.ignoreReason'), '');
    if (reason === null) return;
    ignore.mutate({ findingId: finding.id, data: { reason, snooze_days: snoozeDays || null } }, { onSuccess: refetchBoth });
  };

  const onUnignore = (finding: FindingOut) => {
    unignore.mutate({ findingId: finding.id }, { onSuccess: refetchBoth });
  };

  return (
    <>
      <PageHeader title={t('advisor.title')} actions={
        <select className="form-select form-select-sm" aria-label={t('advisor.serverScope')}
          value={allServers ? 'organization' : ''} onChange={e => setParam('scope', e.target.value)}>
          <option value="">{t('advisor.thisServer')}</option>
          <option value="organization">{t('advisor.allServers')}</option>
        </select>
      } />

      <CardStack>
        {counts ? (
          <div className="row g-3">
            {LEVELS.map((lvl) => (
              <div className="col-6 col-md-3" key={lvl}>
                <MetricCard
                  label={t(`advisor.level.${lvl}Plural`)}
                  value={counts[lvl] ?? 0}
                  tone={(counts[lvl] ?? 0) > 0 ? LEVEL_TONE[lvl] : undefined}
                  sparkline={levelTrends[lvl]}
                />
              </div>
            ))}
            <div className="col-6 col-md-3">
              <MetricCard
                label={t('advisor.status.ignoredPlural')}
                value={counts.ignored ?? 0}
              />
            </div>
          </div>
        ) : null}

        {!showCatalog ? <FindingsTimeline targetId={scopeId} /> : null}

        <div className="d-flex flex-wrap gap-2 align-items-center">
          <div className="btn-group btn-group-sm" role="group">
            {STATUSES.map((s) => (
              <button
                key={s}
                type="button"
                className={`btn btn-outline-secondary ${status === s ? 'active' : ''}`}
                onClick={() => setParam('status', s)}
              >
                {t(`advisor.status.${s}`)}
              </button>
            ))}
            <button
              type="button"
              className={`btn btn-outline-secondary ${showCatalog ? 'active' : ''}`}
              onClick={() => setParam('status', RULES_VIEW)}
            >
              {t('advisor.allRules')}
            </button>
          </div>

          {!showCatalog ? (
            <select
              className="form-select form-select-sm w-auto"
              value={level}
              aria-label={t('advisor.allLevels')}
              onChange={(e) => setParam('level', e.target.value)}
            >
              <option value="">{t('advisor.allLevels')}</option>
              {LEVELS.map((lvl) => (
                <option key={lvl} value={lvl}>
                  {t(`advisor.level.${lvl}Plural`)}
                </option>
              ))}
            </select>
          ) : null}

          {!showCatalog ? <input className="form-control form-control-sm w-auto" type="search"
            aria-label={t('common.search')} placeholder={t('common.search')} value={q}
            onChange={(e) => setParam('q', e.target.value)} /> : null}
          {!showCatalog && canManage && status === 'open' ? <select className="form-select form-select-sm w-auto"
            aria-label={t('advisor.ignoreDuration')} value={snoozeDays} onChange={(e) => setSnoozeDays(Number(e.target.value))}>
            <option value={0}>{t('advisor.ignoreForever')}</option>
            {[1,7,30].map(days => <option key={days} value={days}>{t('advisor.snoozeDays', {count: days})}</option>)}
          </select> : null}

          {!showCatalog && categories.length > 0 ? (
            <select
              className="form-select form-select-sm w-auto"
              value={category}
              aria-label={t('advisor.allCategories')}
              onChange={(e) => setParam('category', e.target.value)}
            >
              <option value="">{t('advisor.allCategories')}</option>
              {categories.map((c) => (
                <option key={c.category} value={c.category}>
                  {t(`advisor.category.${oneOf(c.category, CATEGORIES, 'health')}`)} ({c.count})
                </option>
              ))}
            </select>
          ) : null}
        </div>

        {ignore.isError || unignore.isError ? (
          <FormMessage
            msg={{ kind: 'err', text: errText(ignore.error ?? unignore.error, t('common.actionFailed')) }}
          />
        ) : null}

        {status === 'ignored' && (ignores.data?.length ?? 0) > 0 ? <DetailCard>
          <h2 className="h6">{t('advisor.suppressions')}</h2>
          {ignores.data?.map(entry => <div className="d-flex align-items-baseline gap-2 mb-1" key={entry.id}>
            <span>{entry.rule_title} {entry.subject}</span>
            <small className="text-secondary">{entry.reason} {entry.expires_at ? new Date(entry.expires_at).toLocaleString() : ''}</small>
            {canManage ? <button type="button" className="btn btn-sm btn-link ms-auto" disabled={removeIgnore.isPending}
              onClick={() => removeIgnore.mutate({ignoreId: entry.id}, {onSuccess: refetchBoth})}>{t('advisor.unignore')}</button> : null}
          </div>)}
        </DetailCard> : null}
        {removeIgnore.isError || (status === 'ignored' && ignores.isError) || (linkedId && linked.isError) ?
          <FormMessage msg={{kind: 'err', text: t('advisor.loadFailed.title')}} /> : null}
        {showCatalog ? (
          <RuleCatalog key={scopeId ?? 'org'} targetId={scopeId} />
        ) : query.isLoading ? (
          <Spinner size="lg" />
        ) : query.isError ? (
          <EmptyState
            icon={<AlertTriangle size={32} strokeWidth={1.5} />}
            title={t('advisor.loadFailed.title')}
            body={t('advisor.loadFailed.body')}
          />
        ) : findings.length === 0 ? (
          <EmptyState
            icon={<ShieldCheck size={32} strokeWidth={1.5} />}
            title={t('advisor.empty.title')}
            body={t('advisor.empty.body')}
          />
        ) : (
          <div className="d-flex flex-column gap-2">
            {findings.map((finding) => (
              <FindingCard
                key={finding.id}
                finding={finding}
                showTarget={allServers}
                expanded={(linkedId || expanded) === finding.id}
                onToggle={() => {
                  if (linkedId) setParam('finding', '');
                  setExpanded((linkedId || expanded) === finding.id ? null : finding.id);
                }}
                onIgnore={() => onIgnore(finding)}
                onUnignore={() => onUnignore(finding)}
                canManage={canManage}
                busy={ignore.isPending || unignore.isPending}
              />
            ))}
          </div>
        )}

        {!showCatalog && query.hasNextPage ? (
          <button
            type="button"
            className="btn btn-outline-secondary btn-sm mt-3"
            disabled={query.isFetchingNextPage}
            onClick={() => query.fetchNextPage()}
          >
            {query.isFetchingNextPage ? t('common.loading') : t('common.loadMore')}
          </button>
        ) : null}
      </CardStack>
    </>
  );
}

type CardProps = {
  finding: FindingOut;
  expanded: boolean;
  onToggle: () => void;
  onIgnore: () => void;
  onUnignore: () => void;
  busy: boolean;
  canManage: boolean;
  showTarget: boolean;
};

function subjectRoute(finding: FindingOut): { to: string; type: string } | null {
  const ref = finding.subject_ref as Record<string, unknown> | null | undefined;
  if (!ref || typeof ref !== 'object') return null;
  const base = `/t/${finding.target_id}`;
  const seg = (key: string) => encodeURIComponent(String(ref[key] ?? ''));
  switch (ref.type) {
    case 'statement':
      if (!ref.fingerprint) return null;
      return {
        to: `${base}/queries/${seg('fingerprint')}${ref.database ? `?db=${seg('database')}` : ''}`,
        type: 'statement',
      };
    case 'relation':
      if (!ref.relation) return null;
      return {
        to: `${base}/tables/${seg('database')}/${seg('schema')}/${seg('relation')}`,
        type: 'relation',
      };
    case 'index':
      if (!ref.index) return null;
      return {
        to: `${base}/indexes/${seg('database')}/${seg('schema')}/${seg('relation')}/${seg('index')}`,
        type: 'index',
      };
    case 'page': {
      const page = String(ref.page ?? '');
      if (!(SUBJECT_PAGES as readonly string[]).includes(page)) return null;
      return { to: `${base}/${page}`, type: 'page' };
    }
  }
  return null;
}

function findingDuration(finding: FindingOut, t: TFunction) {
  if (!finding.opened_at) return null;
  const opened = new Date(finding.opened_at).getTime();
  if (finding.status === 'resolved') {
    if (!finding.resolved_at) return null;
    const resolved = new Date(finding.resolved_at).getTime();
    return t('advisor.activeFor', {
      duration: fmtDuration((resolved - opened) / 1000),
      when: fmtRelative(finding.resolved_at),
    });
  }
  return t('advisor.openFor', { duration: fmtDuration((Date.now() - opened) / 1000) });
}

function FindingCard({ finding, expanded, onToggle, onIgnore, onUnignore, busy, canManage, showTarget }: CardProps) {
  const { t } = useTranslation();
  const isIgnored = finding.status === 'ignored';
  const isResolved = finding.status === 'resolved';
  const subject = subjectRoute(finding);
  const duration = findingDuration(finding, t);

  return (
    <DetailCard className={isIgnored ? 'opacity-50' : undefined} bodyClassName="p-0">
      <div className="d-flex align-items-start gap-2 p-3">
        <button
          type="button"
          className="btn btn-sm btn-link p-0 text-secondary"
          onClick={onToggle}
          aria-expanded={expanded}
          aria-label={t('advisor.toggleDetail')}
        >
          {expanded ? (
            <ChevronDown size={16} aria-hidden="true" />
          ) : (
            <ChevronRight size={16} aria-hidden="true" />
          )}
        </button>

        <div className="flex-grow-1 min-w-0">
          <div className="d-flex align-items-center gap-2 flex-wrap">
            <LevelBadge level={finding.level} resolved={isResolved} />
            {finding.rule_key === 'index.recommendation' ?
              <Link className="fw-medium" to={`/t/${finding.target_id}/indexes/recommendations/${finding.id}`}>{finding.title}</Link>
              : <span className="fw-medium">{finding.title}</span>}
          </div>
          <div className="small text-secondary mt-1">
            {showTarget && <Link className="me-2" to={`/t/${finding.target_id}/advisor?finding=${finding.id}`}>{finding.target_name}</Link>}
            {finding.rule_title}
            {finding.summary ? ` - ${finding.summary}` : null}
          </div>
          {duration ? <div className="small text-secondary mt-1">{duration}</div> : null}
        </div>

        {subject ? (
          <Link
            to={subject.to}
            className="btn btn-sm btn-outline-secondary flex-shrink-0"
            aria-label={t(`advisor.view.${oneOf(subject.type, SUBJECT_TYPES, 'page')}`)}
          >
            <ArrowUpRight size={14} aria-hidden="true" />
            <span className="ms-1 d-none d-md-inline">
              {t(`advisor.view.${oneOf(subject.type, SUBJECT_TYPES, 'page')}`)}
            </span>
          </Link>
        ) : null}

        {!isResolved && canManage ? (
          <button
            type="button"
            className="btn btn-sm btn-outline-secondary flex-shrink-0"
            disabled={busy}
            onClick={isIgnored ? onUnignore : onIgnore}
            title={isIgnored ? t('advisor.unignoreHint') : t('advisor.ignoreHint')}
            aria-label={isIgnored ? t('advisor.unignore') : t('advisor.ignore')}
          >
            {isIgnored ? (
              <Bell size={14} aria-hidden="true" />
            ) : (
              <BellOff size={14} aria-hidden="true" />
            )}
            <span className="ms-1 d-none d-md-inline">
              {isIgnored ? t('advisor.unignore') : t('advisor.ignore')}
            </span>
          </button>
        ) : null}
      </div>

      {expanded ? (
        <div className="border-top px-3 py-3">
          {Object.keys(finding.facts ?? {}).length > 0 ? (
            <dl className="row mb-3 small">
              {Object.entries(finding.facts).map(([key, value]) => (
                <div className="col-sm-6 col-lg-4 mb-2" key={key}>
                  <dt className="text-secondary fw-normal">{key.replaceAll('_', ' ')}</dt>
                  <dd className="mb-0 text-break">{formatFact(value)}</dd>
                </div>
              ))}
            </dl>
          ) : null}

          <Remediation blocks={(finding.remediation ?? []) as RemediationBlock[]} />

          <div className="small text-secondary mt-2">
            {t('advisor.firstSeen', { when: new Date(finding.first_seen_at).toLocaleString() })}
          </div>
        </div>
      ) : null}
    </DetailCard>
  );
}

function formatFact(value: unknown): string {
  if (value === null || value === undefined) return '-';
  if (Array.isArray(value)) return value.join(', ');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}
