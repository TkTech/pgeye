import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import type { WaitEventBucketPoint } from '@/lib/generated/models';
import { TimeSeries, type SeriesDef } from '@/components/charts/TimeSeries';
import { EmptyState } from '@/components/common/EmptyState';
import { fmtAxisTime } from '@/lib/format';

const UNKNOWN_KEY = '(unknown)';

/**
 * Wait events at peak contention in each bucket, stacked by type and event.
 * Zero means the agent sampled and saw no wait. Null marks a gap.
 */
export function WaitEventsChart({
  series,
  windowMinutes,
  isLoading,
}: {
  series: WaitEventBucketPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const { data, seriesDefs } = useMemo(() => {
    if (series.length === 0) {
      return { data: [], seriesDefs: [] as SeriesDef[] };
    }

    const buckets = new Map<number, Record<string, number | null>>();
    const eventTotals = new Map<string, number>();
    for (const w of series) {
      const t = new Date(w.bucket).getTime();
      const type = w.wait_event_type || '?';
      const event = w.wait_event || '?';
      const k = type === '?' && event === '?' ? UNKNOWN_KEY : `${type}:${event}`;
      const row = buckets.get(t) ?? {};
      row[k] = w.count;
      buckets.set(t, row);
      eventTotals.set(k, (eventTotals.get(k) ?? 0) + (w.count ?? 0));
    }

    const orderedEvents = Array.from(eventTotals.entries())
      .sort((a, b) => b[1] - a[1])
      .map(([k]) => k);

    const sortedBuckets = Array.from(buckets.keys()).sort((a, b) => a - b);
    const data: Array<Record<string, number | null>> = sortedBuckets.map((t) => {
      const row: Record<string, number | null> = { bucket: t };
      const present = buckets.get(t) ?? {};
      // null, not 0 - an unsampled bucket is a gap, not "nothing was blocked".
      for (const k of orderedEvents) row[k] = present[k] ?? null;
      return row;
    });

    const seriesDefs: SeriesDef[] = orderedEvents.map((k, i) => ({
      dataKey: k,
      label: k === UNKNOWN_KEY ? t('activity.labels.unknownWait') : k,
      colorIndex: i,
    }));

    return { data, seriesDefs };
  }, [series, t]);

  if (series.length === 0 && !isLoading) {
    return <EmptyState title={t('activity.empty.noWaitEvents')} />;
  }

  return (
    <TimeSeries
      data={data}
      stacked
      xKey="bucket"
      height={260}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      series={seriesDefs}
      isLoading={isLoading}
    />
  );
}
