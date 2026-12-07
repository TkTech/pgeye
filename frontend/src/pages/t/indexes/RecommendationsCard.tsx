import { useTranslation } from 'react-i18next';
import { Link, useLocation, useSearchParams } from 'react-router-dom';

import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { FilterChip } from '@/components/common/FilterChip';
import { StatusBadge } from '@/components/common/StatusBadge';
import { fmtBytes, fmtInt, fmtPct, fmtRelative } from '@/lib/format';
import { useListIndexRecommendations } from '@/lib/generated/collection/collection';
import type { IndexChangeAction, IndexRecommendationRow } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { useSorted } from '@/lib/sort';

const actions = ['add', 'change', 'remove'] as const;
const tone = { add: 'success', change: 'primary', remove: 'warning' } as const;
const actionKeys = { add: 'recommendations.add', change: 'recommendations.change', remove: 'recommendations.remove' } as const;
const sorts = {
  table: (r: IndexRecommendationRow) => [r.database, r.schema_name, r.relation].join('.'),
  benefit: (r: IndexRecommendationRow) => r.saved,
  queries: (r: IndexRecommendationRow) => r.affected_queries,
};

export function ActionBadge({ action }: { action: IndexChangeAction }) {
  const { t } = useTranslation();
  return <StatusBadge tone={tone[action]}>{t(actionKeys[action])}</StatusBadge>;
}

export function RecommendationsCard({ target }: { target: string }) {
  const { t } = useTranslation();
  const report = useListIndexRecommendations(target, { query: { refetchInterval: REFETCH.CONFIG } });
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const filter = params.getAll('rec_action');
  const search = params.get('rec_q') ?? '';
  const [id, dir] = (params.get('rec_sort') ?? '').split(':');
  const sort: SortState | undefined = id && id in sorts && (dir === 'asc' || dir === 'desc') ? { id, dir } : undefined;
  function update(key: string, values: string[]) {
    setParams(prev => {
      const next = new URLSearchParams(prev);
      next.delete(key);
      for (const value of values) if (value) next.append(key, value);
      return next;
    }, { replace: true, preventScrollReset: true, flushSync: true });
  }
  const needle = search.trim().toLowerCase();
  const items = report.data?.items ?? [];
  const filtered = items.filter(r => (!filter.length || filter.includes(r.change.action)) &&
    [sorts.table(r), r.change.index_name, r.change.create_sql ?? '', ...(r.change.omit ?? [])]
      .some(value => value.toLowerCase().includes(needle)));
  const rows = useSorted(filtered, sort, sorts);
  const columns: Column<IndexRecommendationRow>[] = [
    { id: 'action', header: t('recommendations.action'), cell: r => <ActionBadge action={r.change.action} /> },
    { id: 'proposal', header: t('recommendations.proposal'), cell: r =>
      <div><Link className="fw-medium" to={`/t/${target}/indexes/recommendations/${r.id}${location.search}`}>
        {r.change.action === 'remove' ? r.change.index_name : r.change.keys.join(', ')}
        {!!r.change.include?.length && ` INCLUDE (${r.change.include.join(', ')})`}
      </Link>{r.change.action === 'change' && <div className="text-secondary small">
        {t('recommendations.replaces', { indexes: (r.change.omit ?? []).join(', ') })}</div>}</div> },
    { id: 'table', header: t('recommendations.table'), sortable: true, cell: r =>
      <Link className="text-nowrap text-decoration-none"
        to={`/t/${target}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(r.schema_name)}/${encodeURIComponent(r.relation)}`}>
        <span className="text-secondary">{r.database}.{r.schema_name}.</span><strong>{r.relation}</strong>
      </Link> },
    { id: 'benefit', header: t('recommendations.benefit'), sortable: true, numeric: true, cell: r =>
      r.change.action === 'remove' ? t('recommendations.reclaim', { size: fmtBytes(r.unused_bytes) }) :
        r.before > 0 && r.saved / r.before > 0.999 ? t('recommendations.over99') :
          t('recommendations.lower', { percent: fmtPct(r.before ? r.saved / r.before : 0) }) },
    { id: 'queries', header: t('recommendations.affected'), numeric: true, sortable: true, cell: r => fmtInt(r.affected_queries) },
  ];
  const status = report.data?.state ?? 'waiting';
  const statusText = {
    ok: t('recommendations.none'), waiting: t('recommendations.waiting'), error: t('recommendations.error'),
    partial: t('recommendations.partial'), disabled: t('recommendations.disabled'), unsupported: t('recommendations.unsupported'),
  }[status];
  return <DetailCard id="index-recommendations" title={<span className="d-inline-flex align-items-center gap-2">
    {t('recommendations.title')} <StatusBadge tone="info">{t('common.beta')}</StatusBadge>
  </span>} bodyClassName="p-0"
    help={t('recommendations.help')} actions={report.data?.evaluated_at &&
      <time dateTime={report.data.evaluated_at} className="small text-secondary">
        {t('recommendations.evaluated', { when: fmtRelative(report.data.evaluated_at) })}
      </time>}>
    {items.length > 0 && status !== 'ok' && <div className="small px-3 py-2 text-secondary">{statusText}</div>}
    <DataTable rows={rows} columns={columns} rowKey={r => r.id} caption={t('recommendations.title')}
      sort={sort} onSortChange={next => update('rec_sort', next ? [next.id + ':' + next.dir] : [])}
      search={search} onSearchChange={value => update('rec_q', [value])}
      searchPlaceholder={t('recommendations.search')} isLoading={report.isLoading} isError={report.isError}
      emptyState={items.length ? undefined : <EmptyState title={statusText} />}
      toolbarExtra={<div className="d-flex gap-1">{actions.map(action =>
        <FilterChip key={action} label={t(actionKeys[action])} pressed={filter.includes(action)}
          onClick={() => update('rec_action', filter.includes(action) ? filter.filter(a => a !== action) : [...filter, action])} />
      )}</div>} />
  </DetailCard>;
}
