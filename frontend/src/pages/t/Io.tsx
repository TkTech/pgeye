import { databaseEvents } from '@/components/charts/annotationScopes';
import { PageAnnotations } from '@/components/charts/PageAnnotations';
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';

import {
  bgwriter,
  useIoBreakdown,
  useIoObjects,
  useIoSeries,
} from '@/lib/generated/collection/collection';
import type {
  BgwriterOut,
  IoObjectRow,
  IoBreakdownRow,
  IoHeadline,
  IoSeriesPoint,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DetailCard } from '@/components/common/DetailCard';
import { MetricCard } from '@/components/charts/MetricCard';
import { EmptyState } from '@/components/common/EmptyState';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { StatusBadge } from '@/components/common/StatusBadge';
import { Compared } from '@/components/charts/Compared';
import { TimeSeries, type SeriesDef } from '@/components/charts/TimeSeries';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtMs, fmtPct } from '@/lib/format';
import { useSorted } from '@/lib/sort';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';

type BgwriterPoints = BgwriterOut['points'] | undefined;

function checkpointRows(points: BgwriterPoints) {
  return (points ?? []).map((p) => ({
    bucket: new Date(p.bucket).getTime(),
    timed: p.checkpoints_timed,
    requested: p.checkpoints_req,
  }));
}

function writeRows(points: BgwriterPoints) {
  return (points ?? []).map((p) => ({
    bucket: new Date(p.bucket).getTime(),
    checkpoint: p.buffers_checkpoint,
    clean: p.buffers_clean,
    backend: p.buffers_backend,
  }));
}

export default function IoPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const { params, window: rangeLabel, compareParams, compareQuery } = useTimeRange('metrics');
  const windowMinutes = params.minutes;

  const seriesQ = useIoSeries(
    targetId,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const bucketSecs = seriesQ.data?.bucket_seconds ?? 60;
  const breakdownQ = useIoBreakdown(
    targetId,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const bgQ = useQuery({
    queryKey: ['bgwriter', targetId, params],
    queryFn: ({ signal }) => bgwriter(targetId, params, { signal }),
    refetchInterval: pollEvery(params, REFETCH.SLOW),
  });

  const seriesWas = useIoSeries(targetId, compareParams, { query: compareQuery }).data;
  const breakdownWas = useIoBreakdown(targetId, compareParams, { query: compareQuery }).data;
  const bgWas = useQuery({
    queryKey: ['bgwriter', targetId, compareParams],
    queryFn: ({ signal }) => bgwriter(targetId, compareParams, { signal }),
    ...compareQuery,
  }).data;

  const checkpointPoints = useMemo(() => checkpointRows(bgQ.data?.points), [bgQ.data]);
  const checkpointWas = useMemo(() => checkpointRows(bgWas?.points), [bgWas]);
  const writePoints = useMemo(() => writeRows(bgQ.data?.points), [bgQ.data]);
  const writeWas = useMemo(() => writeRows(bgWas?.points), [bgWas]);

  const sparks = useMemo(() => {
    const byBucket = new Map<
      string,
      {
        reads: number;
        writes: number;
        rt: number;
        wt: number;
        clientWrites: number;
        autovacTime: number;
      }
    >();
    for (const p of seriesQ.data?.points ?? []) {
      if (p.reads == null || p.writes == null) continue;
      let b = byBucket.get(p.bucket);
      if (!b) {
        b = { reads: 0, writes: 0, rt: 0, wt: 0, clientWrites: 0, autovacTime: 0 };
        byBucket.set(p.bucket, b);
      }
      b.reads += p.reads;
      b.writes += p.writes;
      b.rt += p.read_time_ms ?? 0;
      b.wt += p.write_time_ms ?? 0;
      if (p.backend_type === 'client backend') b.clientWrites += p.writes;
      if (p.backend_type === 'autovacuum worker') {
        b.autovacTime += (p.read_time_ms ?? 0) + (p.write_time_ms ?? 0);
      }
    }
    const buckets = [...byBucket.entries()]
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([, v]) => v);
    return {
      reads: buckets.map((b) => b.reads / bucketSecs),
      writes: buckets.map((b) => b.writes / bucketSecs),
      readLat: buckets.map((b) => (b.reads > 0 ? b.rt / b.reads : 0)),
      writeLat: buckets.map((b) => (b.writes > 0 ? b.wt / b.writes : 0)),
      bgwriterHealth: buckets.map((b) => (b.writes > 0 ? 1 - b.clientWrites / b.writes : 1)),
      autovacShare: buckets.map((b) =>
        b.rt + b.wt > 0 ? b.autovacTime / (b.rt + b.wt) : 0,
      ),
    };
  }, [seriesQ.data, bucketSecs]);

  const h = breakdownQ.data?.headline;
  const pg16 = h?.pg_version_num != null && h.pg_version_num >= 160000;
  const noTiming = h && h.track_io_timing === false;

  return (
    <PageAnnotations tier="metrics" compact kinds={[...databaseEvents, "vacuum"]}>
      <PageHeader title={t('io.title')} />

      <CardStack>
        {h && !pg16 ? (
          <div className="alert alert-warning">
            <Trans
              i18nKey="io.labels.pgVersionWarning"
              values={{
                version: h.pg_version_num
                  ? fmtPgVersion(h.pg_version_num)
                  : t('io.labels.olderVersion'),
              }}
              components={{ strong: <strong />, code: <code /> }}
            />
          </div>
        ) : null}

        {pg16 && noTiming ? (
          <div className="alert alert-warning">
            <Trans
              i18nKey="io.labels.trackIoTimingOff"
              components={{ strong: <strong />, code: <code /> }}
            />
          </div>
        ) : null}

        <HeadlineStrip
          data={h}
          was={breakdownWas}
          window={rangeLabel}
          rows={breakdownQ.data?.rows ?? []}
          sparks={sparks}
        />

        <div className="row g-3">
          <div className="col-md-6">
            <DetailCard title={t('io.cards.checkpoints', { window: rangeLabel })} help={t('io.help.checkpoints')}>
              <Compared current={checkpointPoints} previous={bgWas ? checkpointWas : null}>
                {(rows) => (rows.length === 0 && !bgQ.isLoading ? (
                  <EmptyState title={t('io.empty.noBgwriterSamples')} />
                ) : (
                  <TimeSeries
                    data={rows}
                    stacked
                    xKey="bucket"
                    height={220}
                    xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
                    isLoading={bgQ.isLoading}
                    series={[
                      { dataKey: 'timed', label: t('io.series.timed'), colorIndex: 0 },
                      { dataKey: 'requested', label: t('io.series.requested'), colorIndex: 3 },
                    ]}
                  />
                ))}
              </Compared>
            </DetailCard>
          </div>
          <div className="col-md-6">
            <DetailCard title={t('io.cards.buffersWritten', { window: rangeLabel })} help={t('io.help.buffersWritten')}>
              <Compared current={writePoints} previous={bgWas ? writeWas : null}>
                {(rows) => (rows.length === 0 && !bgQ.isLoading ? (
                  <EmptyState title={t('io.empty.noBgwriterSamples')} />
                ) : (
                  <TimeSeries
                    data={rows}
                    stacked
                    xKey="bucket"
                    height={220}
                    xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
                    tooltipFormatter={(n) => fmtCompact(n)}
                    isLoading={bgQ.isLoading}
                    series={[
                      { dataKey: 'checkpoint', label: t('io.series.checkpoint'), colorIndex: 0 },
                      { dataKey: 'clean', label: t('io.series.bgwriter'), colorIndex: 2 },
                      { dataKey: 'backend', label: t('io.series.backend'), colorIndex: 4 },
                    ]}
                  />
                ))}
              </Compared>
            </DetailCard>
          </div>
        </div>

        <div className="row g-3">
          <div className="col-lg-6">
            <DetailCard title={t('io.cards.opsBySource', { window: rangeLabel })} help={t('io.help.opsBySource')}>
              <Compared current={seriesQ.data?.points ?? []} previous={seriesWas?.points}>
                {(points) => (
                  <OpsBySourceChart
                    points={points}
                    windowMinutes={windowMinutes}
                    bucketSecs={bucketSecs}
                    isLoading={seriesQ.isLoading}
                  />
                )}
              </Compared>
            </DetailCard>
          </div>
          <div className="col-lg-6">
            <DetailCard title={t('io.cards.timeBySource', { window: rangeLabel })} help={t('io.help.timeBySource')}>
              <Compared current={seriesQ.data?.points ?? []} previous={seriesWas?.points}>
                {(points) => (
                  <TimeBySourceChart
                    points={points}
                    windowMinutes={windowMinutes}
                    bucketSecs={bucketSecs}
                    isLoading={seriesQ.isLoading}
                  />
                )}
              </Compared>
            </DetailCard>
          </div>
        </div>

        <div className="row g-3">
          <div className="col-lg-6">
            <DetailCard title={t('io.cards.readOpsBySource', { window: rangeLabel })} help={t('io.help.readOpsBySource')}>
              <Compared current={seriesQ.data?.points ?? []} previous={seriesWas?.points}>
                {(points) => (
                  <ReadOpsChart
                    points={points}
                    windowMinutes={windowMinutes}
                    bucketSecs={bucketSecs}
                    isLoading={seriesQ.isLoading}
                  />
                )}
              </Compared>
            </DetailCard>
          </div>
          <div className="col-lg-6">
            <DetailCard title={t('io.cards.writeOpsBySource', { window: rangeLabel })} help={t('io.help.writeOpsBySource')}>
              <Compared current={seriesQ.data?.points ?? []} previous={seriesWas?.points}>
                {(points) => (
                  <WriteOpsChart
                    points={points}
                    windowMinutes={windowMinutes}
                    bucketSecs={bucketSecs}
                    isLoading={seriesQ.isLoading}
                  />
                )}
              </Compared>
            </DetailCard>
          </div>
        </div>

        <div>
          <ObjectsCard targetId={targetId} window={rangeLabel} range={params} compareRange={compareParams} compareQuery={compareQuery} />
        </div>

        <div>
          <BreakdownCard
            rows={breakdownQ.data?.rows ?? []}
            rowsWas={breakdownWas?.rows}
            window={rangeLabel}
          />
        </div>
      </CardStack>
    </PageAnnotations>
  );
}


interface IoSparks {
  reads: number[];
  writes: number[];
  readLat: number[];
  writeLat: number[];
  bgwriterHealth: number[];
  autovacShare: number[];
}

function HeadlineStrip({
  data,
  was,
  window,
  rows,
  sparks,
}: {
  data: IoHeadline | undefined;
  was: { headline: IoHeadline; rows: IoBreakdownRow[] } | undefined;
  window: string;
  rows: IoBreakdownRow[];
  sparks: IoSparks;
}) {
  const { t } = useTranslation();
  const diag = useMemo(() => computeDiagnostics(rows), [rows]);
  const diagWas = useMemo(() => (was ? computeDiagnostics(was.rows) : undefined), [was]);
  const headWas = was?.headline;
  const inverse = (share: number | null | undefined) => (share == null ? share : 1 - share);
  if (!data || !data.has_data) {
    return (
      <div className="row g-3">
        <div className="col-md-12">
          <EmptyState title={t('io.empty.noSamples')} />
        </div>
      </div>
    );
  }
  return (
    <div className="pg-metric-grid">
      <MetricCard
        label={t('io.cards.readLatency')} help={t('io.help.readLatency')}
        value={data.read_lat_ms != null ? fmtMs(data.read_lat_ms) : '-'}
        change={versus(data.read_lat_ms, headWas?.read_lat_ms, fmtMs)}
        hint={data.read_lat_ms == null ? t('io.labels.timingOff') : t('io.labels.avgPerRead')}
        tone={data.read_lat_ms != null && data.read_lat_ms > 50 ? 'danger'
            : data.read_lat_ms != null && data.read_lat_ms > 10 ? 'warning'
            : undefined}
        sparkline={sparks.readLat}
      />
      <MetricCard
        label={t('io.cards.writeLatency')} help={t('io.help.writeLatency')}
        value={data.write_lat_ms != null ? fmtMs(data.write_lat_ms) : '-'}
        change={versus(data.write_lat_ms, headWas?.write_lat_ms, fmtMs)}
        hint={data.write_lat_ms == null ? t('io.labels.timingOff') : t('io.labels.avgPerWrite')}
        tone={data.write_lat_ms != null && data.write_lat_ms > 50 ? 'danger'
            : data.write_lat_ms != null && data.write_lat_ms > 10 ? 'warning'
            : undefined}
        sparkline={sparks.writeLat}
      />
      <MetricCard
        label={t('io.cards.cacheHit')} help={t('io.help.cacheHit')}
        value={data.cache_hit_ratio != null ? fmtPct(data.cache_hit_ratio) : '-'}
        change={versus(data.cache_hit_ratio, headWas?.cache_hit_ratio, fmtPct)}
        hint={t('io.labels.clusterThisWindow')}
        tone={data.cache_hit_ratio != null && data.cache_hit_ratio < 0.85 ? 'danger'
            : data.cache_hit_ratio != null && data.cache_hit_ratio < 0.95 ? 'warning'
            : undefined}
      />
      <MetricCard
        label={t('io.cards.bgwriterHealth')} help={t('io.help.bgwriterHealth')}
        value={diag.backendWriteShare != null ? fmtPct(1 - diag.backendWriteShare) : '-'}
        change={versus(inverse(diag.backendWriteShare), inverse(diagWas?.backendWriteShare), fmtPct)}
        hint={
          diag.backendWriteShare == null
            ? t('io.labels.noWritesInWindow')
            : diag.backendWriteShare > 0.2
            ? t('io.labels.bgwriterBacklog', { share: fmtPct(diag.backendWriteShare) })
            : t('io.labels.bgwriterKeepingUp')
        }
        tone={
          diag.backendWriteShare == null ? undefined
            : diag.backendWriteShare > 0.4 ? 'danger'
            : diag.backendWriteShare > 0.2 ? 'warning'
            : 'success'
        }
        sparkline={sparks.bgwriterHealth}
      />
      <MetricCard
        label={t('io.cards.autovacuumShare')} help={t('io.help.autovacuumShare')}
        value={diag.autovacShare != null ? fmtPct(diag.autovacShare) : '-'}
        change={versus(diag.autovacShare, diagWas?.autovacShare, fmtPct)}
        hint={
          diag.autovacShare == null
            ? t('io.labels.noIoTimeRecorded')
            : diag.autovacShare > 0.4
            ? t('io.labels.autovacuumDominant')
            : t('io.labels.withinNormalRange')
        }
        tone={
          diag.autovacShare == null ? undefined
            : diag.autovacShare > 0.6 ? 'danger'
            : diag.autovacShare > 0.4 ? 'warning'
            : 'success'
        }
        sparkline={sparks.autovacShare}
      />
      <MetricCard
        label={t('io.cards.ringBufferReuse')} help={t('io.help.ringBufferReuse')}
        value={diag.reuseRate != null ? fmtPct(diag.reuseRate) : '-'}
        change={versus(diag.reuseRate, diagWas?.reuseRate, fmtPct)}
        hint={
          diag.reuseRate == null
            ? t('io.labels.noBulkIo')
            : diag.reuseRate < 0.7
            ? t('io.labels.bulkEvicting')
            : t('io.labels.bulkRingEffective')
        }
        tone={
          diag.reuseRate == null ? undefined
            : diag.reuseRate < 0.5 ? 'danger'
            : diag.reuseRate < 0.7 ? 'warning'
            : 'success'
        }
      />
      <MetricCard
        label={t('io.cards.readOps', { window })} help={t('io.help.readOps')}
        value={fmtCompact(data.reads_per_sec)}
        change={versus(data.reads_per_sec, headWas?.reads_per_sec, fmtCompact)}
        hint={t('io.labels.logicalAboveOsCache')}
        sparkline={sparks.reads}
      />
      <MetricCard
        label={t('io.cards.writeOps', { window })} help={t('io.help.writeOps')}
        value={fmtCompact(data.writes_per_sec)}
        change={versus(data.writes_per_sec, headWas?.writes_per_sec, fmtCompact)}
        hint={t('io.labels.logicalAboveOsCache')}
        sparkline={sparks.writes}
      />
    </div>
  );
}


function pivotBySource(
  points: IoSeriesPoint[],
  toValue: (p: IoSeriesPoint) => number,
): {
  data: Array<Record<string, number | null>>;
  series: SeriesDef[];
} {
  if (points.length === 0) return { data: [], series: [] };
  const buckets = new Map<number, Record<string, number | null>>();
  const gaps = new Set<number>();
  const totals = new Map<string, number>();
  for (const p of points) {
    const t = new Date(p.bucket).getTime();
    const row = buckets.get(t) ?? { bucket: t };
    buckets.set(t, row);
    if (p.reads == null) {
      gaps.add(t);
      continue;
    }
    const v = toValue(p);
    row[p.backend_type] = ((row[p.backend_type] as number) ?? 0) + v;
    totals.set(p.backend_type, (totals.get(p.backend_type) ?? 0) + v);
  }
  const ordered = Array.from(totals.entries())
    .sort((a, b) => b[1] - a[1])
    .map(([k]) => k);
  const data = Array.from(buckets.values())
    .map((row) => {
      const gap = gaps.has(row.bucket as number);
      for (const k of ordered) if (row[k] == null) row[k] = gap ? null : 0;
      return row;
    })
    .sort((a, b) => (a.bucket as number) - (b.bucket as number));
  const series: SeriesDef[] = ordered.map((k, i) => ({
    dataKey: k,
    label: k,
    colorIndex: i,
  }));
  return { data, series };
}

function fmtPgVersion(num: number): string {
  const major = Math.floor(num / 10000);
  const minor = Math.floor(num / 100) % 100;
  const patch = num % 100;
  return major >= 10 ? `${major}.${patch}` : `${major}.${minor}.${patch}`;
}


interface SeriesChartProps {
  points: IoSeriesPoint[];
  windowMinutes: number;
  bucketSecs: number;
  isLoading?: boolean;
}

function OpsBySourceChart({ points, windowMinutes, bucketSecs, isLoading }: SeriesChartProps) {
  const { t } = useTranslation();
  const { data, series } = useMemo(
    () => pivotBySource(points, (p) => ((p.reads ?? 0) + (p.writes ?? 0)) / bucketSecs),
    [points, bucketSecs],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('io.empty.noOps')} />;
  return (
    <TimeSeries
      data={data}
      series={series}
      stacked
      xKey="bucket"
      height={240}
      tooltipFormatter={fmtCompact}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
    />
  );
}

function TimeBySourceChart({ points, windowMinutes, bucketSecs, isLoading }: SeriesChartProps) {
  const { t } = useTranslation();
  const { data, series } = useMemo(
    () => pivotBySource(points, (p) => ((p.read_time_ms ?? 0) + (p.write_time_ms ?? 0)) / bucketSecs * 60),
    [points, bucketSecs],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('io.empty.noTime')} />;
  return (
    <TimeSeries
      data={data}
      series={series}
      stacked
      xKey="bucket"
      height={240}
      yFormatter={fmtMs}
      tooltipFormatter={fmtMs}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
    />
  );
}

function ReadOpsChart({ points, windowMinutes, bucketSecs, isLoading }: SeriesChartProps) {
  const { t } = useTranslation();
  const { data, series } = useMemo(
    () => pivotBySource(points, (p) => (p.reads ?? 0) / bucketSecs),
    [points, bucketSecs],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('io.empty.noReads')} />;
  return (
    <TimeSeries
      data={data}
      series={series}
      stacked
      xKey="bucket"
      height={220}
      tooltipFormatter={fmtCompact}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
    />
  );
}

function WriteOpsChart({ points, windowMinutes, bucketSecs, isLoading }: SeriesChartProps) {
  const { t } = useTranslation();
  const { data, series } = useMemo(
    () => pivotBySource(points, (p) => (p.writes ?? 0) / bucketSecs),
    [points, bucketSecs],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('io.empty.noWrites')} />;
  return (
    <TimeSeries
      data={data}
      series={series}
      stacked
      xKey="bucket"
      height={220}
      tooltipFormatter={fmtCompact}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      isLoading={isLoading}
    />
  );
}


interface Diagnostics {
  backendWriteShare: number | null;
  autovacShare: number | null;   // share of I/O time spent by autovacuum
  reuseRate: number | null;       // bulk-context reuses / (reuses + evictions)
}

function computeDiagnostics(rows: IoBreakdownRow[]): Diagnostics {
  let totalWrites = 0;
  let clientBackendWrites = 0;
  let totalIoTime = 0;
  let autovacIoTime = 0;
  let bulkReuses = 0;
  let bulkEvictions = 0;
  for (const r of rows) {
    totalWrites += r.writes;
    totalIoTime += r.read_time_ms + r.write_time_ms;
    if (r.backend_type === 'client backend') {
      clientBackendWrites += r.writes;
    }
    if (r.backend_type === 'autovacuum worker') {
      autovacIoTime += r.read_time_ms + r.write_time_ms;
    }
    if (r.context === 'bulkread' || r.context === 'bulkwrite') {
      bulkReuses += r.reuses;
      bulkEvictions += r.evictions;
    }
  }
  return {
    backendWriteShare: totalWrites > 0 ? clientBackendWrites / totalWrites : null,
    autovacShare: totalIoTime > 0 ? autovacIoTime / totalIoTime : null,
    reuseRate:
      bulkReuses + bulkEvictions > 0
        ? bulkReuses / (bulkReuses + bulkEvictions)
        : null,
  };
}


type BreakdownRow = IoBreakdownRow & { total_ops: number };

const BREAKDOWN_SORT: Record<string, (r: BreakdownRow) => unknown> = {
  backend_type: (r) => r.backend_type,
  context: (r) => r.context,
  object: (r) => r.object,
  total_ops: (r) => r.total_ops,
  reads: (r) => r.reads,
  writes: (r) => r.writes,
  read_lat_ms: (r) => r.read_lat_ms,
  write_lat_ms: (r) => r.write_lat_ms,
  cache_hit_ratio: (r) => r.cache_hit_ratio,
  evictions: (r) => r.evictions,
  reuses: (r) => r.reuses,
  extends: (r) => r.extends,
  fsync_time_ms: (r) => r.fsync_time_ms,
};

const breakdownKey = (r: IoBreakdownRow) => `${r.backend_type}|${r.object}|${r.context}`;

function BreakdownCard({
  rows,
  rowsWas,
  window,
}: {
  rows: IoBreakdownRow[];
  rowsWas: IoBreakdownRow[] | undefined;
  window: string;
}) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | undefined>({
    id: 'total_ops',
    dir: 'desc',
  });
  const decorated = useMemo(
    () => rows.map((r) => ({ ...r, total_ops: r.reads + r.writes })),
    [rows],
  );
  const sorted = useSorted(decorated, sort, BREAKDOWN_SORT);
  const was = useMemo(() => {
    if (!rowsWas) return null;
    const byKey = new Map(rowsWas.map((r) => [breakdownKey(r), r]));
    return (r: IoBreakdownRow) => byKey.get(breakdownKey(r));
  }, [rowsWas]);
  const count = (pick: (r: IoBreakdownRow) => number) => (r: BreakdownRow) =>
    (was ? versus(pick(r), pick(was(r) ?? { ...r, reads: 0, writes: 0 }), fmtCompact) : undefined);

  const columns: Column<BreakdownRow>[] = [
    { id: 'backend_type', header: t('io.cols.source'), cell: (r) => r.backend_type, sortable: true },
    { id: 'context', header: t('io.cols.context'), cell: (r) => (
      <span className="small text-secondary">{r.context}</span>
    ), sortable: true },
    { id: 'object', header: t('io.cols.object'), cell: (r) => (
      <span className="small text-secondary">{r.object}</span>
    ), sortable: true, hiddenByDefault: true },
    { id: 'total_ops', header: t('io.cols.ops'), cell: (r) => fmtCompact(r.total_ops), change: count((r) => r.reads + r.writes), sortable: true, numeric: true },
    { id: 'reads', header: t('io.cols.reads'), cell: (r) => fmtCompact(r.reads), change: count((r) => r.reads), sortable: true, numeric: true },
    { id: 'writes', header: t('io.cols.writes'), cell: (r) => fmtCompact(r.writes), change: count((r) => r.writes), sortable: true, numeric: true },
    {
      id: 'read_lat_ms',
      header: t('io.cols.readLat'),
      cell: (r) => r.read_lat_ms != null
        ? fmtMs(r.read_lat_ms)
        : <span className="text-secondary">-</span>,
      change: (r) => (was ? versus(r.read_lat_ms, was(r)?.read_lat_ms, fmtMs) : undefined),
      sortable: true, numeric: true,
    },
    {
      id: 'write_lat_ms',
      header: t('io.cols.writeLat'),
      cell: (r) => r.write_lat_ms != null
        ? fmtMs(r.write_lat_ms)
        : <span className="text-secondary">-</span>,
      sortable: true, numeric: true,
    },
    {
      id: 'cache_hit_ratio',
      header: t('io.cols.cacheHit'),
      cell: (r) => r.cache_hit_ratio != null
        ? fmtPct(r.cache_hit_ratio)
        : <span className="text-secondary">-</span>,
      sortable: true, numeric: true,
    },
    { id: 'evictions', header: t('io.cols.evictions'), cell: (r) => fmtCompact(r.evictions), sortable: true, numeric: true, hiddenByDefault: true },
    { id: 'reuses', header: t('io.cols.reuses'), cell: (r) => fmtCompact(r.reuses), sortable: true, numeric: true, hiddenByDefault: true },
    { id: 'extends', header: t('io.cols.extends'), cell: (r) => fmtCompact(r.extends), sortable: true, numeric: true, hiddenByDefault: true },
    {
      id: 'fsync_time_ms',
      header: t('io.cols.fsyncTime'),
      cell: (r) => r.fsync_time_ms > 0 ? fmtMs(r.fsync_time_ms) : <span className="text-secondary">-</span>,
      sortable: true, numeric: true, hiddenByDefault: true,
    },
  ];

  return (
    <DetailCard
      title={t('io.cards.ioBySource', { window })} help={t('io.help.ioBySource')}
      bodyClassName="p-0"
    >
      {rows.length === 0 ? (
        <EmptyState title={t('io.empty.noSamples')} />
      ) : (
        <DataTable
          rows={sorted}
          columns={columns}
          rowKey={breakdownKey}
          sort={sort}
          onSortChange={setSort}
          caption={t('io.captions.breakdown')}
        />
      )}
    </DetailCard>
  );
}


type ObjectVM = IoObjectRow & { bytes_read: number; hit_ratio: number | null };

const objectKey = (r: IoObjectRow) => `${r.kind}|${r.database}|${r.schema_name}|${r.relation}|${r.index_name}`;

const OBJECT_SORT: Record<string, (r: ObjectVM) => unknown> = {
  object: (r) => `${r.relation}.${r.index_name}`,
  kind: (r) => r.kind,
  bytes_read: (r) => r.bytes_read,
  hit_ratio: (r) => r.hit_ratio ?? -1,
};

function ObjectsCard({
  targetId,
  window,
  range,
  compareRange,
  compareQuery,
}: {
  targetId: string;
  window: string;
  range: WindowParams;
  compareRange: WindowParams;
  compareQuery: { enabled: boolean };
}) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | undefined>({ id: 'bytes_read', dir: 'desc' });
  const q = useIoObjects(
    targetId,
    { ...range, limit: 20 },
    { query: { refetchInterval: pollEvery(range, REFETCH.SLOW) } },
  );

  const wasQ = useIoObjects(targetId, { ...compareRange, limit: 50 }, { query: compareQuery });
  const was = useMemo(() => {
    if (!wasQ.data) return null;
    return new Map(wasQ.data.objects.map((r) => [objectKey(r), r]));
  }, [wasQ.data]);

  const blockSize = q.data?.block_size ?? 8192;
  const decorated: ObjectVM[] = useMemo(
    () =>
      (q.data?.objects ?? []).map((r) => {
        const total = r.blks_hit + r.blks_read;
        return {
          ...r,
          bytes_read: r.blks_read * blockSize,
          hit_ratio: total > 0 ? r.blks_hit / total : null,
        };
      }),
    [q.data, blockSize],
  );
  const sorted = useSorted(decorated, sort, OBJECT_SORT);

  const columns: Column<ObjectVM>[] = [
    {
      id: 'object',
      header: t('io.cols.objectName'),
      cell: (r) => {
        const to =
          r.kind === 'index'
            ? `/t/${targetId}/indexes/${encodeURIComponent(r.database)}/${encodeURIComponent(
                r.schema_name,
              )}/${encodeURIComponent(r.relation)}/${encodeURIComponent(r.index_name)}`
            : `/t/${targetId}/tables/${encodeURIComponent(r.database)}/${encodeURIComponent(
                r.schema_name,
              )}/${encodeURIComponent(r.relation)}`;
        return (
          <Link to={to} className="text-decoration-none">
            <span className="text-secondary">
              {r.database}.{r.schema_name}.
            </span>
            {r.kind === 'index' ? (
              <>
                <span className="text-secondary">{r.relation}.</span>
                <strong>{r.index_name}</strong>
              </>
            ) : (
              <strong>{r.relation}</strong>
            )}
          </Link>
        );
      },
      sortable: true,
    },
    {
      id: 'kind',
      header: t('io.cols.kind'),
      cell: (r) => (
        <StatusBadge tone="secondary">
          {r.kind === 'index' ? t('io.labels.kindIndex') : t('io.labels.kindTable')}
        </StatusBadge>
      ),
      sortable: true,
    },
    {
      id: 'bytes_read',
      header: t('io.cols.bytesRead'),
      cell: (r) => fmtBytes(r.bytes_read),
      change: (r) => {
        const before = was?.get(objectKey(r));
        return before ? versus(r.bytes_read, before.blks_read * blockSize, fmtBytes) : undefined;
      },
      sortable: true,
      numeric: true,
    },
    {
      id: 'hit_ratio',
      header: t('io.cols.cacheHit'),
      cell: (r) =>
        r.hit_ratio != null ? (
          <span className={r.hit_ratio < 0.9 ? 'text-warning' : undefined}>
            {fmtPct(r.hit_ratio)}
          </span>
        ) : (
          <span className="text-secondary">-</span>
        ),
      sortable: true,
      numeric: true,
    },
  ];

  return (
    <DetailCard
      title={t('io.cards.topObjects', { window })}
      help={t('io.help.topObjects')}
      bodyClassName="p-0"
    >
      {q.isLoading ? null : sorted.length === 0 ? (
        <EmptyState title={t('io.empty.noObjects')} />
      ) : (
        <DataTable
          rows={sorted}
          columns={columns}
          rowKey={objectKey}
          sort={sort}
          onSortChange={setSort}
          caption={t('io.captions.topObjects')}
        />
      )}
    </DetailCard>
  );
}
