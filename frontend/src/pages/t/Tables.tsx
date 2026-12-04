import { useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import {
  listTables,
  storageDatabases,
  storageRelationDetail,
  storageRelations,
} from '@/lib/generated/collection/collection';
import type { TableRow } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { FilterChip } from '@/components/common/FilterChip';
import { Treemap, type TreemapNode } from '@/components/charts/Treemap';
import { fmtBytes, fmtCompact, fmtPct, fmtRelative } from '@/lib/format';
import { useDebounced } from '@/lib/useDebounced';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { versus } from '@/lib/versus';
import { pollFirstPage, REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { TableTiles } from './tabledetail/TableTiles';

interface Scope {
  database?: string;
  schema_name?: string;
  relation?: string;
}

const DEFAULT_SORT = 'total_bytes:desc';

export default function TablesPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const [params, setParams] = useSearchParams();
  const { params: timeParams, window: rangeLabel, compareParams, compareQuery, compareUntil } = useTimeRange('full');

  const dbParam = params.get('database') ?? undefined;
  const schemaParam = params.get('schema') ?? undefined;
  const relParam = params.get('relation') ?? undefined;
  const scope: Scope = useMemo(
    () => ({ ...(dbParam && { database: dbParam }), ...(schemaParam && { schema_name: schemaParam }), ...(relParam && { relation: relParam }) }),
    [dbParam, schemaParam, relParam],
  );
  const sortParam = params.get('sort') ?? DEFAULT_SORT;
  const sort: SortState | undefined = useMemo(() => {
    const [id, dir] = sortParam.split(':');
    if (!id || (dir !== 'asc' && dir !== 'desc')) return undefined;
    return { id, dir };
  }, [sortParam]);
  const urlSearch = params.get('q') ?? '';
  const neverVacuumedParam = params.get('never_vacuumed') === '1';
  const deadAbove20Param = params.get('dead_above_20') === '1';
  const unusedIdxParam = params.get('unused_idx') === '1';
  const bools = useMemo(
    () => ({
      never_vacuumed: neverVacuumedParam,
      dead_above_20: deadAbove20Param,
      unused_idx: unusedIdxParam,
    }),
    [neverVacuumedParam, deadAbove20Param, unusedIdxParam],
  );

  const debouncedSearch = useDebounced(urlSearch, 300);

  const [expanded, setExpanded] = useState(false);


  const updateParams = (
    fn: (next: URLSearchParams) => void,
    options: { replace?: boolean } = {},
  ) => {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        fn(next);
        return next;
      },
      { replace: options.replace ?? false },
    );
  };

  const setScope = (next: Scope) => {
    updateParams((p) => {
      if (next.database) p.set('database', next.database);
      else p.delete('database');
      if (next.schema_name) p.set('schema', next.schema_name);
      else p.delete('schema');
      if (next.relation) p.set('relation', next.relation);
      else p.delete('relation');
    });
  };

  const setSort = (next: SortState | undefined) => {
    updateParams(
      (p) => {
        if (!next) p.delete('sort');
        else p.set('sort', `${next.id}:${next.dir}`);
      },
      { replace: true },
    );
  };

  const setSearch = (next: string) => {
    updateParams(
      (p) => {
        if (next) p.set('q', next);
        else p.delete('q');
      },
      { replace: true },
    );
  };

  const toggleBool = (key: keyof typeof bools) => {
    updateParams(
      (p) => {
        if (bools[key]) p.delete(key);
        else p.set(key, '1');
      },
      { replace: true },
    );
  };


  const tablesQuery = useInfiniteQuery({
    queryKey: ['tables', targetId, sortParam, debouncedSearch, scope, bools, timeParams, compareUntil, expanded],
    queryFn: ({ pageParam, signal }) =>
      listTables(
        targetId,
        {
          ...timeParams,
          ...(compareUntil && { compare_until: compareUntil }),
          sort: sortParam,
          ...(debouncedSearch && { q: debouncedSearch }),
          ...(pageParam != null && { cursor: pageParam }),
          ...scope,
          never_vacuumed: bools.never_vacuumed,
          dead_above_20: bools.dead_above_20,
          unused_idx: bools.unused_idx,
          expanded,
        },
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: pollFirstPage(pollEvery(timeParams, REFETCH.FAST)),
    placeholderData: keepPreviousData,
  });
  const rows: TableRow[] = tablesQuery.data?.pages.flatMap((p) => p.items) ?? [];

  const columns: Column<TableRow>[] = [
    {
      id: 'table',
      header: t('tables.cols.table'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(r.schema_name)}/${encodeURIComponent(r.relation)}`}
          className="text-decoration-none"
        >
          <span className="text-secondary">{r.database}.{r.schema_name}.</span>
          <strong>{r.relation}</strong>
        </Link>
      ),
    },
    { id: 'total_bytes', header: t('tables.cols.size'), cell: (r) => fmtBytes(r.total_bytes), sortable: true, numeric: true },
    {
      id: 'growth_bytes',
      header: t('tables.cols.growth', { window: rangeLabel }),
      cell: (r) => {
        if (r.growth_bytes === 0) return <span className="text-secondary">-</span>;
        const sign = r.growth_bytes > 0 ? '+' : '';
        const tone = r.growth_bytes > 0 ? undefined : 'text-secondary';
        return <span className={tone}>{sign}{fmtBytes(r.growth_bytes)}</span>;
      },
      sortable: true,
      numeric: true,
      hiddenByDefault: true,
    },
    { id: 'seq_scan', header: t('tables.cols.seqScan', { window: rangeLabel }), cell: (r) => fmtCompact(r.seq_scan), change: (r) => versus(r.seq_scan, r.was?.seq_scan, fmtCompact), sortable: true, numeric: true },
    { id: 'idx_scan', header: t('tables.cols.idxScan', { window: rangeLabel }), cell: (r) => fmtCompact(r.idx_scan), change: (r) => versus(r.idx_scan, r.was?.idx_scan, fmtCompact), sortable: true, numeric: true },
    {
      id: 'writes',
      header: t('tables.cols.writes'),
      cell: (r) => fmtCompact(r.n_tup_ins + r.n_tup_upd + r.n_tup_del),
      change: (r) => versus(
        r.n_tup_ins + r.n_tup_upd + r.n_tup_del,
        r.was ? r.was.n_tup_ins + r.was.n_tup_upd + r.was.n_tup_del : undefined,
        fmtCompact,
      ),
      numeric: true,
    },
    { id: 'n_live_tup', header: t('tables.cols.live'), cell: (r) => fmtCompact(r.n_live_tup), sortable: true, numeric: true, hiddenByDefault: true },
    { id: 'n_dead_tup', header: t('tables.cols.dead'), cell: (r) => fmtCompact(r.n_dead_tup), sortable: true, numeric: true, hiddenByDefault: true },
    {
      id: 'dead_ratio',
      header: t('tables.cols.deadRatio'),
      cell: (r) => {
        const high = r.dead_ratio > 0.2;
        return (
          <span
            className={high ? 'text-warning' : undefined}
            title={high ? t('tables.labels.deadRatioHint') : undefined}
          >
            {fmtPct(r.dead_ratio)}
            {high ? <span className="visually-hidden"> {t('tables.labels.deadRatioHigh')}</span> : null}
          </span>
        );
      },
      sortable: true,
      numeric: true,
    },
    {
      id: 'last_vacuum',
      header: t('tables.cols.lastVacuum'),
      cell: (r) => fmtRelative(r.last_autovacuum ?? r.last_vacuum),
      sortable: true,
    },
  ];

  const chipRow = (
    <div className="d-flex gap-1 flex-wrap align-items-center">
      {scope.database ? (
        <FilterChip
          label={t('tables.labels.scopeDatabase', { database: scope.database })}
          onClick={() => setScope({})}
        />
      ) : null}
      {scope.relation ? (
        <FilterChip
          label={
            scope.schema_name
              ? t('tables.labels.scopeRelation', {
                  schema: scope.schema_name,
                  relation: scope.relation,
                })
              : scope.relation
          }
          onClick={() => setScope(scope.database ? { database: scope.database } : {})}
        />
      ) : null}
      <FilterChip
        pressed={bools.never_vacuumed}
        label={t('tables.filterNeverVacuumed')}
        onClick={() => toggleBool('never_vacuumed')}
      />
      <FilterChip
        pressed={bools.dead_above_20}
        label={t('tables.filterDeadAbove20')}
        onClick={() => toggleBool('dead_above_20')}
      />
      <FilterChip
        pressed={bools.unused_idx}
        label={t('tables.filterUnused')}
        onClick={() => toggleBool('unused_idx')}
      />
    </div>
  );

  return (
    <>
      <PageHeader title={t('tables.title')} />
      <div className="mb-3">
        <TableTiles
          targetId={targetId}
          window={rangeLabel}
          range={timeParams}
          compareRange={compareParams}
          compareQuery={compareQuery}
        />
      </div>
      <div className="mb-3">
        <ScopeTreemap
          targetId={targetId}
          scope={scope}
          onSelect={setScope}
          expanded={expanded}
          onExpandedChange={setExpanded}
        />
      </div>
      <DetailCard
        title={t('tables.cards.tables', { window: rangeLabel })}
        bodyClassName="p-0"
      >
        <DataTable<TableRow>
          rows={rows}
          columns={columns}
          rowKey={(r) => `${r.database}|${r.schema_name}|${r.relation}`}
          sort={sort}
          onSortChange={setSort}
          search={urlSearch}
          onSearchChange={setSearch}
          searchPlaceholder={t('common.search')}
          toolbarExtra={chipRow}
          hasNextPage={tablesQuery.hasNextPage}
          fetchNextPage={tablesQuery.fetchNextPage}
          isFetchingNextPage={tablesQuery.isFetchingNextPage}
          isLoading={tablesQuery.isLoading}
          isFetching={tablesQuery.isFetching}
          caption={t('tables.captions.tables')}
        />
      </DetailCard>
    </>
  );
}


interface ScopeTreemapProps {
  targetId: string;
  scope: Scope;
  onSelect: (scope: Scope) => void;
  expanded: boolean;
  onExpandedChange: (next: boolean) => void;
}

function ScopeTreemap({ targetId, scope, onSelect, expanded, onExpandedChange }: ScopeTreemapProps) {
  const { t } = useTranslation();
  const setExpanded = onExpandedChange;

  const asOf = useAsOf();
  const dbQuery = useQuery({
    queryKey: ['storage.databases', targetId, asOf],
    queryFn: ({ signal }) => storageDatabases(targetId, asOf, { signal }),
    enabled: !scope.database,
    refetchInterval: pollEvery(asOf, REFETCH.MEDIUM),
  });

  const relQuery = useQuery({
    queryKey: ['storage.relations', targetId, scope.database, expanded, asOf],
    queryFn: ({ signal }) =>
      storageRelations(targetId, scope.database!, { expanded, ...asOf }, { signal }),
    enabled: !!scope.database && !scope.relation,
    refetchInterval: pollEvery(asOf, REFETCH.MEDIUM),
  });

  const detailQuery = useQuery({
    queryKey: ['storage.relation', targetId, scope.database, scope.schema_name, scope.relation, asOf],
    queryFn: ({ signal }) =>
      storageRelationDetail(
        targetId,
        scope.database!,
        scope.schema_name!,
        scope.relation!,
        asOf,
        { signal },
      ),
    enabled: !!(scope.database && scope.schema_name && scope.relation),
    refetchInterval: pollEvery(asOf, REFETCH.MEDIUM),
  });

  const { nodes, title } = useMemo<{ nodes: TreemapNode[]; title: React.ReactNode }>(() => {
    if (scope.relation && detailQuery.data) {
      const d = detailQuery.data;
      const parts: TreemapNode[] = [];
      if (d.heap_bytes > 0) parts.push({ name: t('storage.heap'), size: d.heap_bytes, detail: fmtBytes(d.heap_bytes) });
      if (d.toast_bytes > 0) parts.push({ name: t('storage.toast'), size: d.toast_bytes, detail: fmtBytes(d.toast_bytes) });
      for (const ix of d.indexes) {
        parts.push({ name: ix.index_name, size: ix.size_bytes, detail: fmtBytes(ix.size_bytes) });
      }
      const total = d.heap_bytes + d.toast_bytes + d.indexes_bytes;
      return {
        nodes: parts,
        title: (
          <span>
            {d.database}.{d.schema_name}.{d.relation} - <strong>{fmtBytes(total)}</strong>
            {d.sampled_at ? (
              <span className="text-secondary fw-normal ms-2">· {fmtRelative(d.sampled_at)}</span>
            ) : null}
          </span>
        ),
      };
    }
    if (scope.database && relQuery.data) {
      const r = relQuery.data;
      return {
        nodes: r.items.map((rel) => ({
          name: `${rel.schema_name}.${rel.relation}`,
          size: rel.total_bytes,
          detail: fmtBytes(rel.total_bytes),
          payload: rel,
        })),
        title: (
          <span>
            {r.database} - <strong>{fmtBytes(r.total_bytes)}</strong>
            {r.sampled_at ? (
              <span className="text-secondary fw-normal ms-2">· {fmtRelative(r.sampled_at)}</span>
            ) : null}
          </span>
        ),
      };
    }
    if (dbQuery.data) {
      const d = dbQuery.data;
      return {
        nodes: d.items.map((row) => ({
          name: row.database,
          size: row.size_bytes,
          detail: fmtBytes(row.size_bytes),
          payload: row,
        })),
        title: (
          <span>
            {t('storage.totalAcross')} {d.items.length} {t('storage.databasesLabel')} -{' '}
            <strong>{fmtBytes(d.total_bytes)}</strong>
            {d.sampled_at ? (
              <span className="text-secondary fw-normal ms-2">· {fmtRelative(d.sampled_at)}</span>
            ) : null}
          </span>
        ),
      };
    }
    return { nodes: [], title: null };
  }, [scope, dbQuery.data, relQuery.data, detailQuery.data, t]);

  const handleSelect = (node: TreemapNode) => {
    if (scope.relation) return;
    if (scope.database) {
      const r = node.payload as { schema_name: string; relation: string };
      onSelect({ database: scope.database, schema_name: r.schema_name, relation: r.relation });
      return;
    }
    onSelect({ database: node.name });
  };

  if (nodes.length === 0) {
    return (
      <DetailCard>
        <EmptyState title={t('storage.noData')} />
      </DetailCard>
    );
  }

  const titleWithToggle = scope.database && !scope.relation ? (
    <div className="d-flex align-items-center justify-content-between gap-3">
      <div className="flex-grow-1">{title}</div>
      <button
        type="button"
        className={`btn btn-sm ${expanded ? 'btn-secondary' : 'btn-outline-secondary'}`}
        onClick={() => setExpanded(!expanded)}
        title={expanded ? t('tables.labels.expandedHint') : t('tables.labels.rolledUpHint')}
        aria-pressed={expanded}
      >
        {expanded ? t('tables.labels.showRolledUp') : t('tables.labels.showChunks')}
      </button>
    </div>
  ) : title;

  return (
    <DetailCard
      title={titleWithToggle}
      help={t('tables.help.storageTreemap')}
      bodyClassName="card-img-bottom overflow-hidden"
    >
      <Treemap
        data={nodes}
        height={260}
        onSelect={scope.relation ? undefined : handleSelect}
      />
    </DetailCard>
  );
}
