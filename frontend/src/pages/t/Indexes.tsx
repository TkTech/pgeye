import { useEffect, useMemo, type ComponentProps } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';

import { listIndexes, useIndexSummary } from '@/lib/generated/collection/collection';
import type { IndexInsightRow, IndexSummaryOut } from '@/lib/generated/models';
import { RecommendationsCard } from './indexes/RecommendationsCard';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { FilterChip } from '@/components/common/FilterChip';
import { Sparkline } from '@/components/charts/Sparkline';
import { MetricCard } from '@/components/charts/MetricCard';
import { StatusBadge } from '@/components/common/StatusBadge';
import { fmtBytes, fmtCompact, fmtPct } from '@/lib/format';
import { useDebounced } from '@/lib/useDebounced';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { versus } from '@/lib/versus';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';

const DEFAULT_SORT = 'size_bytes:desc';

const UNUSED_MIN_WINDOW_MINUTES = 7 * 24 * 60;

type BadgeTone = NonNullable<ComponentProps<typeof StatusBadge>['tone']>;

export default function IndexesPage() {
  const { t } = useTranslation();
  const { hash } = useLocation();
  useEffect(() => {
    if (hash === '#index-recommendations') document.getElementById('index-recommendations')?.scrollIntoView();
  }, [hash]);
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
  const bools = {
    unused: params.get('unused') === '1',
    invalid: params.get('invalid') === '1',
  };
  const expanded = params.get('expanded') === '1';
  const method = params.get('method') ?? '';

  const debouncedSearch = useDebounced(urlSearch, 300);
  const listWindow = bools.unused && timeParams.minutes < UNUSED_MIN_WINDOW_MINUTES ? '7d' : rangeLabel;
  const canJudgeUnused = bools.unused || timeParams.minutes >= UNUSED_MIN_WINDOW_MINUTES;

  const setSort = (next: SortState | undefined) => {
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (!next) p.delete('sort');
        else p.set('sort', `${next.id}:${next.dir}`);
        return p;
      },
      { replace: true },
    );
  };

  const setSearch = (next: string) => {
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set('q', next);
        else p.delete('q');
        return p;
      },
      { replace: true },
    );
  };

  const setMethod = (next: string) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set('method', next);
        else p.delete('method');
        return p;
      },
      { replace: true },
    );

  const toggleBool = (key: keyof typeof bools) => {
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (bools[key]) p.delete(key);
        else p.set(key, '1');
        return p;
      },
      { replace: true },
    );
  };

  const asOf = useAsOf();
  const summaryQ = useIndexSummary(targetId, asOf, {
    query: { refetchInterval: pollEvery(asOf, REFETCH.MEDIUM) },
  });

  const methodChips = summaryQ.data?.methods ?? [];

  const query = useInfiniteQuery({
    queryKey: [
      'indexes', targetId, sortParam, debouncedSearch, bools, expanded, method,
      timeParams, compareUntil,
    ],
    queryFn: ({ pageParam, signal }) =>
      listIndexes(
        targetId,
        {
          ...timeParams,
          ...(compareUntil && { compare_until: compareUntil }),
          sort: sortParam,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(pageParam != null && { cursor: pageParam }),
          unused: bools.unused,
          invalid: bools.invalid,
          ...(method && { method }),
          expanded,
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(asOf, REFETCH.MEDIUM)),
    placeholderData: keepPreviousData,
  });
  const rows: IndexInsightRow[] = query.data?.pages.flatMap((p) => p.items) ?? [];

  const columns: Column<IndexInsightRow>[] = [
    {
      id: 'index_name',
      header: t('indexes.cols.index'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/indexes/${encodeURIComponent(r.database)}/${encodeURIComponent(
            r.schema_name,
          )}/${encodeURIComponent(r.relation)}/${encodeURIComponent(r.index_name)}`}
          className="text-decoration-none"
        >
          <code className="small">{r.index_name}</code>
        </Link>
      ),
      sortable: true,
    },
    {
      id: 'table',
      header: t('indexes.cols.table'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(
            r.schema_name,
          )}/${encodeURIComponent(r.relation)}`}
          className="text-decoration-none"
        >
          <span className="text-secondary">{r.database}.{r.schema_name}.</span>
          <strong>{r.relation}</strong>
        </Link>
      ),
    },
    {
      id: 'method',
      header: t('indexes.cols.method'),
      cell: (r) =>
        r.method ? (
          <span className="small">{r.method}</span>
        ) : (
          <span className="text-secondary" title={t('indexes.labels.methodUnknown')}>
            -
          </span>
        ),
    },
    {
      id: 'flags',
      header: t('indexes.cols.flags'),
      cell: (r) => {
        const isUnused =
          canJudgeUnused && r.has_usage_history && r.idx_scan === 0 && !r.is_primary && !r.is_unique && r.is_valid;
        const flags: { id: string; label: string; hint: string; tone: BadgeTone }[] = [];
        if (r.is_primary) {
          flags.push({
            id: 'pk',
            label: t('indexes.labels.pk'),
            hint: t('indexes.labels.primaryKeyHint'),
            tone: 'secondary',
          });
        }
        if (r.is_unique && !r.is_primary) {
          flags.push({
            id: 'unq',
            label: t('indexes.labels.unq'),
            hint: t('indexes.labels.uniqueHint'),
            tone: 'secondary',
          });
        }
        if (!r.is_valid) {
          flags.push({
            id: 'invalid',
            label: t('indexes.labels.invalid'),
            hint: t('indexes.labels.invalidHint'),
            tone: 'danger',
          });
        }
        if (isUnused) {
          flags.push({
            id: 'unused',
            label: t('indexes.labels.unused'),
            hint: t('indexes.labels.unusedHint'),
            tone: 'warning',
          });
        }
        return (
          <div className="d-flex gap-1 flex-wrap">
            {flags.map((f) => (
              <span key={f.id} title={f.hint}>
                <StatusBadge tone={f.tone}>{f.label}</StatusBadge>
              </span>
            ))}
          </div>
        );
      },
    },
    {
      id: 'size_bytes',
      header: t('indexes.cols.size'),
      cell: (r) => {
        const spark = r.size_history ?? [];
        return (
          <span className="d-inline-flex align-items-center justify-content-end gap-2">
            {spark.length >= 2 ? (
              <Sparkline values={spark} ariaLabel={t('indexes.labels.sizeTrend')} />
            ) : null}
            {fmtBytes(r.size_bytes)}
          </span>
        );
      },
      sortable: true,
      numeric: true,
    },
    {
      id: 'idx_scan',
      header: t('indexes.cols.scans', { window: listWindow }),
      cell: (r) => fmtCompact(r.idx_scan),
      change: (r) => versus(r.idx_scan, r.was?.idx_scan, fmtCompact),
      sortable: true,
      numeric: true,
    },
    {
      id: 'blks_per_scan',
      header: t('indexes.cols.blocksPerScan'),
      cell: (r) =>
        r.idx_scan === 0 ? (
          <span className="text-secondary">-</span>
        ) : (
          <span title={t('indexes.labels.blocksPerScanHint')}>
            {r.blks_per_scan < 10
              ? r.blks_per_scan.toFixed(1)
              : fmtCompact(Math.round(r.blks_per_scan))}
          </span>
        ),
      sortable: true,
      numeric: true,
    },
    {
      id: 'idx_blks_read',
      header: t('indexes.cols.blocksRead'),
      cell: (r) => fmtCompact(r.idx_blks_read),
      change: (r) => versus(r.idx_blks_read, r.was?.idx_blks_read, fmtCompact),
      sortable: true,
      numeric: true,
      hiddenByDefault: true,
    },
    {
      id: 'cache_hit',
      header: t('indexes.cols.cacheHit'),
      // Both counters at zero means the index went untouched in the window,
      // which is not a 0% hit rate - say nothing rather than something wrong.
      cell: (r) => {
        const total = r.idx_blks_hit + r.idx_blks_read;
        if (total === 0) return <span className="text-secondary">-</span>;
        const ratio = r.idx_blks_hit / total;
        return (
          <span
            className={ratio < 0.9 ? 'text-warning' : undefined}
            title={t('indexes.labels.cacheHitDetail', {
              hit: fmtCompact(r.idx_blks_hit),
              read: fmtCompact(r.idx_blks_read),
            })}
          >
            {fmtPct(ratio)}
          </span>
        );
      },
      numeric: true,
    },
    { id: 'idx_tup_read', header: t('indexes.cols.tuplesRead'), cell: (r) => fmtCompact(r.idx_tup_read), change: (r) => versus(r.idx_tup_read, r.was?.idx_tup_read, fmtCompact), sortable: true, numeric: true, hiddenByDefault: true },
    { id: 'idx_tup_fetch', header: t('indexes.cols.tuplesFetched'), cell: (r) => fmtCompact(r.idx_tup_fetch), change: (r) => versus(r.idx_tup_fetch, r.was?.idx_tup_fetch, fmtCompact), sortable: true, numeric: true, hiddenByDefault: true },
  ];

  const filterChips = (
    <div className="d-flex gap-2 flex-wrap align-items-center">
      <FilterChip
        pressed={expanded}
        label={expanded ? t('indexes.showRolledUp') : t('indexes.showLeaves')}
        title={expanded ? t('indexes.expandedHint') : t('indexes.rolledUpHint')}
        onClick={() =>
          setParams(
            (prev) => {
              const p = new URLSearchParams(prev);
              if (expanded) p.delete('expanded');
              else p.set('expanded', '1');
              return p;
            },
            { replace: true },
          )
        }
      />

      <span className="vr mx-1" aria-hidden="true" />

      <div className="d-flex gap-1 flex-wrap">
        <FilterChip
          pressed={bools.unused}
          label={t('indexes.filterUnused')}
          title={timeParams.minutes >= UNUSED_MIN_WINDOW_MINUTES ? undefined : t('indexes.unusedFixedWindow')}
          onClick={() => toggleBool('unused')}
        />
        <FilterChip
          pressed={bools.invalid}
          label={t('indexes.filterInvalid')}
          onClick={() => toggleBool('invalid')}
        />
        {methodChips.map((m) => (
          <FilterChip
            key={m.method}
            pressed={method === m.method}
            label={m.method}
            onClick={() => setMethod(method === m.method ? '' : m.method)}
          />
        ))}
      </div>
    </div>
  );

  return (
    <>
      <PageHeader title={t('indexes.title')} />
      <CardStack>
        <IndexSummaryTiles data={summaryQ.data} />

        <DetailCard
          title={t('indexes.cards.indexes', { window: listWindow })}
          bodyClassName="p-0"
        >
          <DataTable<IndexInsightRow>
            rows={rows}
            columns={columns}
            rowKey={(r) => `${r.database}|${r.schema_name}|${r.relation}|${r.index_name}`}
            sort={sort}
            onSortChange={setSort}
            search={urlSearch}
            onSearchChange={setSearch}
            searchPlaceholder={t('common.search')}
            toolbarExtra={filterChips}
            hasNextPage={query.hasNextPage}
            fetchNextPage={query.fetchNextPage}
            isFetchingNextPage={query.isFetchingNextPage}
            isLoading={query.isLoading}
            isFetching={query.isFetching}
            caption={t('indexes.title')}
          />
        </DetailCard>
        <RecommendationsCard target={targetId} />
      </CardStack>
    </>
  );
}

function IndexSummaryTiles({ data }: { data: IndexSummaryOut | undefined }) {
  const { t } = useTranslation();
  const days = data ? Math.round(data.unused_window_minutes / (60 * 24)) : 0;
  return (
    <div className="pg-metric-grid">
      <MetricCard
        label={t('indexes.summary.total')} help={t('indexes.help.total')}
        value={data ? fmtCompact(data.indexes_total) : '-'}
        hint={t('indexes.summary.totalHint')}
      />
      <MetricCard
        label={t('indexes.summary.size')} help={t('indexes.help.size')}
        value={data ? fmtBytes(data.index_bytes) : '-'}
        hint={t('indexes.summary.sizeHint')}
      />
      <MetricCard
        label={t('indexes.summary.unused', { days })} help={t('indexes.help.unused')}
        value={data ? fmtCompact(data.unused_count) : '-'}
        hint={
          data && data.unused_count > 0
            ? t('indexes.summary.unusedHint', { size: fmtBytes(data.unused_bytes) })
            : t('indexes.summary.unusedNone')
        }
        tone={data && data.unused_count > 0 ? 'warning' : undefined}
      />
      <MetricCard
        label={t('indexes.summary.invalid')} help={t('indexes.help.invalid')}
        value={data ? fmtCompact(data.invalid_count) : '-'}
        hint={t('indexes.summary.invalidHint')}
        tone={data && data.invalid_count > 0 ? 'danger' : data ? 'success' : undefined}
      />
    </div>
  );
}
