import { useInfiniteQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import type { AuditEntryOut, AuditPageOut } from '@/lib/generated/models';
import { pgeyeFetch } from '@/lib/fetcher';
import { DataTable, type Column } from '@/components/common/DataTable';
import { renderAuditEntry } from '@/components/audit/renderers';
import { fmtRelative } from '@/lib/format';

export default function OrgActivityPage() {
  const { t } = useTranslation();

  const query = useInfiniteQuery<
    AuditPageOut,
    Error,
    AuditEntryOut[],
    readonly unknown[],
    string | null
  >({
    queryKey: ['audit'],
    initialPageParam: null,
    queryFn: ({ pageParam }) => {
      const qs = new URLSearchParams({ limit: '50' });
      if (pageParam) qs.set('cursor', pageParam);
      return pgeyeFetch<AuditPageOut>(`/api/audit?${qs.toString()}`);
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    select: (data) => data.pages.flatMap((p) => p.items),
  });

  const items = query.data ?? [];

  const columns: Column<AuditEntryOut>[] = [
    {
      id: 'when',
      header: t('org.activity.when'),
      width: 170,
      cell: (e) => (
        <span className="text-secondary small" title={new Date(e.created_at).toLocaleString()}>
          {fmtRelative(e.created_at)}
        </span>
      ),
    },
    {
      id: 'actor',
      header: t('org.activity.actor'),
      width: 220,
      cell: (e) =>
        e.actor_email ?? <span className="text-secondary">{t('org.activity.system')}</span>,
    },
    {
      id: 'event',
      header: t('org.activity.event'),
      cell: (e) => renderAuditEntry(e, t),
    },
  ];

  return (
    <div className="card">
      <DataTable<AuditEntryOut>
        rows={items}
        columns={columns}
        rowKey={(e) => e.id}
        isLoading={query.isLoading}
        isFetching={query.isFetching}
        hasNextPage={query.hasNextPage}
        fetchNextPage={() => {
          query.fetchNextPage();
        }}
        isFetchingNextPage={query.isFetchingNextPage}
        emptyState={<div className="pg-empty">{t('org.activity.empty')}</div>}
        caption={t('org.captions.activity')}
      />
    </div>
  );
}
