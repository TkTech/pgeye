import { useInfiniteQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { listMySecurityEvents } from '@/lib/generated/audit/audit';
import type { AuditEntryOut, AuditPageOut } from '@/lib/generated/models';
import { errText } from '@/lib/errors';
import { renderAuditEntry } from '@/components/audit/renderers';
import { FormMessage } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';

function formatTime(iso: string): string {
  return new Date(iso).toLocaleString();
}

export function SecurityActivity() {
  const { t } = useTranslation();

  const query = useInfiniteQuery<AuditPageOut, Error, AuditEntryOut[], readonly unknown[], string | null>({
    queryKey: ['audit', 'me'],
    initialPageParam: null,
    queryFn: ({ pageParam }) =>
      listMySecurityEvents({ limit: 15, ...(pageParam != null && { cursor: pageParam }) }),
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    select: (data) => data.pages.flatMap((p) => p.items),
  });

  const items = query.data ?? [];

  return (
    <div className="card">
      <div className="card-body">
        <h2 className="h6 mb-3">{t('security.activity.title')}</h2>
        {query.isLoading ? <Spinner ariaLabel={t('common.loading')} /> : null}
        <FormMessage
          className="mb-3"
          msg={
            query.isError ? { kind: 'err', text: errText(query.error, t('common.failed')) } : null
          }
        />
        {items.length === 0 && !query.isLoading && !query.isError ? (
          <div className="text-secondary">{t('security.activity.empty')}</div>
        ) : null}
        <ul className="list-unstyled mb-3">
          {items.map((entry) => (
            <li key={entry.id} className="d-flex flex-column border-bottom py-2">
              <div>{renderAuditEntry(entry, t)}</div>
              <div className="text-secondary small">{formatTime(entry.created_at)}</div>
            </li>
          ))}
        </ul>
        {query.hasNextPage ? (
          <button
            type="button"
            className="btn btn-sm btn-outline-secondary"
            onClick={() => query.fetchNextPage()}
            disabled={query.isFetchingNextPage}
          >
            {query.isFetchingNextPage ? t('common.loading') : t('security.activity.loadMore')}
          </button>
        ) : null}
      </div>
    </div>
  );
}
