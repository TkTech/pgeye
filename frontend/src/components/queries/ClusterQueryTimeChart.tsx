import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { TimeSeries } from '@/components/charts/TimeSeries';
import { EmptyState } from '@/components/common/EmptyState';
import { fmtAxisTime, fmtMs } from '@/lib/format';
import type { StatementClusterSeriesPoint } from '@/lib/generated/models';

export function ClusterQueryTimeChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: StatementClusterSeriesPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        in_memory: p.exec_in_memory_ms,
        read: p.blk_read_time_ms,
        write: p.blk_write_time_ms,
        plan: p.plan_time_ms,
      })),
    [points],
  );
  if (data.length === 0 && !isLoading) {
    return <EmptyState title={t('queries.empty.noActivity')} />;
  }
  return (
    <TimeSeries
      data={data}
      stacked
      xKey="bucket"
      height={220}
      yFormatter={fmtMs}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={fmtMs}
      isLoading={isLoading}
      series={[
        { dataKey: 'in_memory', label: t('queries.series.inMemory'), colorIndex: 0 },
        { dataKey: 'read', label: t('queries.series.read'), colorIndex: 4 },
        { dataKey: 'write', label: t('queries.series.write'), colorIndex: 3 },
        { dataKey: 'plan', label: t('queries.series.plan'), colorIndex: 2 },
      ]}
    />
  );
}
