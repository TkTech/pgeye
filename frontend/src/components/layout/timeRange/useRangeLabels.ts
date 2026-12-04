import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { fmtSpan, fmtWindow } from '@/lib/format';
import {
  resolveCompare,
  type CompareSelection,
  type RangeSelection,
  type Span,
} from '@/lib/timeSelection';

export function useRangeLabels() {
  const { t } = useTranslation();
  return useMemo(() => {
    const duration = (minutes: number): string => {
      if (minutes < 60) return t('timeRange.minutes', { count: minutes });
      if (minutes % 60 === 0 && minutes <= 1440) return t('timeRange.hours', { count: minutes / 60 });
      if (minutes % 1440 === 0) return t('timeRange.days', { count: minutes / 1440 });
      return fmtWindow(minutes);
    };
    const range = (selection: RangeSelection, span: Span): string =>
      selection.kind === 'relative'
        ? t('timeRange.last', { duration: duration(selection.minutes) })
        : fmtSpan(span.from, span.to);
    const compare = (selection: CompareSelection, span: Span): string => {
      if (selection.kind === 'previous') return t('timeRange.compare.vsPrevious');
      if (selection.kind === 'offset' && selection.minutes === 1440) return t('timeRange.compare.vsDay');
      if (selection.kind === 'offset' && selection.minutes === 7 * 1440) return t('timeRange.compare.vsWeek');
      const other = resolveCompare(selection, span);
      return t('timeRange.compare.vsPeriod', { period: fmtSpan(other.from, other.to) });
    };
    return { duration, range, compare };
  }, [t]);
}
