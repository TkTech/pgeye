import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { MetricCard } from '@/components/charts/MetricCard';
import { trend } from '@/components/charts/trend';
import { fmtBytes, fmtCompact, fmtPct } from '@/lib/format';
import { useTableSummary, useTableTotalSizeSeries } from '@/lib/generated/collection/collection';
import type { TableSummaryOut, TableSummaryRef } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';

const share = (part: number, whole: number) => (whole > 0 ? part / whole : null);
const seqShare = (s: TableSummaryOut | undefined) => (s ? share(s.seq_scan, s.seq_scan + s.idx_scan) : null);
const deadShare = (s: TableSummaryOut | undefined) => (s ? share(s.dead_tuples, s.dead_tuples + s.live_tuples) : null);

export function TableTiles({ targetId, window, range, compareRange, compareQuery }: {
  targetId: string;
  window: string;
  range: WindowParams;
  compareRange: WindowParams;
  compareQuery: { enabled: boolean };
}) {
  const { t } = useTranslation();
  const slow = { query: { refetchInterval: pollEvery(range, REFETCH.SLOW) } };
  const now = useTableSummary(targetId, range, slow).data;
  const was = useTableSummary(targetId, compareRange, { query: compareQuery }).data;
  const sizes = useTableTotalSizeSeries(targetId, range, slow).data;
  const sizeTrend = useMemo(() => trend(sizes?.points, (p) => p.total_bytes), [sizes]);

  const name = (ref: TableSummaryRef) => `${ref.schema_name}.${ref.relation}`;
  const link = (ref: TableSummaryRef | null | undefined) => (ref
    ? `/t/${targetId}/tables/${encodeURIComponent(ref.database)}/${encodeURIComponent(ref.schema_name)}/${encodeURIComponent(ref.relation)}`
    : undefined);
  const seq = seqShare(now);
  const dead = deadShare(now);

  return (
    <div className="pg-metric-grid">
      <MetricCard
        label={t('tables.tiles.totalSize')}
        help={t('tables.help.totalSize')}
        value={now ? fmtBytes(now.total_bytes) : '-'}
        hint={now ? t('tables.tiles.acrossTables', { count: now.tables_total }) : undefined}
        sparkline={sizeTrend}
        change={versus(now?.total_bytes, was?.total_bytes, fmtBytes)}
      />
      <MetricCard
        label={t('tables.tiles.growth', { window })}
        help={t('tables.help.growth')}
        value={now ? fmtBytes(now.growth_bytes) : '-'}
        hint={now?.top_growth
          ? t('tables.tiles.mostFrom', { table: name(now.top_growth), value: fmtBytes(now.top_growth.value) })
          : undefined}
        change={versus(now?.growth_bytes, was?.growth_bytes, fmtBytes)}
        to={link(now?.top_growth)}
      />
      <MetricCard
        label={t('tables.tiles.seqScanShare', { window })}
        help={t('tables.help.seqScanShare')}
        value={seq !== null ? fmtPct(seq) : '-'}
        hint={now?.top_seq_scan
          ? t('tables.tiles.mostFrom', { table: name(now.top_seq_scan), value: fmtCompact(now.top_seq_scan.value) })
          : undefined}
        change={versus(seq, seqShare(was), fmtPct)}
        to={link(now?.top_seq_scan)}
      />
      <MetricCard
        label={t('tables.tiles.deadTuples')}
        help={t('tables.help.deadTuples')}
        value={now ? fmtCompact(now.dead_tuples) : '-'}
        hint={now?.top_dead
          ? t('tables.tiles.deadFrom', {
            share: dead !== null ? fmtPct(dead) : '-',
            table: name(now.top_dead),
            value: fmtCompact(now.top_dead.value),
          })
          : undefined}
        tone={dead === null ? undefined : dead >= 0.2 ? 'danger' : dead >= 0.1 ? 'warning' : undefined}
        change={versus(now?.dead_tuples, was?.dead_tuples, fmtCompact)}
        to={link(now?.top_dead)}
      />
    </div>
  );
}
