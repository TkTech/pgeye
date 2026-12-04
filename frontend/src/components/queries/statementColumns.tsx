import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import type { StatementRow } from '@/lib/generated/models';
import type { Column } from '@/components/common/DataTable';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { StatusBadge } from '@/components/common/StatusBadge';
import { fmtBytes, fmtCompact, fmtMs, fmtPct } from '@/lib/format';
import { versus } from '@/lib/versus';

export function useStatementColumns({
  targetId,
  scoped = false,
}: {
  targetId: string;
  scoped?: boolean;
}): Column<StatementRow>[] {
  const { t } = useTranslation();

  const columns: Column<StatementRow>[] = [
    {
      id: 'query',
      header: t('queries.cols.query'),
      cell: (r) => (
        <Link
          to={`/t/${targetId}/queries/${r.fingerprint}?db=${encodeURIComponent(r.database)}`}
          className="text-decoration-none"
        >
          <code
            className="small d-inline-block text-truncate"
            style={{ maxWidth: scoped ? 460 : 540 }}
            title={r.query_text}
          >
            {r.fingerprint === '0' ? (
              t('queries.labels.unknown')
            ) : r.query_text ? (
              <HighlightedSql text={r.query_text} maxChars={300} />
            ) : (
              '…'
            )}
          </code>
        </Link>
      ),
    },
    {
      id: 'kind',
      header: t('queries.cols.kind'),
      cell: (r) =>
        r.is_write === null ? (
          <span className="text-secondary">-</span>
        ) : (
          <span className="text-nowrap">
            <StatusBadge tone={r.is_write ? 'warning' : 'secondary'}>
              {r.is_write ? t('queries.labels.writes') : t('queries.labels.reads')}
            </StatusBadge>
            {scoped && r.schema_exact === false ? (
              <span className="ms-1" title={t('queries.labels.schemaAmbiguousTitle')}>
                <StatusBadge tone="secondary">{t('queries.labels.schemaUnknown')}</StatusBadge>
              </span>
            ) : null}
          </span>
        ),
    },
  ];

  if (!scoped) {
    columns.push({ id: 'database', header: t('queries.cols.database'), cell: (r) => r.database });
  }

  columns.push(
    { id: 'calls', header: t('queries.cols.calls'), cell: (r) => fmtCompact(r.calls), change: (r) => versus(r.calls, r.was?.calls, fmtCompact), sortable: true, numeric: true },
    {
      id: 'total_time',
      header: t('queries.cols.totalTime'),
      cell: (r) => fmtMs(r.total_exec_time_ms),
      change: (r) => versus(r.total_exec_time_ms, r.was?.total_exec_time_ms, fmtMs),
      sortable: true,
      numeric: true,
    },
    {
      id: 'mean_time',
      header: t('queries.cols.meanTime'),
      cell: (r) => fmtMs(r.mean_exec_time_ms),
      change: (r) => versus(r.mean_exec_time_ms, r.was?.mean_exec_time_ms, fmtMs),
      sortable: true,
      numeric: true,
    },
    { id: 'rows', header: t('queries.cols.rows'), cell: (r) => fmtCompact(r.rows), change: (r) => versus(r.rows, r.was?.rows, fmtCompact), sortable: true, numeric: true },
    { id: 'cache', header: t('queries.cols.cacheHit'), cell: (r) => fmtPct(r.cache_hit_ratio), numeric: true },
    { id: 'wal', header: t('queries.cols.wal'), cell: (r) => fmtBytes(r.wal_bytes), change: (r) => versus(r.wal_bytes, r.was?.wal_bytes, fmtBytes), sortable: true, numeric: true },
  );

  return columns;
}

const CHANGE_SORTS = new Set(['calls', 'total_time', 'mean_time']);

export function statementSort(sort: string, byChange: boolean): string {
  const [id = '', dir] = sort.split(':');
  return byChange && CHANGE_SORTS.has(id) ? `${id}_change:${dir}` : sort;
}

export const canSortByChange = (sort: string) => CHANGE_SORTS.has(sort.split(':')[0] ?? '');
