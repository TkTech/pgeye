import { useMemo } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link, useParams } from 'react-router-dom';

import { LevelBadge } from '@/components/advisors/LevelBadge';
import { Compared } from '@/components/charts/Compared';
import { MetricCard } from '@/components/charts/MetricCard';
import { trend } from '@/components/charts/trend';
import { CardStack } from '@/components/common/CardStack';
import { DataTable } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { PageHeader } from '@/components/common/PageHeader';
import { databaseEvents, queryEvents } from '@/components/charts/annotationScopes';
import { FilterAnnotations } from '@/components/charts/TimelineAnnotations';
import { PageAnnotations } from '@/components/charts/PageAnnotations';
import { ClusterQueryTimeChart } from '@/components/queries/ClusterQueryTimeChart';
import { useStatementColumns } from '@/components/queries/statementColumns';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { clusterTotals, meanQueryTime } from '@/lib/clusterTotals';
import { fmtCompact, fmtDuration, fmtMs, fmtPct, fmtRelative } from '@/lib/format';
import { listFindings } from '@/lib/generated/advisors/advisors';
import {
  listStatements,
  useActivityBackends,
  useActivitySeries,
  useGetActivityLatest,
  useListDatabases,
  useStatementClusterSeries,
  useVacuumSummary,
} from '@/lib/generated/collection/collection';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';
import { backendFacts } from './activity/backendFacts';
import { ConnectionsTile } from './activity/ConnectionsTile';
import { WaitEventsChart } from './activity/WaitEventsChart';

// Transaction IDs wrap at 2^31; Postgres stops accepting writes shortly before.
const XID_LIMIT = 2 ** 31;

export default function OverviewPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const base = `/t/${targetId}`;
  const { params, window: rangeLabel, compareParams, compareQuery, compareUntil } = useTimeRange('activity');
  const asOf = useAsOf();
  const live = { query: { refetchInterval: pollEvery(asOf, REFETCH.LIVE) } };
  const ranged = { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } };

  const latestQ = useGetActivityLatest(targetId, asOf, live);
  const backends = useActivityBackends(targetId, asOf, live).data;
  const vacuum = useVacuumSummary(targetId, asOf, { query: { refetchInterval: pollEvery(asOf, REFETCH.SLOW) } }).data;
  const seriesQ = useActivitySeries(targetId, params, {
    query: { refetchInterval: pollEvery(params, REFETCH.FAST) },
  });
  const seriesWas = useActivitySeries(targetId, compareParams, { query: compareQuery }).data;
  const databases = useListDatabases(targetId, params, ranged).data;
  const databasesWas = useListDatabases(targetId, compareParams, { query: compareQuery }).data;
  const queryTimeQ = useStatementClusterSeries(targetId, params, ranged);
  const queryTimeWas = useStatementClusterSeries(targetId, compareParams, { query: compareQuery }).data;

  const series = seriesQ.data;
  const trends = useMemo(() => ({
    total: trend(series?.points, (p) => (
      p.backends_active == null
        ? null
        : p.backends_active + (p.backends_idle ?? 0) + (p.backends_idle_in_transaction ?? 0)
    )),
    active: trend(series?.points, (p) => p.backends_active),
    idleTx: trend(series?.points, (p) => p.backends_idle_in_transaction),
    waiting: trend(series?.points, (p) => p.backends_waiting),
    meanTime: trend(queryTimeQ.data?.points, (p) => (p.calls ? (p.total_exec_time_ms ?? 0) / p.calls : null)),
  }), [series, queryTimeQ.data]);
  const facts = useMemo(() => backendFacts(backends), [backends]);
  const totals = useMemo(() => clusterTotals(databases?.items, params.minutes), [databases, params.minutes]);
  const totalsWas = useMemo(
    () => clusterTotals(databasesWas?.items, params.minutes),
    [databasesWas, params.minutes],
  );
  const meanTime = useMemo(() => meanQueryTime(queryTimeQ.data?.points), [queryTimeQ.data]);
  const meanTimeWas = useMemo(() => meanQueryTime(queryTimeWas?.points), [queryTimeWas]);

  const sample = latestQ.data?.sample;
  if (!sample) {
    return (
      <>
        <PageHeader title={t('overview.title')} />
        <EmptyState
          title={latestQ.isError ? t('activity.loadFailed') : t('activity.noSample')}
        />
      </>
    );
  }

  const xidUsed = vacuum ? vacuum.max_frozen_xid_age / XID_LIMIT : null;

  return (
    <PageAnnotations tier="activity" kinds={queryEvents} compact>
      <PageHeader title={t('overview.title')} />

      <CardStack>
        <div className="pg-metric-grid">
          <ConnectionsTile
            sample={sample}
            max={latestQ.data?.max_connections}
            trend={trends.total}
            to={`${base}/backends`}
          />
          <MetricCard
            label={t('activity.active')}
            help={t('activity.help.active')}
            value={sample.backends_active}
            hint={t('activity.labels.sampledWhen', { when: fmtRelative(sample.sampled_at) })}
            sparkline={trends.active}
            to={`${base}/backends`}
          />
          <MetricCard
            label={t('activity.idleTx')}
            help={t('activity.help.idleTx')}
            value={sample.backends_idle_in_transaction}
            hint={facts.oldestIdleInTransaction
              ? t('backends.tiles.oldestOpen', { age: fmtDuration(facts.oldestIdleInTransaction.seconds) })
              : undefined}
            tone={facts.oldestIdleInTransaction && facts.oldestIdleInTransaction.seconds >= 300 ? 'warning' : undefined}
            sparkline={trends.idleTx}
            to={`${base}/backends`}
          />
          <MetricCard
            label={t('overview.tiles.waiting')}
            help={t('activity.help.waiting')}
            value={sample.backends_waiting}
            tone={sample.backends_waiting > 0 ? 'warning' : undefined}
            sparkline={trends.waiting}
            to={`${base}/locks`}
          />
          <MetricCard
            label={t('overview.tiles.transactions', { window: rangeLabel })}
            help={t('overview.help.transactions')}
            value={totals ? fmtCompact(totals.transactionsPerSecond) : '-'}
            hint={totals?.rollbackShare != null
              ? t('overview.tiles.rolledBack', { share: fmtPct(totals.rollbackShare) })
              : undefined}
            change={versus(totals?.transactionsPerSecond, totalsWas?.transactionsPerSecond, fmtCompact)}
          />
          <MetricCard
            label={t('overview.tiles.meanQueryTime', { window: rangeLabel })}
            help={t('overview.help.meanQueryTime')}
            value={meanTime !== null ? fmtMs(meanTime) : '-'}
            sparkline={trends.meanTime}
            change={versus(meanTime, meanTimeWas, fmtMs)}
            to={`${base}/queries`}
          />
          <MetricCard
            label={t('overview.tiles.cacheHit', { window: rangeLabel })}
            help={t('overview.help.cacheHit')}
            value={totals?.cacheHit != null ? fmtPct(totals.cacheHit) : '-'}
            tone={totals?.cacheHit == null ? undefined
              : totals.cacheHit < 0.85 ? 'danger' : totals.cacheHit < 0.95 ? 'warning' : undefined}
            change={versus(totals?.cacheHit, totalsWas?.cacheHit, fmtPct)}
            to={`${base}/io`}
          />
          <MetricCard
            label={t('overview.tiles.wraparound')}
            help={t('overview.help.wraparound')}
            value={xidUsed !== null ? fmtPct(xidUsed) : '-'}
            hint={vacuum ? t('overview.tiles.xidAge', { age: fmtCompact(vacuum.max_frozen_xid_age) }) : undefined}
            tone={xidUsed === null ? undefined : xidUsed >= 0.75 ? 'danger' : xidUsed >= 0.5 ? 'warning' : undefined}
            to={`${base}/vacuum`}
          />
        </div>

        <DetailCard title={t('queries.cards.queryTime', { window: rangeLabel })} help={t('queries.help.queryTime')}>
          <Compared current={queryTimeQ.data?.points ?? []} previous={queryTimeWas?.points}>
            {(points) => (
              <ClusterQueryTimeChart points={points} windowMinutes={params.minutes} isLoading={queryTimeQ.isLoading} />
            )}
          </Compared>
        </DetailCard>

        <DetailCard title={t('overview.cards.waitEvents', { window: rangeLabel })} help={t('overview.help.waitEvents')}>
          <FilterAnnotations kinds={databaseEvents}>
            <Compared current={series?.wait_events_series ?? []} previous={seriesWas?.wait_events_series}>
              {(buckets) => (
                <WaitEventsChart series={buckets} windowMinutes={params.minutes} isLoading={seriesQ.isLoading} />
              )}
            </Compared>
          </FilterAnnotations>
        </DetailCard>

        <TopQueriesCard targetId={targetId} window={rangeLabel} range={params} compareUntil={compareUntil} />
        <OpenAlarmsCard targetId={targetId} />
      </CardStack>
    </PageAnnotations>
  );
}

function TopQueriesCard({ targetId, window, range, compareUntil }: {
  targetId: string;
  window: string;
  range: { minutes: number; until?: string };
  compareUntil: string | undefined;
}) {
  const { t } = useTranslation();
  const columns = useStatementColumns({ targetId });
  const query = useQuery({
    queryKey: ['statements.top', targetId, range, compareUntil],
    queryFn: ({ signal }) =>
      listStatements(targetId, { ...range, ...(compareUntil && { compare_until: compareUntil }), sort: 'total_time:desc', limit: 5 }, { signal }),
    refetchInterval: pollEvery(range, REFETCH.SLOW),
    placeholderData: keepPreviousData,
  });
  return (
    <DetailCard
      title={t('overview.cards.topQueries', { window })}
      help={t('overview.help.topQueries')}
      bodyClassName="p-0"
      actions={<Link to={`/t/${targetId}/queries`} className="btn btn-sm btn-outline-secondary">{t('overview.allQueries')}</Link>}
    >
      <DataTable
        caption={t('overview.cards.topQueries', { window })}
        rows={query.data?.items ?? []}
        columns={columns}
        rowKey={(r) => `${r.fingerprint}|${r.database}|${r.username}`}
        isLoading={query.isLoading}
        isError={query.isError}
        emptyState={<EmptyState title={t('queries.empty.noActivity')} />}
      />
    </DetailCard>
  );
}

function OpenAlarmsCard({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const query = useQuery({
    queryKey: ['findings.alarms', targetId],
    queryFn: ({ signal }) => listFindings({ target_id: targetId, status: 'open', level: 'alarm', limit: 3 }, { signal }),
    refetchInterval: REFETCH.MEDIUM,
  });
  const alarms = query.data?.items ?? [];
  return (
    <DetailCard
      title={t('overview.cards.alarms')}
      help={t('overview.help.alarms')}
      actions={<Link to={`/t/${targetId}/advisor`} className="btn btn-sm btn-outline-secondary">{t('overview.allFindings')}</Link>}
    >
      {alarms.length === 0 ? (
        <p className="text-secondary mb-0">{query.isLoading ? t('common.loading') : t('overview.empty.noAlarms')}</p>
      ) : (
        <ul className="list-unstyled d-flex flex-column gap-3 mb-0">
          {alarms.map((finding) => (
            <li key={finding.id} className="d-flex align-items-start gap-2">
              <LevelBadge level={finding.level} />
              <div>
                <Link to={`/t/${targetId}/advisor`} className="fw-semibold text-decoration-none">{finding.title}</Link>
                <div className="text-secondary small">{finding.summary}</div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </DetailCard>
  );
}
