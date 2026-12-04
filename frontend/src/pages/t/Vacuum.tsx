import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';

import {
  useVacuumDeadTuples,
  useVacuumSummary,
  useXminHorizon,
  useXminHorizonSeries,
  vacuumAnalyzer,
  vacuumInProgress,
} from '@/lib/generated/collection/collection';
import type {
  VacuumAnalyzerRow,
  VacuumProgressRow,
  XminHorizonHolder,
  XminHorizonSeriesPoint,
} from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { FilterChip } from '@/components/common/FilterChip';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';
import { Compared } from '@/components/charts/Compared';
import { trend } from '@/components/charts/trend';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { MetricCard } from '@/components/charts/MetricCard';
import { Sparkline } from '@/components/charts/Sparkline';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import {
  fmtAxisTime,
  fmtCompact,
  fmtInt,
  fmtMs,
  fmtPct,
  fmtRelative,
} from '@/lib/format';
import { useSorted } from '@/lib/sort';
import { useDebounced } from '@/lib/useDebounced';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { VacuumRunsTable } from './VacuumRunsTable';

const DEFAULT_SORT = 'dead_ratio:desc';

const HOLDER_SORT: Record<string, (h: XminHorizonHolder) => unknown> = {
  source: (h) => h.source,
  holder: (h) => h.holder,
  database: (h) => h.database,
  application_name: (h) => h.application_name,
  xact_age: (h) => h.xact_age_seconds,
  peak_age: (h) => h.peak_age,
  last_seen: (h) => h.last_seen,
  client_addr: (h) => h.client_addr,
};

function RelationLink({
  targetId,
  row,
}: {
  targetId: string;
  row: { database: string; schema_name: string; relation: string };
}) {
  return (
    <Link
      to={`/t/${targetId}/tables/${encodeURIComponent(row.database)}/${encodeURIComponent(row.schema_name)}/${encodeURIComponent(row.relation)}`}
    >
      <code>{row.database}.{row.schema_name}.{row.relation}</code>
    </Link>
  );
}

export default function VacuumPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const [params, setParams] = useSearchParams();
  const { params: rangeParams, window: rangeLabel, compareParams, compareQuery } = useTimeRange('full');

  const asOf = useAsOf();
  const xminSnapQ = useXminHorizon(targetId, asOf, {
    query: { refetchInterval: pollEvery(asOf, REFETCH.SLOW) },
  });
  const xminSeriesQ = useXminHorizonSeries(targetId, rangeParams, {
    query: { refetchInterval: pollEvery(rangeParams, REFETCH.SLOW) },
  });
  const xminSeriesWas = useXminHorizonSeries(targetId, compareParams, { query: compareQuery }).data;
  const xminTrend = useMemo(() => trend(xminSeriesQ.data?.points, (p) => p.oldest_xmin_age), [xminSeriesQ.data]);

  const sortParam = params.get('sort') ?? DEFAULT_SORT;
  const sort: SortState | undefined = useMemo(() => {
    const [id, dir] = sortParam.split(':');
    if (!id || (dir !== 'asc' && dir !== 'desc')) return undefined;
    return { id, dir };
  }, [sortParam]);
  const urlSearch = params.get('q') ?? '';
  const debouncedSearch = useDebounced(urlSearch, 300);
  const filters = {
    never_vacuumed: params.get('never_vacuumed') === '1',
    vacuum_due: params.get('vacuum_due') === '1',
    analyze_due: params.get('analyze_due') === '1',
    in_progress: params.get('in_progress') === '1',
  };

  const setSort = (next: SortState | undefined) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (!next) p.delete('sort');
        else p.set('sort', `${next.id}:${next.dir}`);
        return p;
      },
      { replace: true },
    );

  const setSearch = (next: string) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set('q', next);
        else p.delete('q');
        return p;
      },
      { replace: true },
    );

  const toggleFilter = (key: keyof typeof filters) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (filters[key]) p.delete(key);
        else p.set(key, '1');
        return p;
      },
      { replace: true },
    );

  const query = useInfiniteQuery({
    queryKey: ['vacuum', targetId, sortParam, debouncedSearch, filters, asOf],
    queryFn: ({ pageParam, signal }) =>
      vacuumAnalyzer(
        targetId,
        {
          ...asOf,
          sort: sortParam,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(pageParam != null && { cursor: pageParam }),
          never_vacuumed: filters.never_vacuumed,
          vacuum_due: filters.vacuum_due,
          analyze_due: filters.analyze_due,
          in_progress: filters.in_progress,
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(asOf, REFETCH.MEDIUM)),
  });
  const rows: VacuumAnalyzerRow[] = query.data?.pages.flatMap((p) => p.items) ?? [];

  const inProgress = useQuery({
    queryKey: ['vacuum.in_progress', targetId, asOf],
    queryFn: ({ signal }) => vacuumInProgress(targetId, asOf, { signal }),
    refetchInterval: pollEvery(asOf, REFETCH.FAST),
  });

  const summaryQ = useVacuumSummary(targetId, asOf, {
    query: { refetchInterval: pollEvery(asOf, REFETCH.MEDIUM) },
  });
  const deadQ = useVacuumDeadTuples(targetId, rangeParams, {
    query: { refetchInterval: pollEvery(rangeParams, REFETCH.MEDIUM) },
  });
  const clusterSpark = useMemo(
    () =>
      (deadQ.data?.points ?? [])
        .map((p) => p.dead_tuples)
        .filter((v): v is number => v != null),
    [deadQ.data],
  );
  const clusterNow = clusterSpark.length ? clusterSpark[clusterSpark.length - 1] : null;

  const columns: Column<VacuumAnalyzerRow>[] = [
    {
      id: 'relation',
      header: t('vacuum.cols.table'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(r.schema_name)}/${encodeURIComponent(r.relation)}`}
          className="text-decoration-none"
        >
          <span className="text-secondary">{r.database}.{r.schema_name}.</span>
          <strong>{r.relation}</strong>
        </Link>
      ),
      sortable: true,
    },
    {
      id: 'dead_ratio',
      header: t('vacuum.cols.deadRatio'),
      cell: (r) => (
        <span
          className={r.dead_ratio > 0.2 ? 'text-warning fw-medium' : undefined}
          title={r.dead_ratio > 0.2 ? t('vacuum.labels.deadRatioHigh') : undefined}
        >
          {fmtPct(r.dead_ratio)}
        </span>
      ),
      sortable: true,
      numeric: true,
    },
    {
      id: 'n_dead_tup',
      header: t('vacuum.cols.deadTuples'),
      cell: (r) => (
        <span className="d-inline-flex align-items-center justify-content-end gap-2">
          {r.dead_tuple_history.length >= 2 ? (
            <Sparkline
              values={r.dead_tuple_history}
              ariaLabel={t('vacuum.labels.deadTupleTrend')}
            />
          ) : null}
          {fmtCompact(r.n_dead_tup)}
        </span>
      ),
      sortable: true,
      numeric: true,
    },
    {
      id: 'n_mod_since_analyze',
      header: t('vacuum.cols.modifiedSinceAnalyze'),
      cell: (r) => fmtCompact(r.n_mod_since_analyze),
      sortable: true,
      numeric: true,
    },
    {
      id: 'last_vacuum',
      header: t('vacuum.cols.lastVacuum'),
      cell: (r) => fmtRelative(r.last_autovacuum ?? r.last_vacuum),
      sortable: true,
    },
    {
      id: 'last_analyze',
      header: t('vacuum.cols.lastAnalyze'),
      cell: (r) => fmtRelative(r.last_autoanalyze ?? r.last_analyze),
    },
    {
      id: 'frozen_xid_age',
      header: t('vacuum.cols.xidAge'),
      cell: (r) => (
        <span
          className={r.frozen_xid_age > 1_000_000_000 ? 'text-danger fw-medium' : undefined}
          title={
            r.frozen_xid_age > 1_000_000_000 ? t('vacuum.labels.wraparoundRisk') : undefined
          }
        >
          {fmtCompact(r.frozen_xid_age)}
        </span>
      ),
      sortable: true,
      numeric: true,
    },
    {
      id: 'status',
      header: t('vacuum.cols.status'),
      cell: (r) => (
        <div className="d-flex gap-1">
          {!r.autovacuum_enabled ? (
            <StatusBadge tone="secondary">{t('vacuum.labels.autoOff')}</StatusBadge>
          ) : null}
          {r.in_progress ? (
            <StatusBadge tone="primary">{t('vacuum.labels.statusRunning')}</StatusBadge>
          ) : null}
          {r.vacuum_due ? (
            <StatusBadge tone="warning">{t('vacuum.labels.statusVacuumDue')}</StatusBadge>
          ) : null}
          {r.analyze_due ? (
            <StatusBadge tone="warning">{t('vacuum.labels.statusAnalyzeDue')}</StatusBadge>
          ) : null}
        </div>
      ),
    },
  ];

  const inProgressItems = inProgress.data?.items ?? [];
  const summary = summaryQ.data;
  const xidAge = summary?.max_frozen_xid_age ?? 0;
  const xidTone: 'danger' | 'warning' | undefined =
    xidAge >= 1_500_000_000 ? 'danger' : xidAge >= 500_000_000 ? 'warning' : undefined;
  const xminSnap = xminSnapQ.isSuccess ? xminSnapQ.data : undefined;
  const xminHeld = Boolean(xminSnap?.sampled_at && xminSnap.oldest_xmin_source);
  const xminAge = xminSnap?.oldest_xmin_age ?? 0;
  let xminValue;
  if (xminSnapQ.isError) xminValue = t('common.unavailable');
  else if (xminSnapQ.isPending) xminValue = <Spinner ariaLabel={t('common.loading')} />;
  else if (!xminSnap?.sampled_at) xminValue = t('common.noSamples');
  else xminValue = xminHeld ? fmtCompact(xminAge) : t('vacuum.summary.xminNotHeld');

  const xminTone: 'danger' | 'warning' | 'success' | undefined = !xminHeld
    ? undefined
    : xminAge >= 500_000_000
      ? 'danger'
      : xminAge >= 100_000_000
        ? 'warning'
        : 'success';

  return (
    <>
      <PageHeader title={t('vacuum.title')} />

      <div className="pg-metric-grid mb-3">
        <MetricCard
          label={t('vacuum.summary.tablesVacuumDue')} help={t('vacuum.help.tablesVacuumDue')}
          value={summary ? fmtInt(summary.tables_vacuum_due) : '-'}
          hint={summary ? t('vacuum.summary.ofTotal', { count: summary.tables_total }) : undefined}
          tone={summary ? (summary.tables_vacuum_due > 0 ? 'warning' : 'success') : undefined}
        />
        <MetricCard
          label={t('vacuum.summary.maxXidAge')} help={t('vacuum.help.maxXidAge')}
          value={summary ? fmtCompact(summary.max_frozen_xid_age) : '-'}
          hint={t('vacuum.summary.wraparoundHint')}
          tone={xidTone}
        />
        <MetricCard
          label={t('vacuum.summary.oldestXmin')} help={t('vacuum.help.oldestXmin')}
          value={xminValue}
          sparkline={xminTrend}
          sparklineColorIndex={3}
          hint={
            xminHeld && xminSnap?.oldest_xmin_source
              ? xminSnap.oldest_xmin_source.replace(/_/g, ' ')
              : undefined
          }
          tone={xminTone}
        />
        <MetricCard
          label={t('vacuum.summary.clusterDeadTuples')} help={t('vacuum.help.clusterDeadTuples')}
          value={clusterNow != null ? fmtCompact(clusterNow) : '-'}
          hint={t('vacuum.summary.clusterDeadHint')}
          sparkline={clusterSpark}
          sparklineColorIndex={4}
        />
      </div>

      {inProgressItems.length > 0 ? (
        <div className="mb-3">
          <InProgressCard rows={inProgressItems} targetId={targetId} />
        </div>
      ) : null}

      <DetailCard title={t('vacuum.cards.tables')} className="mb-3" bodyClassName="p-0">
        <DataTable<VacuumAnalyzerRow>
          rows={rows}
          columns={columns}
          rowKey={(r) => `${r.database}|${r.schema_name}|${r.relation}`}
          caption={t('vacuum.captions.tables')}
          sort={sort}
          onSortChange={setSort}
          search={urlSearch}
          onSearchChange={setSearch}
          searchPlaceholder={t('common.search')}
          toolbarExtra={
            <div className="d-flex gap-1 flex-wrap">
              <FilterChip
                pressed={filters.vacuum_due}
                label={t('vacuum.labels.filterVacuumDue')}
                onClick={() => toggleFilter('vacuum_due')}
              />
              <FilterChip
                pressed={filters.analyze_due}
                label={t('vacuum.labels.filterAnalyzeDue')}
                onClick={() => toggleFilter('analyze_due')}
              />
              <FilterChip
                pressed={filters.in_progress}
                label={t('vacuum.labels.filterInProgress')}
                onClick={() => toggleFilter('in_progress')}
              />
              <FilterChip
                pressed={filters.never_vacuumed}
                label={t('vacuum.labels.filterNeverVacuumed')}
                onClick={() => toggleFilter('never_vacuumed')}
              />
            </div>
          }
          hasNextPage={query.hasNextPage}
          fetchNextPage={query.fetchNextPage}
          isFetchingNextPage={query.isFetchingNextPage}
          isLoading={query.isLoading}
          isFetching={query.isFetching}
          emptyState={
            <EmptyState title={t('vacuum.empty.noSnapshots')} />
          }
        />
      </DetailCard>

      <div className="mb-3">
        <VacuumRunsTable targetId={targetId} range={rangeParams} />
      </div>

      <div className="mb-3">
        <DetailCard title={t('vacuum.cards.xminHorizon', { window: rangeLabel })} help={t('vacuum.help.xminHorizon')}>
          <Compared current={xminSeriesQ.data?.points ?? []} previous={xminSeriesWas?.points}>
            {(points) => (
              <XminHorizonChart points={points} windowMinutes={rangeParams.minutes} isLoading={xminSeriesQ.isLoading} />
            )}
          </Compared>
        </DetailCard>
      </div>

      <div className="mb-3">
        <XminHoldersCard
          holders={xminSeriesQ.data?.holders ?? []}
          window={rangeLabel}
          targetId={targetId}
        />
      </div>
    </>
  );
}

function InProgressCard({
  rows,
  targetId,
}: {
  rows: VacuumProgressRow[];
  targetId: string;
}) {
  const { t } = useTranslation();
  const columns: Column<VacuumProgressRow>[] = [
    {
      id: 'relation',
      header: t('vacuum.cols.table'),
      cell: (p) => <RelationLink targetId={targetId} row={p} />,
    },
    {
      id: 'phase',
      header: t('vacuum.cols.phase'),
      cell: (p) => <span className="small">{p.phase}</span>,
    },
    {
      id: 'heap_progress',
      header: t('vacuum.cols.heapProgress'),
      numeric: true,
      cell: (p) => (
        <span className="small">
          {fmtCompact(p.heap_blks_scanned)} / {fmtCompact(p.heap_blks_total)} (
          {fmtPct(p.heap_blks_total > 0 ? p.heap_blks_scanned / p.heap_blks_total : 0)})
        </span>
      ),
    },
    {
      id: 'num_dead_tuples',
      header: t('vacuum.cols.deadItems'),
      numeric: true,
      cell: (p) => fmtCompact(p.num_dead_tuples),
    },
    {
      id: 'started',
      header: t('vacuum.cols.started'),
      cell: (p) => <span className="small text-secondary">{fmtRelative(p.sampled_at)}</span>,
    },
  ];
  return (
    <DetailCard title={t('vacuum.cards.inProgress', { count: rows.length })} help={t('vacuum.help.inProgress')} bodyClassName="p-0">
      <DataTable<VacuumProgressRow>
        rows={rows}
        columns={columns}
        rowKey={(p) => `${p.pid}-${p.database}-${p.schema_name}-${p.relation}`}
        caption={t('vacuum.captions.inProgress')}
      />
    </DetailCard>
  );
}

function XminHorizonChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: XminHorizonSeriesPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        backend: p.backend_xmin_age,
        slot: p.replication_slot_xmin_age,
        prepared: p.prepared_xact_xmin_age,
      })),
    [points],
  );

  if (points.length === 0 && !isLoading) {
    return <EmptyState title={t('vacuum.empty.noXminSamplesInWindow')} />;
  }

  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={240}
      yFormatter={fmtCompact}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => t('vacuum.labels.xids', { value: fmtCompact(n) })}
      isLoading={isLoading}
      series={[
        { dataKey: 'backend', label: t('vacuum.series.backend'), colorIndex: 0 },
        { dataKey: 'slot', label: t('vacuum.series.replicationSlot'), colorIndex: 3 },
        { dataKey: 'prepared', label: t('vacuum.series.preparedXact'), colorIndex: 4 },
      ]}
    />
  );
}

function XminHoldersCard({
  holders,
  window,
  targetId,
}: {
  holders: XminHorizonHolder[];
  window: string;
  targetId: string;
}) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | undefined>({
    id: 'peak_age',
    dir: 'desc',
  });
  const columns: Column<XminHorizonHolder>[] = [
    {
      id: 'source',
      header: t('vacuum.cols.source'),
      cell: (h) => <span className="small text-secondary">{h.source}</span>,
      sortable: true,
    },
    {
      id: 'holder',
      header: t('vacuum.cols.holder'),
      cell: (h) => <code className="small">{h.holder}</code>,
      sortable: true,
    },
    {
      id: 'database',
      header: t('vacuum.cols.database'),
      cell: (h) =>
        h.database ? <span className="small">{h.database}</span>
                   : <span className="text-secondary">-</span>,
      sortable: true,
    },
    {
      id: 'application_name',
      header: t('vacuum.cols.app'),
      cell: (h) =>
        h.application_name
          ? <span className="small">{h.application_name}</span>
          : <span className="text-secondary">-</span>,
      sortable: true,
    },
    {
      id: 'query',
      header: t('vacuum.cols.query'),
      cell: (h) => {
        if (!h.query_text) return <span className="text-secondary">-</span>;
        const code = (
          <code
            className="small d-inline-block text-truncate"
            style={{ maxWidth: 360 }}
            title={h.query_text}
          >
            <HighlightedSql text={h.query_text} maxChars={300} />
          </code>
        );
        if (h.query_fingerprint && h.query_fingerprint !== '0') {
          return (
            <Link
              to={`/t/${targetId}/queries/${h.query_fingerprint}${h.database ? `?db=${encodeURIComponent(h.database)}` : ''}`}
              className="text-decoration-none"
            >
              {code}
            </Link>
          );
        }
        return code;
      },
    },
    {
      id: 'xact_age',
      header: t('vacuum.cols.txAge'),
      cell: (h) =>
        h.xact_age_seconds != null
          ? <span className="small">{fmtMs(h.xact_age_seconds * 1000)}</span>
          : <span className="text-secondary">-</span>,
      sortable: true,
      numeric: true,
    },
    {
      id: 'peak_age',
      header: t('vacuum.cols.peakAge'),
      cell: (h) => fmtCompact(h.peak_age),
      sortable: true,
      numeric: true,
    },
    {
      id: 'last_seen',
      header: t('vacuum.cols.lastSeen'),
      cell: (h) => (
        <span className="small text-secondary">{fmtRelative(h.last_seen)}</span>
      ),
      sortable: true,
    },
    {
      id: 'client_addr',
      header: t('vacuum.cols.client'),
      cell: (h) =>
        h.client_addr ? <code className="small">{h.client_addr}</code>
                      : <span className="text-secondary">-</span>,
      sortable: true,
      hiddenByDefault: true,
    },
  ];
  const sorted = useSorted(holders, sort, HOLDER_SORT);

  return (
    <DetailCard title={t('vacuum.cards.xminHolders', { window })} help={t('vacuum.help.xminHolders')} bodyClassName="p-0">
      {holders.length === 0 ? (
        <EmptyState title={t('vacuum.empty.noHolders')} />
      ) : (
        <DataTable
          rows={sorted}
          columns={columns}
          rowKey={(h) => `${h.source}|${h.holder}`}
          caption={t('vacuum.captions.xminHolders')}
          sort={sort}
          onSortChange={setSort}
        />
      )}
    </DetailCard>
  );
}
