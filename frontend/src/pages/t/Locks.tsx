import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useParams } from 'react-router-dom';

import { Compared } from '@/components/charts/Compared';
import { MetricCard } from '@/components/charts/MetricCard';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { CardStack } from '@/components/common/CardStack';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { PageHeader } from '@/components/common/PageHeader';
import { useTimeRange, useTimeRangeControl } from '@/contexts/TimeRangeContext';
import { clusterTotals } from '@/lib/clusterTotals';
import { fmtAxisTime, fmtSampleTime, fmtWindow } from '@/lib/format';
import { useListDatabases, useLockContention, useLockHistory } from '@/lib/generated/collection/collection';
import type { LockContentionOut, LockHistoryPoint } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, selectionKey } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';
import { LockContentionCard } from './locks/LockContentionCard';

function summarize(points: LockHistoryPoint[] = []) {
  let samples = 0;
  let contended = 0;
  let latestAt: string | null = null;
  let latest: number | null = null;
  let peak: number | null = null;
  for (const point of points) {
    samples += point.samples ?? 0;
    contended += point.contended_samples ?? 0;
    if (point.latest_waiters != null) {
      latest = point.latest_waiters;
      latestAt = point.latest_at ?? null;
    }
    if (point.peak_waiters != null) peak = Math.max(peak ?? 0, point.peak_waiters);
  }
  return { samples, contended, latest, latestAt, peak, share: samples ? 100 * contended / samples : null };
}

const formatPercent = (n: number) => `${Number(n.toFixed(1))}%`;

function topBlocker(contention: LockContentionOut | undefined) {
  const blocked = new Map<number, number>();
  for (const waiter of contention?.waiters ?? []) {
    for (const pid of Object.keys(waiter.blocker_held_modes)) {
      blocked.set(Number(pid), (blocked.get(Number(pid)) ?? 0) + 1);
    }
  }
  let top: { pid: number; blocked: number } | null = null;
  for (const [pid, count] of blocked) {
    if (top === null || count > top.blocked) top = { pid, blocked: count };
  }
  if (top === null) return null;
  const { pid } = top;
  const session = contention?.sessions.find((s) => s.pid === pid);
  return { ...top, who: session?.application_name || session?.username || '' };
}

export default function LocksPage() {
  const { targetId = '' } = useParams();
  const range = useTimeRange('activity');
  const { selection } = useTimeRangeControl();
  return <LocksView key={`${targetId}/${selectionKey(selection)}`} targetId={targetId} range={range} />;
}

function LocksView({ targetId, range }: { targetId: string; range: ReturnType<typeof useTimeRange> }) {
  const { t } = useTranslation();
  const { params, compareParams, compareQuery } = range;
  const history = useLockHistory(targetId, params, { query: { refetchInterval: pollEvery(params, REFETCH.MEDIUM) } });
  const previous = useLockHistory(targetId, compareParams, { query: { enabled: compareQuery.enabled } });
  const points = history.data?.points ?? [];
  const contention = useLockContention(targetId, params, { query: { refetchInterval: pollEvery(params, REFETCH.MEDIUM) } }).data;
  const blocker = topBlocker(contention);
  const databases = useListDatabases(targetId, params, { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } }).data;
  const databasesWas = useListDatabases(targetId, compareParams, { query: { enabled: compareQuery.enabled } }).data;
  const totals = clusterTotals(databases?.items, params.minutes);
  const totalsWas = clusterTotals(databasesWas?.items, params.minutes);
  const now = summarize(points);
  const was = summarize(previous.data?.points);
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useRef<HTMLDivElement>(null);

  function inspect(sample: string) {
    setSelected(sample);
    detail.current?.focus({ preventScroll: true });
    detail.current?.scrollIntoView({ block: 'start' });
  }

  return (
    <>
      <PageHeader title={t('locks.title')} />
      <CardStack>
        <div className="pg-metric-grid">
          <MetricCard
            label={params.until ? t('locks.waitingAtEnd') : t('locks.waitingNow')}
            value={now.latest ?? '–'}
            hint={blocker
              ? t('locks.blockedBy', { pid: blocker.pid, who: blocker.who, count: blocker.blocked })
              : now.latestAt && fmtSampleTime(now.latestAt)}
            tone={now.latest ? 'warning' : undefined}
            change={versus(now.latest, was.latest)}
          />
          <MetricCard label={t('locks.peakWaiters')} value={now.peak ?? '–'} change={versus(now.peak, was.peak)} />
          <MetricCard
            label={t('locks.timeContended')}
            value={now.share == null ? '–' : fmtWindow(Math.round(now.share / 100 * params.minutes))}
            hint={now.share != null && t('locks.ofRange', { share: formatPercent(now.share), window: range.window })}
            change={versus(now.share, was.share, formatPercent)}
          />
          <MetricCard
            label={t('locks.deadlocks', { window: range.window })}
            value={totals?.deadlocks ?? '–'}
            tone={totals?.deadlocks ? 'danger' : undefined}
            change={versus(totals?.deadlocks, totalsWas?.deadlocks)}
          />
        </div>
        <DetailCard title={t('locks.chart')} subtitle={t('locks.chartHint')}>
          <Compared current={history} previous={compareQuery.enabled && !previous.isPending ? previous : null}>
            {(query) => {
              if (query.isError) return <EmptyState title={t('common.unavailable')} />;
              const series = query.data?.points ?? [];
              if (!query.isLoading && !series.some((p) => p.samples)) {
                return <EmptyState title={t('overview.empty.noSamples')} />;
              }
              return (
                <TimeSeries
                  xKey="time"
                  data={series.map((p) => ({ time: Date.parse(p.bucket), peak: p.peak_waiters }))}
                  series={[{ dataKey: 'peak', label: t('locks.peakWaiters'), colorIndex: 0 }]}
                  xFormatter={(v) => fmtAxisTime(v, params.minutes)}
                  isLoading={query.isLoading}
                  onPointClick={(index) => {
                    const sample = series[index]?.peak_at;
                    if (sample) inspect(sample);
                  }}
                />
              );
            }}
          </Compared>
        </DetailCard>
        <div ref={detail} tabIndex={-1}>
          <LockContentionCard targetId={targetId} params={params} sampledAt={selected} onLatest={() => setSelected(null)} />
        </div>
      </CardStack>
    </>
  );
}
