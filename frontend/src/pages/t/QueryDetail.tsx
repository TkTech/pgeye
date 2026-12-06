import { annotationScope, queryEvents } from './annotations/scopes';
import { PageAnnotations } from './annotations/PageAnnotations';
import { useMemo } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import {
  useStatementDetail,
  useStatementSeries,
} from '@/lib/generated/collection/collection';
import type {
  StatementDetailOut,
  StatementSeriesPoint,
  StatementTableOut,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { MissingStatStatementsBanner } from '@/components/common/MissingStatStatementsBanner';
import { DetailCard } from '@/components/common/DetailCard';
import { MetricCard } from '@/components/charts/MetricCard';
import { EmptyState } from '@/components/common/EmptyState';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { ResourceDetail } from '@/components/common/ResourceDetail';
import { StatusBadge } from '@/components/common/StatusBadge';
import { Compared } from '@/components/charts/Compared';
import { trend } from '@/components/charts/trend';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtMs, fmtPct, fmtRelative } from '@/lib/format';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';
import { versus } from '@/lib/versus';

export default function QueryDetailPage() {
  const { t } = useTranslation();
  const { targetId = '', fingerprint = '' } = useParams<{
    targetId: string;
    fingerprint: string;
  }>();
  // The navigating row names the database this page is scoped to; a
  // fingerprint is a per-database row in pg_stat_statements, so the detail
  // never collapses the same shape across databases. Hand-typed URLs
  // without ?db= get the union view.
  const [searchParams] = useSearchParams();
  const database = searchParams.get('db') ?? undefined;
  const { params, window: rangeLabel, compareParams, compareQuery } = useTimeRange('metrics');

  const detailQ = useStatementDetail<StatementDetailOut>(
    targetId,
    fingerprint,
    { ...params, ...(database !== undefined && { database }) },
    { query: { refetchInterval: pollEvery(params, REFETCH.LIVE) } },
  );
  const seriesQ = useStatementSeries(
    targetId,
    fingerprint,
    { ...params, ...(database !== undefined && { database }) },
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const detailWas = useStatementDetail<StatementDetailOut>(
    targetId,
    fingerprint,
    { ...compareParams, ...(database !== undefined && { database }) },
    { query: compareQuery },
  ).data;
  const seriesWas = useStatementSeries(
    targetId,
    fingerprint,
    { ...compareParams, ...(database !== undefined && { database }) },
    { query: compareQuery },
  ).data;

  return (
    <ResourceDetail
      query={detailQ}
      notFoundLabel={t('queryDetail.notFound')}
      loadFailedLabel={t('common.loadFailed')}
      notFoundBefore={<MissingStatStatementsBanner targetId={targetId} />}
    >
      {(d) => (
        <PageAnnotations tier="metrics" compact kinds={queryEvents} scopes={["server-settings", "statement-counters",
          database ? annotationScope("query", database, fingerprint) : annotationScope("query", fingerprint),
          ...(d.tables ?? []).filter(row => row.schema_exact && row.database)
            .map(row => annotationScope("table", row.database, row.schema_name, row.relation)),
        ]}>
          <QueryDetailView
            d={d}
            database={database || d.databases[0]?.database || ''}
            was={detailWas}
            targetId={targetId}
            points={seriesQ.data?.points ?? []}
            pointsWas={seriesWas?.points}
            seriesLoading={seriesQ.isLoading}
            window={rangeLabel}
            windowMinutes={params.minutes}
          />
        </PageAnnotations>
      )}
    </ResourceDetail>
  );
}

function QueryDetailView({
  d,
  database,
  was,
  targetId,
  points,
  pointsWas,
  seriesLoading,
  window,
  windowMinutes,
}: {
  d: StatementDetailOut;
  database: string;
  was: StatementDetailOut | undefined;
  targetId: string;
  points: StatementSeriesPoint[];
  pointsWas: StatementSeriesPoint[] | undefined;
  seriesLoading: boolean;
  window: string;
  windowMinutes: number;
}) {
  const { t } = useTranslation();
  const blockSize = d.block_size ?? 8192;
  const trends = useMemo(() => ({
    calls: trend(points, (p) => p.calls),
    totalTime: trend(points, (p) => p.total_exec_time_ms),
    meanTime: trend(points, (p) => p.mean_exec_time_ms),
    cacheHit: trend(points, (p) => p.cache_hit_ratio),
    ioTime: trend(points, (p) => (
      p.blk_read_time_ms == null && p.blk_write_time_ms == null
        ? null
        : (p.blk_read_time_ms ?? 0) + (p.blk_write_time_ms ?? 0)
    )),
    wal: trend(points, (p) => p.wal_bytes),
    temp: trend(points, (p) => p.temp_blks_written),
    dirtied: trend(points, (p) => p.shared_blks_dirtied),
  }), [points]);
  return (
    <CardStack>
      <MissingStatStatementsBanner targetId={targetId} />

      <div className="pg-metric-grid">
        <MetricCard
          label={t('queryDetail.cards.calls', { window })} help={t('queryDetail.help.calls')}
          value={fmtCompact(d.calls)}
          sparkline={trends.calls}
          change={versus(d.calls, was?.calls, fmtCompact)}
          hint={
            [
              ...d.databases.map((db) => t('queryDetail.labels.databaseCalls', {
                database: db.database,
                calls: fmtCompact(db.calls),
              })),
              d.last_seen && t('queryDetail.labels.lastSeen', { when: fmtRelative(d.last_seen) }),
            ].filter(Boolean).join(' · ')
          }
        />
        <MetricCard
          label={t('queryDetail.cards.totalTime', { window })} help={t('queryDetail.help.totalTime')}
          value={fmtMs(d.total_exec_time_ms)}
          sparkline={trends.totalTime}
          change={versus(d.total_exec_time_ms, was?.total_exec_time_ms, fmtMs)}
          hint={
            d.total_plan_time_ms > 0
              ? t('queryDetail.labels.plan', { value: fmtMs(d.total_plan_time_ms) })
              : undefined
          }
        />
        <MetricCard
          label={t('queryDetail.cards.meanTime')} help={t('queryDetail.help.meanTime')}
          value={fmtMs(d.mean_exec_time_ms)}
          sparkline={trends.meanTime}
          change={versus(d.mean_exec_time_ms, was?.mean_exec_time_ms, fmtMs)}
          hint={
            d.mean_plan_time_ms > 0
              ? t('queryDetail.labels.plan', { value: fmtMs(d.mean_plan_time_ms) })
              : undefined
          }
        />
        <MetricCard
          label={t('queryDetail.cards.cacheHit')} help={t('queryDetail.help.cacheHit')}
          value={d.cache_hit_ratio !== null ? fmtPct(d.cache_hit_ratio) : '-'}
          sparkline={trends.cacheHit}
          change={versus(d.cache_hit_ratio, was?.cache_hit_ratio, fmtPct)}
          hint={
            d.shared_blks_hit + d.shared_blks_read > 0
              ? t('queryDetail.labels.hitsReads', {
                  hits: fmtCompact(d.shared_blks_hit),
                  reads: fmtCompact(d.shared_blks_read),
                })
              : undefined
          }
        />
        <MetricCard
          label={t('queryDetail.cards.bufferIoTime')} help={t('queryDetail.help.bufferIoTime')}
          value={fmtMs(d.blk_read_time_ms + d.blk_write_time_ms)}
          sparkline={trends.ioTime}
          change={versus(
            d.blk_read_time_ms + d.blk_write_time_ms,
            was ? was.blk_read_time_ms + was.blk_write_time_ms : undefined,
            fmtMs,
          )}
          hint={
            d.blk_read_time_ms + d.blk_write_time_ms > 0
              ? t('queryDetail.labels.readWrite', {
                  read: fmtMs(d.blk_read_time_ms),
                  write: fmtMs(d.blk_write_time_ms),
                })
              : t('queryDetail.labels.trackIoTimingOff')
          }
        />
        <MetricCard
          label={t('queryDetail.cards.wal')} help={t('queryDetail.help.wal')}
          value={fmtBytes(d.wal_bytes)}
          sparkline={trends.wal}
          change={versus(d.wal_bytes, was?.wal_bytes, fmtBytes)}
          hint={
            (d.wal_records ?? 0) > 0 || (d.wal_fpi ?? 0) > 0
              ? t('queryDetail.labels.walDetail', {
                  fpi: fmtCompact(d.wal_fpi ?? 0),
                  records: fmtCompact(d.wal_records ?? 0),
                })
              : undefined
          }
        />
        <MetricCard
          label={t('queryDetail.cards.tempSpill')} help={t('queryDetail.help.tempSpill')}
          value={fmtBytes((d.temp_blks_written ?? 0) * blockSize)}
          sparkline={trends.temp}
          change={versus(
            (d.temp_blks_written ?? 0) * blockSize,
            was ? (was.temp_blks_written ?? 0) * blockSize : undefined,
            fmtBytes,
          )}
          hint={
            (d.temp_blks_written ?? 0) > 0
              ? t('queryDetail.labels.tempDetail', {
                  read: fmtBytes((d.temp_blks_read ?? 0) * (d.block_size ?? 8192)),
                  perCall: fmtBytes(
                    d.calls > 0
                      ? ((d.temp_blks_written ?? 0) * (d.block_size ?? 8192)) / d.calls
                      : 0,
                  ),
                })
              : undefined
          }
        />
        <MetricCard
          label={t('queryDetail.cards.bufferWrites')} help={t('queryDetail.help.bufferWrites')}
          value={fmtBytes((d.shared_blks_dirtied ?? 0) * blockSize)}
          sparkline={trends.dirtied}
          change={versus(
            (d.shared_blks_dirtied ?? 0) * blockSize,
            was ? (was.shared_blks_dirtied ?? 0) * blockSize : undefined,
            fmtBytes,
          )}
          hint={
            (d.shared_blks_written ?? 0) > 0
              ? t('queryDetail.labels.writtenBack', {
                  written: fmtBytes((d.shared_blks_written ?? 0) * (d.block_size ?? 8192)),
                })
              : undefined
          }
        />
      </div>

      <DetailCard title={t('queryDetail.cards.queryText')} actions={<Link className="btn btn-sm btn-outline-secondary"
        to={`/t/${targetId}/queries/${d.fingerprint}/planner?db=${encodeURIComponent(database)}`}>{t('planner.title')}</Link>}>
        <pre className="mb-0 small" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          <code>{d.query_text ? <HighlightedSql text={d.query_text} /> : '-'}</code>
        </pre>
        {(d.tables?.length ?? 0) > 0 ? (
          <ReferencedTables tables={d.tables!} targetId={targetId} />
        ) : null}
      </DetailCard>

      <div className="row g-3">
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.meanTimeWindow', { window })} help={t('queryDetail.help.meanTimeWindow')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <MeanTimeChart points={points} windowMinutes={windowMinutes} isLoading={seriesLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.callsOverTime', { window })} help={t('queryDetail.help.callsOverTime')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <CallsChart points={points} windowMinutes={windowMinutes} isLoading={seriesLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
      </div>

      <div className="row g-3">
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.cacheHitRatio', { window })} help={t('queryDetail.help.cacheHitRatio')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <CacheChart points={points} windowMinutes={windowMinutes} isLoading={seriesLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.walBytes', { window })} help={t('queryDetail.help.walBytes')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <WalChart points={points} windowMinutes={windowMinutes} isLoading={seriesLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
      </div>

      <div className="row g-3">
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.tempSpillSeries', { window })} help={t('queryDetail.help.tempSpillSeries')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <TempSpillChart
                  points={points}
                  windowMinutes={windowMinutes}
                  isLoading={seriesLoading}
                  blockSize={d.block_size ?? 8192}
                />
              )}
            </Compared>
          </DetailCard>
        </div>
        <div className="col-md-6">
          <DetailCard title={t('queryDetail.cards.bufferWritesSeries', { window })} help={t('queryDetail.help.bufferWritesSeries')}>
            <Compared current={points} previous={pointsWas}>
              {(points) => (
                <BufferWritesChart
                  points={points}
                  windowMinutes={windowMinutes}
                  isLoading={seriesLoading}
                  blockSize={d.block_size ?? 8192}
                />
              )}
            </Compared>
          </DetailCard>
        </div>
      </div>
    </CardStack>
  );
}

function ReferencedTables({
  tables,
  targetId,
}: {
  tables: StatementTableOut[];
  targetId: string;
}) {
  const groups: { key: string; items: StatementTableOut[] }[] = [];
  const candidatesByRelation = new Map<string, { key: string; items: StatementTableOut[] }>();
  for (const tbl of tables) {
    if (tbl.schema_exact) {
      groups.push({ key: `${tbl.schema_name}.${tbl.relation}`, items: [tbl] });
      continue;
    }
    const group = candidatesByRelation.get(tbl.relation);
    if (group) {
      group.items.push(tbl);
    } else {
      const fresh = { key: `?${tbl.relation}`, items: [tbl] };
      candidatesByRelation.set(tbl.relation, fresh);
      groups.push(fresh);
    }
  }
  return (
    <div className="d-flex flex-wrap gap-2 align-items-start mt-3">
      {groups.map((group) =>
        group.items.length === 1 && group.items[0] ? (
          <TableLink key={group.key} tbl={group.items[0]} targetId={targetId} />
        ) : (
          <div key={group.key} className="d-flex flex-column gap-1">
            {group.items.map((tbl) => (
              <TableLink
                key={`${tbl.schema_name}.${tbl.relation}`}
                tbl={tbl}
                targetId={targetId}
              />
            ))}
          </div>
        ),
      )}
    </div>
  );
}

function TableLink({
  tbl,
  targetId,
}: {
  tbl: StatementTableOut;
  targetId: string;
}) {
  const { t } = useTranslation();
  const label = (
    <>
      <code className="small">
        {tbl.schema_name ? `${tbl.schema_name}.${tbl.relation}` : tbl.relation}
      </code>
      <StatusBadge className="ms-auto" tone={tbl.is_write ? 'warning' : 'secondary'}>
        {tbl.is_write ? t('queryDetail.labels.writes') : t('queryDetail.labels.reads')}
      </StatusBadge>
    </>
  );
  if (!tbl.schema_name || !tbl.database) {
    return (
      <span className="pg-table-chip d-inline-flex align-items-center gap-2 border px-2 py-1">
        {label}
      </span>
    );
  }
  const candidate = !tbl.schema_exact;
  return (
    <Link
      to={`/t/${targetId}/tables/${encodeURIComponent(tbl.database)}/${encodeURIComponent(tbl.schema_name)}/${encodeURIComponent(tbl.relation)}`}
      className={`pg-table-chip d-inline-flex align-items-center gap-2 border px-2 py-1 text-decoration-none${candidate ? ' pg-table-chip-candidate' : ''}`}
      title={candidate ? t('queryDetail.labels.candidateSchema') : undefined}
    >
      {label}
    </Link>
  );
}

function toBuckets<T extends Record<string, unknown>>(
  points: StatementSeriesPoint[],
  pick: (p: StatementSeriesPoint) => T,
): (T & { bucket: number })[] {
  return points.map((p) => ({
    bucket: new Date(p.bucket).getTime(),
    ...pick(p),
  }));
}

interface ChartProps {
  points: StatementSeriesPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}

function MeanTimeChart({ points, windowMinutes, isLoading }: ChartProps) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      toBuckets(points, (p) => ({
        exec: p.mean_exec_time_ms === null ? null : Math.round(p.mean_exec_time_ms * 100) / 100,
        plan: p.mean_plan_time_ms === null ? null : Math.round(p.mean_plan_time_ms * 100) / 100,
      })),
    [points],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('queryDetail.empty.noData')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtMs(n)}
      isLoading={isLoading}
      series={[
        { dataKey: 'exec', label: t('queryDetail.series.exec'), colorIndex: 0 },
        { dataKey: 'plan', label: t('queryDetail.series.plan'), colorIndex: 3 },
      ]}
    />
  );
}

function CallsChart({ points, windowMinutes, isLoading }: ChartProps) {
  const { t } = useTranslation();
  const data = useMemo(
    () => toBuckets(points, (p) => ({ calls: p.calls })),
    [points],
  );
  if (data.length === 0 && !isLoading) return <EmptyState title={t('queryDetail.empty.noData')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtCompact(n)}
      isLoading={isLoading}
      series={[{ dataKey: 'calls', label: t('queryDetail.series.calls'), colorIndex: 2 }]}
    />
  );
}

function CacheChart({ points, windowMinutes, isLoading }: ChartProps) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      toBuckets(points, (p) => ({
        ratio:
          p.cache_hit_ratio === null
            ? null
            : Math.round(p.cache_hit_ratio * 1000) / 10,
      })),
    [points],
  );
  const hasAny = data.some((d) => d.ratio !== null);
  if (!hasAny && !isLoading) return <EmptyState title={t('queryDetail.empty.noBufferActivity')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => `${n.toFixed(1)}%`}
      isLoading={isLoading && data.length === 0}
      series={[{ dataKey: 'ratio', label: t('queryDetail.series.cacheHitPct'), colorIndex: 1 }]}
    />
  );
}

function TempSpillChart({
  points,
  windowMinutes,
  isLoading,
  blockSize,
}: ChartProps & { blockSize: number }) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      toBuckets(points, (p) => ({
        temp: p.temp_blks_written == null ? null : p.temp_blks_written * blockSize,
      })),
    [points, blockSize],
  );
  const hasAny = data.some((d) => d.temp != null && d.temp > 0);
  if (!hasAny && !isLoading) return <EmptyState title={t('queryDetail.empty.noTempActivity')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtBytes(n)}
      isLoading={isLoading && data.length === 0}
      series={[{ dataKey: 'temp', label: t('queryDetail.series.tempSpill'), colorIndex: 5 }]}
    />
  );
}

function BufferWritesChart({
  points,
  windowMinutes,
  isLoading,
  blockSize,
}: ChartProps & { blockSize: number }) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      toBuckets(points, (p) => ({
        dirtied: p.shared_blks_dirtied == null ? null : p.shared_blks_dirtied * blockSize,
        written: p.shared_blks_written == null ? null : p.shared_blks_written * blockSize,
      })),
    [points, blockSize],
  );
  const hasAny = data.some(
    (d) => (d.dirtied != null && d.dirtied > 0) || (d.written != null && d.written > 0),
  );
  if (!hasAny && !isLoading) return <EmptyState title={t('queryDetail.empty.noWriteActivity')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtBytes(n)}
      isLoading={isLoading && data.length === 0}
      series={[
        { dataKey: 'dirtied', label: t('queryDetail.series.dirtied'), colorIndex: 6 },
        { dataKey: 'written', label: t('queryDetail.series.written'), colorIndex: 7 },
      ]}
    />
  );
}

function WalChart({ points, windowMinutes, isLoading }: ChartProps) {
  const { t } = useTranslation();
  const data = useMemo(
    () => toBuckets(points, (p) => ({ wal: p.wal_bytes })),
    [points],
  );
  const hasAny = data.some((d) => d.wal != null && d.wal > 0);
  if (!hasAny && !isLoading) return <EmptyState title={t('queryDetail.empty.noWalActivity')} />;
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtBytes(n)}
      isLoading={isLoading && data.length === 0}
      series={[{ dataKey: 'wal', label: t('queryDetail.series.walBytes'), colorIndex: 4 }]}
    />
  );
}

