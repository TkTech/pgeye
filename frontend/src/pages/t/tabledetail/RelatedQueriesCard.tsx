import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';

import { listStatements } from '@/lib/generated/collection/collection';
import type { StatementRow } from '@/lib/generated/models';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { useStatementColumns } from '@/components/queries/statementColumns';
import { StatementFilterChips } from '@/components/queries/StatementFilters';
import { parseKind } from '@/lib/statementKind';
import { useDebounced } from '@/lib/useDebounced';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';

interface Props {
  targetId: string;
  database: string;
  schemaName: string;
  relation: string;
  range: WindowParams;
  compareUntil: string | undefined;
}

export function RelatedQueriesCard({
  targetId,
  database,
  schemaName,
  relation,
  range,
  compareUntil,
}: Props) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | undefined>({ id: 'total_time', dir: 'desc' });
  const sortParam = sort ? `${sort.id}:${sort.dir}` : 'total_time:desc';
  const [params, setParams] = useSearchParams();
  const kind = parseKind(params.get('kind'));
  const search = params.get('rq') ?? '';
  const debouncedSearch = useDebounced(search, 300);

  const setParam = (key: string, next: string | undefined) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next) p.set(key, next);
        else p.delete(key);
        return p;
      },
      { replace: true },
    );

  const query = useInfiniteQuery({
    queryKey: [
      'statements', targetId, database, schemaName, relation,
      sortParam, kind, debouncedSearch, range, compareUntil,
    ],
    queryFn: ({ pageParam, signal }) =>
      listStatements(
        targetId,
        {
          ...range,
          ...(compareUntil && { compare_until: compareUntil }),
          sort: sortParam,
          ...(kind && { kind }),
          ...(debouncedSearch && { q: debouncedSearch }),
          database,
          schema_name: schemaName,
          relation,
          ...(pageParam != null && { cursor: pageParam }),
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(range, REFETCH.MEDIUM)),
    placeholderData: keepPreviousData,
  });

  const rows: StatementRow[] = useMemo(
    () => query.data?.pages.flatMap((p) => p.items) ?? [],
    [query.data],
  );
  const ambiguous = query.data?.pages[0]?.name_unambiguous === false;
  const columns: Column<StatementRow>[] = useStatementColumns({ targetId, scoped: true });

  return (
    <DetailCard
      title={t('tableDetail.cards.relatedQueries')}
      help={t('tableDetail.help.relatedQueries')}
      bodyClassName="p-0"
      actions={
        ambiguous ? (
          <span
            className="text-warning small"
            title={t('queries.labels.ambiguousNameTitle', { relation })}
          >
            {t('queries.labels.ambiguousName')}
          </span>
        ) : null
      }
    >
      <DataTable<StatementRow>
        rows={rows}
        columns={columns}
        rowKey={(r) => `${r.fingerprint}|${r.database}|${r.username}`}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={(next) => setParam('rq', next || undefined)}
        searchPlaceholder={t('common.search')}
        toolbarExtra={
          <StatementFilterChips kind={kind} onChange={(next) => setParam('kind', next)} />
        }
        caption={t('tableDetail.captions.relatedQueries')}
        hasNextPage={query.hasNextPage}
        fetchNextPage={query.fetchNextPage}
        isFetchingNextPage={query.isFetchingNextPage}
        isLoading={query.isLoading}
        isFetching={query.isFetching}
        emptyState={<EmptyState title={t('tableDetail.empty.noRelatedQueries')} />}
      />
    </DetailCard>
  );
}
