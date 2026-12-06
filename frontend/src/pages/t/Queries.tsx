import { queryEvents } from './annotations/scopes';
import { PageAnnotations } from './annotations/PageAnnotations';
import { useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';

import {
  listStatements,
  useStatementClusterSeries,
} from '@/lib/generated/collection/collection';
import type {
  StatementRow,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DetailCard } from '@/components/common/DetailCard';
import { MissingStatStatementsBanner } from '@/components/common/MissingStatStatementsBanner';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { useStatementColumns } from '@/components/queries/statementColumns';
import { StatementFilterChips } from '@/components/queries/StatementFilters';
import { canSortByChange, statementSort } from '@/components/queries/statementColumns';
import { parseKind, type StatementKind } from '@/lib/statementKind';
import { Compared } from '@/components/charts/Compared';
import { ClusterQueryTimeChart } from '@/components/queries/ClusterQueryTimeChart';
import { useDebounced } from '@/lib/useDebounced';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';

const DEFAULT_SORT = 'total_time:desc';

export default function QueriesPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const [params, setParams] = useSearchParams();
  const { params: timeParams, window: rangeLabel, compareParams, compareQuery, compareUntil } = useTimeRange('metrics');
  const [byChange, setByChange] = useState(false);

  const sortParam = params.get('sort') ?? DEFAULT_SORT;
  const sort: SortState | undefined = useMemo(() => {
    const [id, dir] = sortParam.split(':');
    if (!id || (dir !== 'asc' && dir !== 'desc')) return undefined;
    return { id, dir };
  }, [sortParam]);
  const urlSearch = params.get('q') ?? '';
  const debouncedSearch = useDebounced(urlSearch, 300);
  const kind = parseKind(params.get('kind'));

  const setKind = (next: StatementKind) => {
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set('kind', next);
        else p.delete('kind');
        return p;
      },
      { replace: true },
    );
  };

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

  const clusterSeriesQ = useStatementClusterSeries(
    targetId,
    timeParams,
    { query: { refetchInterval: pollEvery(timeParams, REFETCH.SLOW) } },
  );
  const clusterSeriesWas = useStatementClusterSeries(targetId, compareParams, { query: compareQuery }).data;

  const serverSort = statementSort(sortParam, byChange && compareUntil !== undefined);

  const query = useInfiniteQuery({
    queryKey: ['statements', targetId, serverSort, debouncedSearch, kind, timeParams, compareUntil],
    queryFn: ({ pageParam, signal }) =>
      listStatements(
        targetId,
        {
          ...timeParams,
          ...(compareUntil && { compare_until: compareUntil }),
          sort: serverSort,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(kind && { kind }),
          ...(pageParam != null && { cursor: pageParam }),
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(timeParams, REFETCH.LIVE)),
    placeholderData: keepPreviousData,
  });
  const rows: StatementRow[] = query.data?.pages.flatMap((p) => p.items) ?? [];

  const columns: Column<StatementRow>[] = useStatementColumns({ targetId });

  return (
    <PageAnnotations tier="metrics" compact kinds={queryEvents}>
      <PageHeader title={t('queries.title')} actions={<Link className="btn btn-sm btn-outline-secondary" to={`/t/${targetId}/planner`}>{t('planner.title')}</Link>} />
      <CardStack>
        <MissingStatStatementsBanner targetId={targetId} />
        <DetailCard title={t('queries.cards.queryTime', { window: rangeLabel })} help={t('queries.help.queryTime')}>
          <Compared current={clusterSeriesQ.data?.points ?? []} previous={clusterSeriesWas?.points}>
            {(points) => (
              <ClusterQueryTimeChart
                points={points}
                windowMinutes={timeParams.minutes}
                isLoading={clusterSeriesQ.isLoading}
              />
            )}
          </Compared>
        </DetailCard>
        <DetailCard
          title={t('queries.cards.statements', { window: rangeLabel })} help={t('queries.help.statements')}
          bodyClassName="p-0"
        >
          <DataTable<StatementRow>
            rows={rows}
            columns={columns}
            rowKey={(r) => `${r.fingerprint}|${r.database}|${r.username}`}
            sort={sort}
            onSortChange={setSort}
            search={urlSearch}
            onSearchChange={setSearch}
            searchPlaceholder={t('common.search')}
            toolbarExtra={
              <StatementFilterChips
                kind={kind}
                onChange={setKind}
                byChange={byChange && canSortByChange(sortParam)}
                onByChange={compareUntil ? setByChange : undefined}
              />
            }
            hasNextPage={query.hasNextPage}
            fetchNextPage={query.fetchNextPage}
            isFetchingNextPage={query.isFetchingNextPage}
            isLoading={query.isLoading}
            isFetching={query.isFetching}
            caption={t('queries.title')}
          />
        </DetailCard>
      </CardStack>
    </PageAnnotations>
  );
}
