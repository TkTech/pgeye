import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { MetricCard } from '@/components/charts/MetricCard';
import { trend } from '@/components/charts/trend';
import { useAsOf } from '@/contexts/TimeRangeContext';
import { fmtDuration } from '@/lib/format';
import { useActivityBackends, useGetActivityLatest } from '@/lib/generated/collection/collection';
import type { ActivitySeriesPoint } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { backendFacts, type AgedBackend } from './backendFacts';
import { ConnectionsTile } from './ConnectionsTile';

const WARN_SECONDS = 5 * 60;
const DANGER_SECONDS = 30 * 60;

const ageTone = (aged: AgedBackend | null) =>
  (!aged ? undefined : aged.seconds >= DANGER_SECONDS ? 'danger' : aged.seconds >= WARN_SECONDS ? 'warning' : undefined);

export function BackendTiles({ targetId, points }: { targetId: string; points: ActivitySeriesPoint[] | undefined }) {
  const { t } = useTranslation();
  const asOf = useAsOf();
  const live = { query: { refetchInterval: pollEvery(asOf, REFETCH.LIVE) } };
  const latest = useGetActivityLatest(targetId, asOf, live).data;
  const backends = useActivityBackends(targetId, asOf, live).data;
  const facts = useMemo(() => backendFacts(backends), [backends]);
  const trends = useMemo(() => ({
    total: trend(points, (p) => (
      p.backends_active == null
        ? null
        : p.backends_active + (p.backends_idle ?? 0) + (p.backends_idle_in_transaction ?? 0)
    )),
    idleTx: trend(points, (p) => p.backends_idle_in_transaction),
  }), [points]);
  const who = (aged: AgedBackend | null) => (aged
    ? t('backends.tiles.who', { app: aged.backend.application_name || aged.backend.username, pid: aged.backend.pid })
    : t('backends.tiles.none'));

  return (
    <div className="pg-metric-grid">
      <ConnectionsTile sample={latest?.sample} max={latest?.max_connections} trend={trends.total} />
      <MetricCard
        label={t('backends.tiles.longestTransaction')}
        help={t('backends.help.longestTransaction')}
        value={facts.longestTransaction ? fmtDuration(facts.longestTransaction.seconds) : '-'}
        hint={who(facts.longestTransaction)}
        tone={ageTone(facts.longestTransaction)}
      />
      <MetricCard
        label={t('activity.idleTx')}
        help={t('activity.help.idleTx')}
        value={facts.idleInTransaction}
        hint={facts.oldestIdleInTransaction
          ? t('backends.tiles.oldestOpen', { age: fmtDuration(facts.oldestIdleInTransaction.seconds) })
          : t('backends.tiles.none')}
        tone={ageTone(facts.oldestIdleInTransaction)}
        sparkline={trends.idleTx}
      />
      <MetricCard
        label={t('backends.tiles.longestQuery')}
        help={t('backends.help.longestQuery')}
        value={facts.longestQuery ? fmtDuration(facts.longestQuery.seconds) : '-'}
        hint={who(facts.longestQuery)}
        tone={ageTone(facts.longestQuery)}
      />
    </div>
  );
}
