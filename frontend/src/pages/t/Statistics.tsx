import { useMemo } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';

import {
  listStatsRelations,
  useGetStatsCoverage,
} from '@/lib/generated/collection/collection';
import type { StatsRelationRow } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { FilterChip } from '@/components/common/FilterChip';
import { MetricCard } from '@/components/charts/MetricCard';
import { fmtCompact, fmtPct, fmtRelative } from '@/lib/format';
import { useDebounced } from '@/lib/useDebounced';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';

const DEFAULT_SORT = 'seq_scan:desc';

export default function StatisticsPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const [params, setParams] = useSearchParams();
  const { params: timeParams, window: rangeLabel, compareUntil } = useTimeRange('full');

  const sortParam = params.get('sort') ?? DEFAULT_SORT;
  const sort: SortState | undefined = useMemo(() => {
    const [id, dir] = sortParam.split(':');
    if (!id || (dir !== 'asc' && dir !== 'desc')) return undefined;
    return { id, dir };
  }, [sortParam]);
  const urlSearch = params.get('q') ?? '';
  const missingStats = params.get('missing') === '1';
  const debouncedSearch = useDebounced(urlSearch, 300);

  const setParam = (key: string, value: string | null) => {
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (value) p.set(key, value);
        else p.delete(key);
        return p;
      },
      { replace: true },
    );
  };

  const asOf = useAsOf();
  const coverage = useGetStatsCoverage(targetId, asOf, {
    query: { enabled: Boolean(targetId), refetchInterval: pollEvery(asOf, REFETCH.CONFIG) },
  });

  const query = useInfiniteQuery({
    queryKey: ['stats-relations', targetId, sortParam, debouncedSearch, missingStats, timeParams, compareUntil],
    queryFn: ({ pageParam, signal }) =>
      listStatsRelations(
        targetId,
        {
          ...timeParams,
          ...(compareUntil && { compare_until: compareUntil }),
          sort: sortParam,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(pageParam != null && { cursor: pageParam }),
          missing_stats: missingStats,
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(asOf, REFETCH.MEDIUM)),
    placeholderData: keepPreviousData,
  });
  const rows: StatsRelationRow[] = query.data?.pages.flatMap((p) => p.items) ?? [];

  const columns: Column<StatsRelationRow>[] = [
    {
      id: 'relation',
      header: t('statistics.cols.relation'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(r.schema_name)}/${encodeURIComponent(r.relation)}#columns`}
          className="text-decoration-none"
        >
          <span className="text-secondary">{r.database}.{r.schema_name}.</span>
          <strong>{r.relation}</strong>
        </Link>
      ),
      sortable: true,
    },
    {
      id: 'n_live_tup',
      header: t('statistics.cols.rows'),
      cell: (r) => fmtCompact(r.n_live_tup),
      sortable: true,
      numeric: true,
    },
    {
      id: 'seq_scan',
      header: t('statistics.cols.seqScan', { window: rangeLabel }),
      cell: (r) => fmtCompact(r.seq_scan),
      change: (r) => versus(r.seq_scan, r.was?.seq_scan, fmtCompact),
      sortable: true,
      numeric: true,
    },
    {
      id: 'idx_scan',
      header: t('statistics.cols.idxScan', { window: rangeLabel }),
      cell: (r) => fmtCompact(r.idx_scan),
      change: (r) => versus(r.idx_scan, r.was?.idx_scan, fmtCompact),
      sortable: true,
      numeric: true,
    },
    {
      id: 'analyzed_columns',
      header: t('statistics.cols.analyzed'),
      cell: (r) => {
        const incomplete = r.analyzed_columns < r.total_columns;
        return (
          <span
            className={incomplete ? 'text-warning' : undefined}
            title={incomplete ? t('statistics.labels.incompleteHint') : undefined}
          >
            {r.analyzed_columns} / {r.total_columns}
            {incomplete ? (
              <span className="visually-hidden"> {t('statistics.labels.incomplete')}</span>
            ) : null}
          </span>
        );
      },
      sortable: true,
      numeric: true,
    },
    {
      id: 'last_analyze',
      header: t('statistics.cols.lastAnalyze'),
      cell: (r) => (r.last_analyze ? fmtRelative(r.last_analyze) : '-'),
      sortable: true,
    },
    {
      id: 'n_mod_since_analyze',
      header: t('statistics.cols.modSince'),
      cell: (r) => fmtCompact(r.n_mod_since_analyze),
      sortable: true,
      numeric: true,
      hiddenByDefault: true,
    },
  ];

  const cov = coverage.data;
  const helperMissing = Boolean(cov && !cov.via_helper && cov.relations_with_stats > 0);

  const sources = Object.entries(cov?.extended_stats_sources ?? {});
  const direct = sources.filter(([, source]) => source === 'direct').map(([db]) => db);
  const failed = sources.filter(([, source]) => source === 'failed').map(([db]) => db);

  return (
    <>
      <PageHeader title={t('statistics.title')} />

      {cov ? (
        <div className="row g-3 mb-3">
          <div className="col-md">
            <MetricCard
              label={t('statistics.metrics.coverage')} help={t('statistics.help.coverage')}
              value={`${fmtCompact(cov.relations_with_stats)} / ${fmtCompact(cov.relations_total)}`}
              hint={helperMissing ? t('statistics.metrics.coverageNoHelper') : t('statistics.metrics.coverageHint')}
              tone={
                helperMissing ? 'warning'
                : cov.relations_total > 0 && cov.relations_with_stats < cov.relations_total ? 'warning'
                : undefined
              }
            />
          </div>
          <div className="col-md">
            <MetricCard
              label={t('statistics.metrics.columns')} help={t('statistics.help.columns')}
              value={`${fmtCompact(cov.columns_analyzed)} / ${fmtCompact(cov.columns_total)}`}
              hint={
                cov.columns_total > 0
                  ? t('statistics.metrics.columnsHint', {
                      pct: fmtPct(cov.columns_analyzed / cov.columns_total),
                    })
                  : undefined
              }
            />
          </div>
          <div className="col-md">
            <MetricCard
              label={t('statistics.metrics.neverAnalyzed')} help={t('statistics.help.neverAnalyzed')}
              value={fmtCompact(cov.relations_never_analyzed)}
              hint={t('statistics.metrics.neverAnalyzedHint')}
              tone={cov.relations_never_analyzed > 0 ? 'warning' : undefined}
            />
          </div>
          <div className="col-md">
            <MetricCard
              label={t('statistics.metrics.stale')} help={t('statistics.help.stale')}
              value={fmtCompact(cov.relations_stale)}
              hint={t('statistics.metrics.staleHint')}
              tone={cov.relations_stale > 0 ? 'danger' : undefined}
            />
          </div>
          <div className="col-md">
            <MetricCard
              label={t('statistics.metrics.collected')} help={t('statistics.help.collected')}
              value={cov.stats_sampled_at ? fmtRelative(cov.stats_sampled_at) : '-'}
              hint={t('statistics.metrics.collectedHint')}
            />
          </div>
        </div>
      ) : null}

      {helperMissing || direct.length > 0 || failed.length > 0 ? (
        <div className="alert alert-warning py-2 px-3 small" role="status">
          <strong>{t('statistics.coverageTitle')}</strong>
          {helperMissing && <div>{t('statistics.coverageBody', {
            withStats: cov?.relations_with_stats ?? 0, total: cov?.relations_total ?? 0,
          })}</div>}
          {direct.length > 0 && <div>{t('statistics.extendedDirect', { databases: direct.join(', ') })}</div>}
          {failed.length > 0 && <div>{t('statistics.extendedFailed', { databases: failed.join(', ') })}</div>}
          {(helperMissing || direct.length > 0) && <code>{t('statistics.coverageHelp')}</code>}
        </div>
      ) : null}

      <DetailCard title={t('statistics.cards.relations')} bodyClassName="p-0">
        <DataTable<StatsRelationRow>
          rows={rows}
          columns={columns}
          rowKey={(r) => `${r.database}|${r.schema_name}|${r.relation}`}
          sort={sort}
          onSortChange={(next) => setParam('sort', next ? `${next.id}:${next.dir}` : null)}
          search={urlSearch}
          onSearchChange={(next) => setParam('q', next || null)}
          searchPlaceholder={t('common.search')}
          toolbarExtra={
            <FilterChip
              pressed={missingStats}
              label={t('statistics.filterMissing')}
              onClick={() => setParam('missing', missingStats ? null : '1')}
            />
          }
          hasNextPage={query.hasNextPage}
          fetchNextPage={query.fetchNextPage}
          isFetchingNextPage={query.isFetchingNextPage}
          isLoading={query.isLoading}
          isFetching={query.isFetching}
          caption={t('statistics.captions.relations')}
        />
      </DetailCard>
    </>
  );
}
