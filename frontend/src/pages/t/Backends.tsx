import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useParams } from 'react-router-dom';

import { Compared } from '@/components/charts/Compared';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { CardStack } from '@/components/common/CardStack';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { PageHeader } from '@/components/common/PageHeader';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { fmtAxisTime } from '@/lib/format';
import { useActivitySeries, useBackendsByAppSeries } from '@/lib/generated/collection/collection';
import type { ActivitySeriesPoint, BackendsByAppPoint } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { BackendPanels } from './activity/BackendPanels';
import { BackendTiles } from './activity/BackendTiles';
import { backendsByAppData } from './activity/backendsByAppData';

export default function BackendsPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams();
  const { params, window: rangeLabel, compareParams, compareQuery } = useTimeRange('activity');
  const seriesQ = useActivitySeries(targetId, params, {
    query: { refetchInterval: pollEvery(params, REFETCH.FAST) },
  });
  const byAppQ = useBackendsByAppSeries(targetId, params, {
    query: { refetchInterval: pollEvery(params, REFETCH.FAST) },
  });
  const seriesWas = useActivitySeries(targetId, compareParams, { query: compareQuery }).data;
  const byAppWas = useBackendsByAppSeries(targetId, compareParams, { query: compareQuery }).data;
  const series = seriesQ.data;
  const byApp = byAppQ.data;

  return (
    <>
      <PageHeader title={t('backends.title')} />
      <CardStack>
        <BackendTiles targetId={targetId} points={series?.points} />

        <DetailCard title={t('backends.cards.backendState', { window: rangeLabel })} help={t('backends.help.backendState')}>
          <Compared current={series?.points ?? []} previous={seriesWas?.points}>
            {(points) => (
              <BackendStateChart points={points} windowMinutes={params.minutes} isLoading={seriesQ.isLoading} />
            )}
          </Compared>
        </DetailCard>

        <DetailCard title={t('backends.cards.backendsByApp', { window: rangeLabel })} help={t('backends.help.backendsByApp')}>
          <Compared current={byApp?.points ?? []} previous={byAppWas?.points}>
            {(points) => (
              <BackendsByAppChart points={points} windowMinutes={params.minutes} isLoading={byAppQ.isLoading} />
            )}
          </Compared>
        </DetailCard>

        <BackendPanels targetId={targetId} />
      </CardStack>
    </>
  );
}

function BackendStateChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: ActivitySeriesPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        active: p.backends_active,
        idle: p.backends_idle,
        idle_in_tx: p.backends_idle_in_transaction,
        waiting: p.backends_waiting,
      })),
    [points],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('overview.empty.noSamples')} />;
  return (
    <TimeSeries
      data={data}
      stacked
      xKey="bucket"
      height={240}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
      series={[
        { dataKey: 'active', label: t('activity.active'), colorIndex: 0 },
        { dataKey: 'idle_in_tx', label: t('activity.idleTx'), colorIndex: 3 },
        { dataKey: 'waiting', label: t('activity.waiting'), colorIndex: 4, dashed: true },
        { dataKey: 'idle', label: t('activity.idle'), colorIndex: 2 },
      ]}
    />
  );
}

function BackendsByAppChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: BackendsByAppPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const { data, series } = useMemo(() => backendsByAppData(points), [points]);

  if (points.length === 0 && !isLoading) {
    return <EmptyState title={t('backends.empty.noBackendSamples')} />;
  }
  return (
    <TimeSeries
      data={data}
      series={series}
      stacked
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
    />
  );
}
