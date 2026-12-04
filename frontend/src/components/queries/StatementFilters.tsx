import { useTranslation } from 'react-i18next';

import { FilterChip } from '@/components/common/FilterChip';
import type { StatementKind } from '@/lib/statementKind';

export function StatementFilterChips({
  kind,
  onChange,
  byChange,
  onByChange,
}: {
  kind: StatementKind;
  onChange: (next: StatementKind) => void;
  byChange?: boolean;
  onByChange?: ((next: boolean) => void) | undefined;
}) {
  const { t } = useTranslation();
  return (
    <div className="d-flex gap-1 flex-wrap">
      <FilterChip
        pressed={kind === 'write'}
        label={t('queries.filterWrites')}
        title={t('queries.filterWritesHint')}
        onClick={() => onChange(kind === 'write' ? undefined : 'write')}
      />
      <FilterChip
        pressed={kind === 'read'}
        label={t('queries.filterReads')}
        title={t('queries.filterReadsHint')}
        onClick={() => onChange(kind === 'read' ? undefined : 'read')}
      />
      {onByChange ? (
        <FilterChip
          pressed={Boolean(byChange)}
          label={t('queries.sortByChange')}
          title={t('queries.sortByChangeHint')}
          onClick={() => onByChange(!byChange)}
        />
      ) : null}
    </div>
  );
}
