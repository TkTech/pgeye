import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Braces } from 'lucide-react';

import { HighlightedSql } from '@/components/common/HighlightedSql';

interface Interval { start: number; end: number }

export function RelatedSql({ sql, ranges, active }: { sql: string; ranges: Interval[]; active: Interval[] }) {
  const { t } = useTranslation();
  // Segment the original text once. Hover changes paint only, preserving line
  // breaks, selection, focus and the scroll position of long queries.
  const fragments = useMemo(() => {
    const stops = [...new Set([0, sql.length, ...ranges.flatMap(r => [r.start, r.end])])].sort((a, b) => a - b);
    return stops.slice(1).map((end, i) => ({ start: stops[i]!, end, text: sql.slice(stops[i], end) }));
  }, [sql, ranges]);
  return <section className="pg-plan-sql-panel">
    <h4 className="h6 small d-flex align-items-center gap-1"><Braces size={14} aria-hidden="true" /> {t('planner.relatedSql')}</h4>
    <pre className="pg-plan-source" tabIndex={0} aria-label={t('planner.relatedSql')}><code>{fragments.map(f =>
      <span key={f.start} data-matched={active.some(s => s.start <= f.start && f.end <= s.end)}>
        <HighlightedSql text={f.text} />
      </span>)}</code></pre>
  </section>;
}
