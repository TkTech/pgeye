import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { HighlightedSql } from '@/components/common/HighlightedSql';
import type { BackendRow } from '@/lib/generated/models';

export function BackendQueryCell({ row, targetId }: { row: BackendRow; targetId: string }) {
  const { t } = useTranslation();
  const linkable = row.fingerprint && row.fingerprint !== '0' && row.query_text;
  const body = (
    <code
      className="small d-inline-block text-truncate"
      style={{ maxWidth: 'min(100%, 360px)' }}
      title={row.query_text ?? undefined}
    >
      {row.query_text ? (
        <HighlightedSql text={row.query_text} maxChars={300} />
      ) : (
        <span className="text-secondary">{t('activity.labels.noQuery')}</span>
      )}
    </code>
  );
  if (!linkable) return body;
  return (
    <Link
      to={`/t/${targetId}/queries/${row.fingerprint}?db=${encodeURIComponent(row.database)}`}
      className="text-decoration-none"
    >
      {body}
    </Link>
  );
}
