import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { useGetAdvisorTimeline } from '@/lib/generated/advisors/advisors';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { DetailCard } from '@/components/common/DetailCard';
import { REFETCH } from '@/lib/refetchIntervals';

export function FindingsTimeline({ targetId }: { targetId?: string | undefined }) {
  const { t } = useTranslation();
  const q = useGetAdvisorTimeline(
    { ...(targetId && { target_id: targetId }), days: 30 },
    { query: { refetchInterval: REFETCH.SLOW } },
  );

  const data = useMemo(
    () =>
      (q.data?.points ?? []).map((p) => ({
        t: new Date(p.day).getTime(),
        alarm: p.alarm,
        suggestion: p.suggestion,
        info: p.info,
      })),
    [q.data],
  );

  return (
    <DetailCard title={t('advisor.timeline.title')} help={t('advisor.help.timeline')}>
      <TimeSeries
        data={data}
        xKey="t"
        height={150}
        isLoading={q.isLoading}
        stacked
        showMissingData={false}
        yFormatter={(n) => String(Math.round(n))}
        series={[
          {
            dataKey: 'alarm',
            label: t('advisor.level.alarm'),
            colorIndex: 4,
            color: 'var(--pg-danger)',
          },
          {
            dataKey: 'suggestion',
            label: t('advisor.level.suggestion'),
            colorIndex: 3,
            color: 'var(--pg-warning)',
          },
          {
            dataKey: 'info',
            label: t('advisor.level.info'),
            colorIndex: 5,
            color: 'var(--pg-info)',
          },
        ]}
      />
    </DetailCard>
  );
}
