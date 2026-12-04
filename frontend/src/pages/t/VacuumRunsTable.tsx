import { useMemo } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useInfiniteQuery } from '@tanstack/react-query';

import { vacuumRuns } from '@/lib/generated/collection/collection';
import type { VacuumRunWideRow } from '@/lib/generated/models';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { StatusBadge } from '@/components/common/StatusBadge';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { fmtCompact, fmtDuration, fmtInt, fmtPct, fmtRelative } from '@/lib/format';
import { useDebounced } from '@/lib/useDebounced';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';

export interface VacuumRunsScope {
  database: string;
  schema_name: string;
  relation: string;
}

const enc = encodeURIComponent;

const runHref = (targetId: string, r: VacuumRunWideRow) =>
  `/t/${targetId}/vacuum/runs/${enc(r.database)}/${enc(r.schema_name)}/${enc(r.relation)}/${r.pid}/${Math.floor(new Date(r.started_at).getTime() / 1000)}`;

export function VacuumRunsTable({
  targetId,
  range,
  scope,
}: {
  targetId: string;
  range: WindowParams;
  scope?: VacuumRunsScope;
}) {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();

  const sortParam = params.get('runs_sort') ?? 'started:desc';
  const sort: SortState | undefined = useMemo(() => {
    const [id, dir] = sortParam.split(':');
    if (!id || (dir !== 'asc' && dir !== 'desc')) return undefined;
    return { id, dir };
  }, [sortParam]);
  const urlSearch = params.get('runs_q') ?? '';
  const debouncedSearch = useDebounced(urlSearch, 300);

  const setSort = (next: SortState | undefined) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (!next) p.delete('runs_sort');
        else p.set('runs_sort', `${next.id}:${next.dir}`);
        return p;
      },
      { replace: true },
    );

  const setSearch = (next: string) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set('runs_q', next);
        else p.delete('runs_q');
        return p;
      },
      { replace: true },
    );

  const query = useInfiniteQuery({
    queryKey: ['vacuum.runs', targetId, sortParam, debouncedSearch, range, scope],
    queryFn: ({ pageParam, signal }) =>
      vacuumRuns(
        targetId,
        {
          ...range,
          ...scope,
          sort: sortParam,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(pageParam != null && { cursor: pageParam }),
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(range, REFETCH.MEDIUM)),
  });
  const rows: VacuumRunWideRow[] = query.data?.pages.flatMap((p) => p.items) ?? [];

  const columns: Column<VacuumRunWideRow>[] = [
    {
      id: 'relation',
      header: t('vacuum.cols.table'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/tables/${enc(r.database)}/${enc(r.schema_name)}/${enc(r.relation)}`}
          className="text-decoration-none"
        >
          <span className="text-secondary">{r.database}.{r.schema_name}.</span>
          <strong>{r.relation}</strong>
        </Link>
      ),
      sortable: true,
    },
    {
      id: 'started',
      header: t('vacuum.cols.started'),
      cell: (r) => (
        <Link to={runHref(targetId, r)} className="small text-decoration-none">
          {fmtRelative(r.started_at)}
        </Link>
      ),
      sortable: true,
    },
    {
      id: 'duration',
      header: t('vacuum.cols.duration'),
      numeric: true,
      cell: (r) => (
        <span className="small">
          {r.samples === 1
            ? t('vacuum.labels.lessThanOneSample')
            : fmtDuration(r.duration_seconds)}
        </span>
      ),
      sortable: true,
    },
    {
      id: 'heap_scanned',
      header: t('vacuum.cols.heapScanned'),
      numeric: true,
      cell: (r) => (
        <span className="small">
          {fmtCompact(r.heap_blks_scanned_max)} / {fmtCompact(r.heap_blks_total)} (
          {fmtPct(r.heap_blks_total > 0 ? r.heap_blks_scanned_max / r.heap_blks_total : 0)})
        </span>
      ),
      sortable: true,
    },
    {
      id: 'index_vacuum_passes',
      header: t('vacuum.cols.indexPasses'),
      numeric: true,
      cell: (r) => fmtInt(r.index_vacuum_passes),
      sortable: true,
    },
    {
      id: 'peak_dead_tuples',
      header: t('vacuum.cols.peakDeadItems'),
      numeric: true,
      cell: (r) => fmtCompact(r.peak_dead_tuples),
      sortable: true,
    },
    {
      id: 'running',
      header: <span className="visually-hidden">{t('vacuum.cols.status')}</span>,
      cell: (r) =>
        r.running ? <StatusBadge tone="info">{t('vacuum.labels.running')}</StatusBadge> : null,
    },
  ];

  return (
    <DetailCard title={t('vacuum.cards.recentRuns')} help={t('vacuum.help.recentRuns')} bodyClassName="p-0">
      <DataTable<VacuumRunWideRow>
        rows={rows}
        columns={columns}
        rowKey={(r) => `${r.pid}-${r.database}-${r.schema_name}-${r.relation}-${r.started_at}`}
        caption={t('vacuum.captions.recentRuns')}
        sort={sort}
        onSortChange={setSort}
        search={urlSearch}
        onSearchChange={setSearch}
        searchPlaceholder={t('common.search')}
        hasNextPage={query.hasNextPage}
        fetchNextPage={query.fetchNextPage}
        isFetchingNextPage={query.isFetchingNextPage}
        isLoading={query.isLoading}
        isFetching={query.isFetching}
        emptyState={<EmptyState title={t('vacuum.empty.noRuns')} />}
      />
    </DetailCard>
  );
}
