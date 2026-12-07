import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { HighlightedSql } from '@/components/common/HighlightedSql';

interface QueryLinkProps {
  targetId: string;
  database: string;
  fingerprint: string;
  sql: string;
  compact?: boolean;
}

export function QueryLink({ targetId, database, fingerprint, sql, compact = false }: QueryLinkProps) {
  const { t } = useTranslation();
  return (
    <Link to={`/t/${targetId}/queries/${fingerprint}?db=${encodeURIComponent(database)}`} className="text-decoration-none">
      <code className="small d-inline-block text-truncate" style={{ maxWidth: compact ? 460 : 540 }} title={sql}>
        {fingerprint === '0' ? t('queries.labels.unknown') : sql ? <HighlightedSql text={sql} maxChars={300} /> : '…'}
      </code>
    </Link>
  );
}
