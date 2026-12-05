import { annotationScope, databaseEvents } from '@/components/charts/annotationScopes';
import { PageAnnotations } from '@/components/charts/PageAnnotations';
import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft } from 'lucide-react';

import {
  useIndexDetail,
  useIndexUsageSeries,
} from '@/lib/generated/collection/collection';
import type {
  IndexDetailOut,
  IndexUsagePoint,
} from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { ResourceDetail } from '@/components/common/ResourceDetail';
import { StatusBadge } from '@/components/common/StatusBadge';
import { MetricCard } from '@/components/charts/MetricCard';
import { Compared } from '@/components/charts/Compared';
import { trend } from '@/components/charts/trend';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtDuration, fmtRelative } from '@/lib/format';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';

export default function IndexDetailPage() {
  const { t } = useTranslation();
  const {
    targetId = '',
    database = '',
    schema_name = '',
    relation = '',
    index_name = '',
  } = useParams<{
    targetId: string;
    database: string;
    schema_name: string;
    relation: string;
    index_name: string;
  }>();
  const { params, window: rangeLabel, compareParams, compareQuery } = useTimeRange('full');

  const asOf = useAsOf();
  const detailQ = useIndexDetail<IndexDetailOut>(
    targetId,
    database,
    schema_name,
    relation,
    index_name,
    asOf,
    { query: { refetchInterval: pollEvery(asOf, REFETCH.MEDIUM) } },
  );
  const seriesQ = useIndexUsageSeries(
    targetId,
    database,
    schema_name,
    relation,
    index_name,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const seriesWas = useIndexUsageSeries(
    targetId,
    database,
    schema_name,
    relation,
    index_name,
    compareParams,
    { query: compareQuery },
  ).data;

  return (
    <ResourceDetail
      query={detailQ}
      fallbackTitle={index_name}
      notFoundLabel={t('indexDetail.notFound')}
      loadFailedLabel={t('common.loadFailed')}
    >
      {(d) => <IndexDetailView
        d={d}
        targetId={targetId}
        database={database}
        schema_name={schema_name}
        relation={relation}
        index_name={index_name}
        seriesQ={seriesQ}
        pointsWas={seriesWas?.points}
        window={rangeLabel}
        windowMinutes={params.minutes}
      />}
    </ResourceDetail>
  );
}

function IndexDetailView({
  d,
  targetId,
  database,
  schema_name,
  relation,
  index_name,
  seriesQ,
  pointsWas,
  window,
  windowMinutes,
}: {
  d: IndexDetailOut;
  targetId: string;
  database: string;
  schema_name: string;
  relation: string;
  index_name: string;
  seriesQ: { data: { points: IndexUsagePoint[] } | undefined; isLoading: boolean };
  pointsWas: IndexUsagePoint[] | undefined;
  window: string;
  windowMinutes: number;
}) {
  const { t } = useTranslation();
  const usageWindow = fmtDuration(d.usage_window_minutes * 60);
  const trends = useMemo(() => ({
    size: trend(seriesQ.data?.points, (p) => p.size_bytes),
    scans: trend(seriesQ.data?.points, (p) => p.idx_scan),
    read: trend(seriesQ.data?.points, (p) => p.idx_tup_read),
    fetched: trend(seriesQ.data?.points, (p) => p.idx_tup_fetch),
  }), [seriesQ.data]);
  const isUnused =
    d.usage_window_minutes >= 7 * 24 * 60 &&
    d.has_usage_history && d.idx_scan_7d === 0 && !d.is_primary && !d.is_unique && d.is_valid;

  const tableLink = `/t/${targetId}/tables/${encodeURIComponent(database)}/${encodeURIComponent(
    schema_name,
  )}/${encodeURIComponent(relation)}`;

  return (
    <PageAnnotations tier="full" compact kinds={databaseEvents} scopes={["server-settings", annotationScope("index", database, schema_name, relation, index_name), annotationScope("maintenance", database, schema_name, relation)]}>
      <PageHeader
        title={
          <span>
            <span className="text-secondary fw-normal">
              {database}.{schema_name}.{relation} ·{' '}
            </span>
            <code>{index_name}</code>
          </span>
        }
        actions={
          <div className="d-flex align-items-center gap-2 flex-wrap">
            <Link
              to={`/t/${targetId}/indexes`}
              className="btn btn-sm btn-outline-secondary d-inline-flex align-items-center gap-1"
            >
              <ArrowLeft size={14} /> {t('indexDetail.labels.indexes')}
            </Link>
          </div>
        }
      />

      <div className="d-flex align-items-center gap-2 mb-3 flex-wrap">
        {d.is_primary ? (
          <StatusBadge tone="secondary">{t('indexDetail.labels.pk')}</StatusBadge>
        ) : null}
        {d.is_unique && !d.is_primary ? (
          <StatusBadge tone="secondary">{t('indexDetail.labels.unq')}</StatusBadge>
        ) : null}
        {!d.is_valid ? (
          <StatusBadge tone="danger">{t('indexDetail.labels.invalid')}</StatusBadge>
        ) : null}
        {isUnused ? (
          <StatusBadge tone="warning">{t('indexDetail.labels.unused')}</StatusBadge>
        ) : null}
        <span className="text-secondary small ms-2">{d.method}</span>
        {d.parent_exists && (
          <Link to={tableLink} className="ms-auto small">
            {t('indexDetail.labels.parentTable')}
          </Link>
        )}
      </div>

      <div className="pg-metric-grid mb-3">
        <MetricCard
          label={t('indexDetail.cards.size')} help={t('indexDetail.help.size')}
          value={fmtBytes(d.size_bytes)}
          hint={d.sampled_at ? fmtRelative(d.sampled_at) : undefined}
          sparkline={trends.size}
        />
        <MetricCard label={t('indexDetail.cards.scans', { window: usageWindow })} help={t('indexDetail.help.scans')} value={fmtCompact(d.idx_scan_7d)} sparkline={trends.scans} />
        <MetricCard
          label={t('indexDetail.cards.tuplesRead', { window: usageWindow })} help={t('indexDetail.help.tuplesRead')}
          value={fmtCompact(d.idx_tup_read_7d)}
          sparkline={trends.read}
        />
        <MetricCard
          label={t('indexDetail.cards.tuplesFetched', { window: usageWindow })} help={t('indexDetail.help.tuplesFetched')}
          value={fmtCompact(d.idx_tup_fetch_7d)}
          sparkline={trends.fetched}
        />
      </div>

      <div className="mb-3">
        <DetailCard title={t('indexDetail.cards.definition')}>
          <pre className="mb-0 small" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            <code>{d.definition ? <HighlightedSql text={d.definition} /> : '-'}</code>
          </pre>
          {d.columns.length > 0 ? (
            <div className="d-flex flex-wrap align-items-center gap-2 mt-3">
              {d.columns.map((c) => (
                <Link
                  key={c}
                  to={`${tableLink}#columns`}
                  className="pg-table-chip d-inline-flex align-items-center gap-2 border px-2 py-1 text-decoration-none"
                >
                  <code className="small">{c}</code>
                </Link>
              ))}
            </div>
          ) : null}
        </DetailCard>
      </div>

      <div className="row g-3 mb-3">
        <div className="col-lg-6">
          <DetailCard title={t('indexDetail.cards.usage', { window })} help={t('indexDetail.help.usage')}>
            <Compared current={seriesQ.data?.points ?? []} previous={pointsWas}>
              {(points) => (
                <IndexUsageChart points={points} windowMinutes={windowMinutes} isLoading={seriesQ.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
        <div className="col-lg-6">
          <DetailCard title={t('indexDetail.cards.sizeWindow', { window })} help={t('indexDetail.help.sizeWindow')}>
            <Compared current={seriesQ.data?.points ?? []} previous={pointsWas}>
              {(points) => (
                <IndexSizeChart points={points} windowMinutes={windowMinutes} isLoading={seriesQ.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
        <div className="col-lg-6">
          <DetailCard title={t('indexDetail.cards.cacheHit', { window })} help={t('indexDetail.help.cacheHit')}>
            <Compared current={seriesQ.data?.points ?? []} previous={pointsWas}>
              {(points) => (
                <IndexCacheChart points={points} windowMinutes={windowMinutes} isLoading={seriesQ.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
      </div>
    </PageAnnotations>
  );
}

function IndexUsageChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: IndexUsagePoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const buckets = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        scans: p.idx_scan,
        tuples: p.idx_tup_read,
      })),
    [points],
  );
  if (buckets.length === 0 && !isLoading) {
    return <EmptyState title={t('indexDetail.empty.noUsage')} />;
  }
  return (
    <TimeSeries
      data={buckets}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtCompact(n)}
      isLoading={isLoading}
      series={[
        { dataKey: 'scans', label: t('indexDetail.series.scans'), colorIndex: 0 },
        { dataKey: 'tuples', label: t('indexDetail.series.tuplesRead'), colorIndex: 3 },
      ]}
    />
  );
}

function IndexCacheChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: IndexUsagePoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const buckets = useMemo(
    () =>
      points.map((p) => {
        const hit = p.idx_blks_hit ?? 0;
        const read = p.idx_blks_read ?? 0;
        const total = hit + read;
        return {
          bucket: new Date(p.bucket).getTime(),
          hit_pct: total === 0 ? null : Math.round((hit / total) * 1000) / 10,
        };
      }),
    [points],
  );
  const hasAny = buckets.some((b) => b.hit_pct !== null);
  if (!hasAny && !isLoading) {
    return <EmptyState title={t('indexDetail.empty.noBlockIo')} />;
  }
  return (
    <TimeSeries
      data={buckets}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => `${n}%`}
      isLoading={isLoading}
      series={[{ dataKey: 'hit_pct', label: t('indexDetail.series.cacheHit'), colorIndex: 3 }]}
    />
  );
}

function IndexSizeChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: IndexUsagePoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const buckets = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        size: p.size_bytes,
      })),
    [points],
  );
  const hasSize = buckets.some((b) => b.size !== null && b.size !== undefined);
  if (!hasSize && !isLoading) {
    return <EmptyState title={t('indexDetail.empty.noSize')} />;
  }
  return (
    <TimeSeries
      data={buckets}
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={(n) => fmtBytes(n)}
      isLoading={isLoading}
      series={[{ dataKey: 'size', label: t('indexDetail.series.size'), colorIndex: 2 }]}
    />
  );
}
