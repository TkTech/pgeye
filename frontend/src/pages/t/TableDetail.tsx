import { annotationScope, databaseEvents } from '@/components/charts/annotationScopes';
import { PageAnnotations } from '@/components/charts/PageAnnotations';
import { useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';
import { ArrowLeft } from 'lucide-react';

import {
  useTableDetail,
  useTableOps,
  useTableSizeSeries,
} from '@/lib/generated/collection/collection';
import type {
  HypertableDetailBlock,
  TableColumn,
  TableDetailOut,
  TableIndexDef,
  TableOpsPoint,
  TablePartitionChild,
  TableSizeSeriesPoint,
} from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { CardStack } from '@/components/common/CardStack';
import { DetailCard } from '@/components/common/DetailCard';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DefinitionTable } from '@/components/common/DefinitionTable';
import { EmptyState } from '@/components/common/EmptyState';
import { FilterChip } from '@/components/common/FilterChip';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { ResourceDetail } from '@/components/common/ResourceDetail';
import { StatusBadge } from '@/components/common/StatusBadge';
import { MetricCard } from '@/components/charts/MetricCard';
import { Treemap, type TreemapNode } from '@/components/charts/Treemap';
import { Compared } from '@/components/charts/Compared';
import { trend } from '@/components/charts/trend';
import { TimeSeries } from '@/components/charts/TimeSeries';
import { RelatedQueriesCard } from './tabledetail/RelatedQueriesCard';
import { VacuumRunsTable } from './VacuumRunsTable';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtPct, fmtRelative } from '@/lib/format';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { useSorted } from '@/lib/sort';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';

export default function TableDetailPage() {
  const { t } = useTranslation();
  const {
    targetId = '',
    database = '',
    schema_name = '',
    relation = '',
  } = useParams<{ targetId: string; database: string; schema_name: string; relation: string }>();
  const { params, window: rangeLabel, compareParams, compareQuery, compareUntil } = useTimeRange('full');

  const asOf = useAsOf();
  const detailQ = useTableDetail<TableDetailOut>(
    targetId,
    database,
    schema_name,
    relation,
    asOf,
    { query: { refetchInterval: pollEvery(asOf, REFETCH.MEDIUM) } },
  );
  const opsQ = useTableOps(
    targetId,
    database,
    schema_name,
    relation,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const opsWas = useTableOps(targetId, database, schema_name, relation, compareParams, { query: compareQuery }).data;

  return (
    <ResourceDetail
      query={detailQ}
      fallbackTitle={`${database}.${schema_name}.${relation}`}
      notFoundLabel={t('targets.notFound')}
      loadFailedLabel={t('common.loadFailed')}
    >
      {(d) => <TableDetailView
        d={d}
        targetId={targetId}
        database={database}
        schema_name={schema_name}
        relation={relation}
        opsPoints={opsQ.data?.points ?? []}
        opsWas={opsWas?.points}
        opsLoading={opsQ.isLoading}
        window={rangeLabel}
        params={params}
        compareParams={compareParams}
        compareUntil={compareUntil}
      />}
    </ResourceDetail>
  );
}

function TableDetailView({
  d,
  targetId,
  database,
  schema_name,
  relation,
  opsPoints,
  opsWas,
  opsLoading,
  window,
  params,
  compareParams,
  compareUntil,
}: {
  d: TableDetailOut;
  targetId: string;
  database: string;
  schema_name: string;
  relation: string;
  opsPoints: TableOpsPoint[];
  opsWas: TableOpsPoint[] | undefined;
  opsLoading: boolean;
  window: string;
  params: WindowParams;
  compareParams: WindowParams;
  compareUntil: string | undefined;
}) {
  const { t } = useTranslation();
  const windowMinutes = params.minutes;
  const sizeSeries = useTableSizeSeries(targetId, database, schema_name, relation, params).data;
  const sizeTrend = useMemo(() => trend(sizeSeries?.points, (p) => p.total_bytes), [sizeSeries]);
  const { hash } = useLocation();

  // Deep links (e.g. /statistics sending you to #columns) land here only
  // after the detail query resolves, so the browser's own anchor handling
  // has already run against a page that didn't have the card yet.
  useEffect(() => {
    if (!hash) return;
    const el = document.getElementById(hash.slice(1));
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [hash]);

  return (
    <PageAnnotations tier="full" compact kinds={databaseEvents} scopes={["server-settings", annotationScope("table", database, schema_name, relation)]}>
      <PageHeader
        title={
          <span>
            <span className="text-secondary fw-normal">{d.database}.{d.schema_name}.</span>
            {d.relation}
          </span>
        }
        actions={
          <div className="d-flex align-items-center gap-2 flex-wrap">
            <Link to={`/t/${targetId}/tables`} className="btn btn-sm btn-outline-secondary d-inline-flex align-items-center gap-1">
              <ArrowLeft size={14} aria-hidden="true" /> {t('tableDetail.labels.backToTables')}
            </Link>
          </div>
        }
      />

      <CardStack>
        {(d.is_hypertable || d.is_partitioned) && d.partitions.length > 0 ? (
          <div className="alert alert-info py-2 px-3 small">
            <strong>
              {d.is_hypertable
                ? t('tableDetail.labels.hypertableBadge')
                : t('tableDetail.labels.partitionedParentBadge')}
            </strong>{' '}
            {d.is_hypertable
              ? t('tableDetail.labels.aggregatedChunks', { count: d.partitions.length })
              : t('tableDetail.labels.aggregatedPartitions', { count: d.partitions.length })}
          </div>
        ) : null}

        <div className="pg-metric-grid">
          <MetricCard label={t('tableDetail.labels.totalSize')} help={t('tableDetail.help.totalSize')} value={fmtBytes(d.total_bytes)} sparkline={sizeTrend} hint={d.size_sampled_at ? fmtRelative(d.size_sampled_at) : undefined} />
          <MetricCard
            label={t('tableDetail.labels.heapToastIndexes')} help={t('tableDetail.help.heapToastIndexes')}
            value={`${fmtBytes(d.heap_bytes)} · ${fmtBytes(d.toast_bytes)} · ${fmtBytes(d.indexes_bytes)}`}
          />
          <MetricCard
            label={t('tableDetail.labels.tuplesLiveDead')} help={t('tableDetail.help.tuplesLiveDead')}
            value={`${fmtCompact(d.n_live_tup)} · ${fmtCompact(d.n_dead_tup)}`}
            hint={d.dead_ratio !== null ? t('tableDetail.labels.deadHint', { pct: fmtPct(d.dead_ratio) }) : undefined}
          />
          <MetricCard
            label={t('tableDetail.labels.lastVacuum')} help={t('tableDetail.help.lastVacuum')}
            value={fmtRelative(d.last_autovacuum ?? d.last_vacuum)}
            hint={d.last_analyze ? t('tableDetail.labels.analyzeHint', { when: fmtRelative(d.last_analyze) }) : undefined}
          />
        </div>

        {d.is_hypertable && d.hypertable ? <HypertableCard ht={d.hypertable} /> : null}

        <StorageCard detail={d} />
        <Compared current={params} previous={compareParams}>
          {(range) => (
            <StorageGrowthCard
              targetId={targetId}
              database={database}
              schemaName={schema_name}
              relation={relation}
              window={window}
              params={range}
            />
          )}
        </Compared>

        <TableOpsCharts
          data={opsPoints}
          dataWas={opsWas}
          window={window}
          windowMinutes={windowMinutes}
          isLoading={opsLoading}
        />

        <div className="row g-3">
          <div className="col-12">
            <ColumnsCard detail={d} />
          </div>
        </div>

        <div className="row g-3">
          <div className="col-12">
            <IndexesCard detail={d} />
          </div>
        </div>

        <VacuumAnalyzerCard detail={d} />

        <VacuumRunsTable
          targetId={targetId}
          range={params}
          scope={{ database, schema_name, relation }}
        />

        {d.is_partitioned || d.is_hypertable || d.partition_parent ? (
          <PartitioningCard detail={d} targetId={targetId} />
        ) : null}

        <RelatedQueriesCard
          targetId={targetId}
          database={database}
          schemaName={schema_name}
          relation={relation}
          range={params}
          compareUntil={compareUntil}
        />
        {d.table_comment && <p className="text-secondary mb-0">{d.table_comment}</p>}
      </CardStack>
    </PageAnnotations>
  );
}

function CacheHitCell({ label, hit, read }: { label: string; hit: number; read: number }) {
  const { t } = useTranslation();
  const total = hit + read;
  if (total === 0) {
    return (
      <span className="text-secondary small">
        {label}: <span>{t('tableDetail.labels.noReads')}</span>
      </span>
    );
  }
  const ratio = hit / total;
  const warn = ratio < 0.95;
  return (
    <span
      className={warn ? 'text-warning' : undefined}
      title={warn
        ? t('tableDetail.labels.cacheHitTitleLow', { hit: fmtCompact(hit), read: fmtCompact(read) })
        : t('tableDetail.labels.cacheHitTitle', { hit: fmtCompact(hit), read: fmtCompact(read) })}
    >
      <span className="text-secondary small">{label}:</span> {fmtPct(ratio)}
      {warn ? <span className="visually-hidden"> {t('tableDetail.labels.lowCacheHit')}</span> : null}
    </span>
  );
}


function HotUpdateCell({ updates, hot }: { updates: number; hot: number }) {
  const { t } = useTranslation();
  if (updates === 0) {
    return <span className="text-secondary">{t('tableDetail.labels.noUpdates24h')}</span>;
  }
  const ratio = hot / updates;
  return (
    <>
      {fmtPct(ratio)}{' '}
      <span className="text-secondary small">
        {t('tableDetail.labels.hotUpdatesOf', { hot: fmtCompact(hot), updates: fmtCompact(updates) })}
      </span>
      {ratio < 0.5 && updates > 100 ? (
        <span className="ms-2" title={t('tableDetail.labels.lowHotTitle')}>
          <StatusBadge tone="warning">{t('tableDetail.labels.lowHot')}</StatusBadge>
        </span>
      ) : null}
    </>
  );
}

function VacuumAnalyzerCard({ detail }: { detail: TableDetailOut }) {
  const { t } = useTranslation();
  const effVacuumThreshold = detail.effective_vacuum_threshold;
  const effAnalyzeThreshold = detail.effective_analyze_threshold;
  const xidAgeHigh = detail.frozen_xid_age > 1_000_000_000;
  const orDefault = (v: number | null) =>
    v ?? <span className="text-secondary">{t('tableDetail.labels.default')}</span>;
  return (
    <DetailCard
      title={detail.in_progress
        ? t('tableDetail.cards.vacuumAnalyzerRunning')
        : t('tableDetail.cards.vacuumAnalyzer')}
    >
      <div className="row g-3">
        <div className="col-md-6">
          <DefinitionTable
            caption={t('tableDetail.captions.autovacuumStatus')}
            rows={[
              {
                id: 'autovacuum',
                term: t('tableDetail.labels.autovacuum'),
                value: detail.autovacuum_enabled ? (
                  t('tableDetail.labels.enabled')
                ) : (
                  <span className="text-warning">{t('tableDetail.labels.disabledPerTable')}</span>
                ),
              },
              {
                id: 'deadTuples',
                term: t('tableDetail.labels.deadTuples'),
                value: (
                  <>
                    {fmtCompact(detail.n_dead_tup)} /{' '}
                    <span className="text-secondary">
                      {t('tableDetail.labels.thresholdApprox', { value: fmtCompact(effVacuumThreshold) })}
                    </span>
                    {detail.vacuum_due ? (
                      <StatusBadge tone="warning" className="ms-2">
                        {t('tableDetail.labels.vacuumDue')}
                      </StatusBadge>
                    ) : null}
                  </>
                ),
              },
              {
                id: 'modSinceAnalyze',
                term: t('tableDetail.labels.modifiedSinceAnalyze'),
                value: (
                  <>
                    {fmtCompact(detail.n_mod_since_analyze)} /{' '}
                    <span className="text-secondary">
                      {t('tableDetail.labels.thresholdApprox', { value: fmtCompact(effAnalyzeThreshold) })}
                    </span>
                    {detail.analyze_due ? (
                      <StatusBadge tone="warning" className="ms-2">
                        {t('tableDetail.labels.analyzeDue')}
                      </StatusBadge>
                    ) : null}
                  </>
                ),
              },
              {
                id: 'xidAge',
                term: t('tableDetail.labels.xidAge'),
                value: (
                  <span
                    className={xidAgeHigh ? 'text-danger' : undefined}
                    title={xidAgeHigh ? t('tableDetail.labels.xidAgeHigh') : undefined}
                  >
                    {fmtCompact(detail.frozen_xid_age)}
                    {xidAgeHigh ? (
                      <span className="visually-hidden"> {t('tableDetail.labels.xidAgeHigh')}</span>
                    ) : null}
                  </span>
                ),
              },
              {
                id: 'hotUpdateRatio',
                term: t('tableDetail.labels.hotUpdateRatio'),
                value: (
                  <HotUpdateCell
                    updates={detail.upd_24h ?? 0}
                    hot={detail.hot_upd_24h ?? 0}
                  />
                ),
              },
              {
                id: 'cacheHitRatio',
                term: t('tableDetail.labels.cacheHitRatio'),
                value: (
                  <>
                    <CacheHitCell
                      label={t('tableDetail.labels.heapShort')}
                      hit={detail.heap_hit_24h ?? 0}
                      read={detail.heap_read_24h ?? 0}
                    />
                    {(detail.idx_hit_24h ?? 0) + (detail.idx_read_24h ?? 0) > 0 ? (
                      <>
                        {' · '}
                        <CacheHitCell
                          label={t('tableDetail.labels.idxShort')}
                          hit={detail.idx_hit_24h ?? 0}
                          read={detail.idx_read_24h ?? 0}
                        />
                      </>
                    ) : null}
                  </>
                ),
              },
            ]}
          />
        </div>
        <div className="col-md-6">
          <DefinitionTable
            caption={t('tableDetail.captions.autovacuumOverrides')}
            rows={[
              {
                id: 'vacuumThreshold',
                term: t('tableDetail.labels.vacuumThresholdOverride'),
                value: orDefault(detail.autovacuum_vacuum_threshold),
              },
              {
                id: 'vacuumScaleFactor',
                term: t('tableDetail.labels.vacuumScaleFactorOverride'),
                value: orDefault(detail.autovacuum_vacuum_scale_factor),
              },
              {
                id: 'analyzeThreshold',
                term: t('tableDetail.labels.analyzeThresholdOverride'),
                value: orDefault(detail.autovacuum_analyze_threshold),
              },
              {
                id: 'analyzeScaleFactor',
                term: t('tableDetail.labels.analyzeScaleFactorOverride'),
                value: orDefault(detail.autovacuum_analyze_scale_factor),
              },
              {
                id: 'freezeMaxAge',
                term: t('tableDetail.labels.freezeMaxAgeOverride'),
                value: orDefault(detail.autovacuum_freeze_max_age),
              },
            ]}
          />
        </div>
      </div>
    </DetailCard>
  );
}


function StorageGrowthCard({
  targetId,
  database,
  schemaName,
  relation,
  window,
  params,
}: {
  targetId: string;
  database: string;
  schemaName: string;
  relation: string;
  window: string;
  params: WindowParams;
}) {
  const { t } = useTranslation();
  const seriesQ = useTableSizeSeries(
    targetId,
    database,
    schemaName,
    relation,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const chartData = useMemo(
    () =>
      (seriesQ.data?.points ?? []).map((p: TableSizeSeriesPoint) => ({
        bucket: new Date(p.bucket).getTime(),
        total: p.total_bytes,
        heap: p.heap_bytes,
        toast: p.toast_bytes,
        indexes: p.indexes_bytes,
      })),
    [seriesQ.data],
  );
  if (chartData.length === 0 && !seriesQ.isLoading) return null;
  return (
    <DetailCard title={t('tableDetail.cards.storageGrowth', { window })} help={t('tableDetail.help.storageGrowth')}>
      <TimeSeries
        data={chartData}
        stacked
        totalKey="total"
        xKey="bucket"
        height={220}
        xFormatter={(v) => fmtAxisTime(v, params.minutes)}
        yFormatter={fmtBytes}
        tooltipFormatter={(n) => fmtBytes(n)}
        isLoading={seriesQ.isLoading}
        series={[
          { dataKey: 'heap', label: t('tableDetail.series.heap'), colorIndex: 0 },
          { dataKey: 'toast', label: t('tableDetail.series.toast'), colorIndex: 3 },
          { dataKey: 'indexes', label: t('tableDetail.series.indexes'), colorIndex: 2 },
        ]}
      />
    </DetailCard>
  );
}

function HypertableCard({ ht }: { ht: HypertableDetailBlock }) {
  const { t } = useTranslation();
  const compressedPct = ht.num_chunks > 0
    ? (ht.num_compressed_chunks / ht.num_chunks) * 100
    : 0;
  return (
    <DetailCard title={t('tableDetail.cards.hypertable')} help={t('tableDetail.help.hypertable')}>
      <div className="row g-3">
        <div className="col-md-3">
          <div className="text-secondary small">{t('tableDetail.labels.chunks')}</div>
          <div className="fs-5 fw-medium">{ht.num_chunks.toLocaleString()}</div>
          {ht.num_dimensions > 1 ? (
            <div className="text-secondary small">
              {t('tableDetail.labels.dimensions', { count: ht.num_dimensions })}
            </div>
          ) : null}
        </div>
        <div className="col-md-3">
          <div className="text-secondary small">{t('tableDetail.labels.compression')}</div>
          <div className="fs-5 fw-medium">
            {ht.compression_enabled
              ? `${ht.num_compressed_chunks.toLocaleString()} / ${ht.num_chunks.toLocaleString()}`
              : t('tableDetail.labels.disabled')}
          </div>
          {ht.compression_enabled && ht.num_chunks > 0 ? (
            <div className="text-secondary small">
              {t('tableDetail.labels.chunksCompressed', { pct: compressedPct.toFixed(0) })}
            </div>
          ) : null}
        </div>
        <div className="col-md-3">
          <div className="text-secondary small">{t('tableDetail.labels.prePostCompression')}</div>
          <div className="fs-5 fw-medium">
            {ht.compression_enabled && ht.before_compression_total_bytes > 0
              ? `${fmtBytes(ht.before_compression_total_bytes)} → ${fmtBytes(ht.after_compression_total_bytes)}`
              : '-'}
          </div>
        </div>
        <div className="col-md-3">
          <div className="text-secondary small">{t('tableDetail.labels.compressionRatio')}</div>
          <div className="fs-5 fw-medium">
            {ht.compression_ratio ? `${ht.compression_ratio.toFixed(2)}×` : '-'}
          </div>
          {ht.compression_ratio ? (
            <div className="text-secondary small">
              {t('tableDetail.labels.saves', {
                bytes: fmtBytes(ht.before_compression_total_bytes - ht.after_compression_total_bytes),
              })}
            </div>
          ) : null}
        </div>
      </div>
    </DetailCard>
  );
}

function StorageCard({ detail }: { detail: TableDetailOut }) {
  const { t } = useTranslation();
  const nodes: TreemapNode[] = useMemo(() => {
    const parts: TreemapNode[] = [];
    if ((detail.heap_bytes ?? 0) > 0) {
      parts.push({ name: t('tableDetail.series.heap'), size: detail.heap_bytes!, detail: fmtBytes(detail.heap_bytes) });
    }
    if ((detail.toast_bytes ?? 0) > 0) {
      parts.push({ name: t('tableDetail.series.toast'), size: detail.toast_bytes!, detail: fmtBytes(detail.toast_bytes) });
    }
    for (const ix of detail.indexes) {
      if ((ix.size_bytes ?? 0) > 0) {
        parts.push({ name: ix.index_name, size: ix.size_bytes!, detail: fmtBytes(ix.size_bytes) });
      }
    }
    return parts;
  }, [detail, t]);

  if (nodes.length === 0) return null;
  return (
    <DetailCard
      title={t('tableDetail.cards.storageBreakdown')}
      help={t('tableDetail.help.storageBreakdown')}
      bodyClassName="card-img-bottom overflow-hidden"
    >
      <Treemap data={nodes} height={260} />
    </DetailCard>
  );
}

const COLUMN_SORTS: Record<string, (c: TableColumn) => unknown> = {
  ordinal: (c) => c.ordinal,
  name: (c) => c.name,
  data_type: (c) => c.data_type,
  nullable: (c) => (c.nullable ? 1 : 0),
  null_frac: (c) => c.null_frac ?? -1,
  distinct: (c) => c.selectivity ?? -1,
  correlation: (c) => Math.abs(c.correlation ?? -1),
};

function ColumnsCard({ detail }: { detail: TableDetailOut }) {
  const { t } = useTranslation();
  const raw = detail.columns;
  const [sort, setSort] = useState<SortState | undefined>({ id: 'ordinal', dir: 'asc' });
  const [search, setSearch] = useState('');

  const filtered = useMemo<TableColumn[]>(() => {
    if (!search) return raw;
    const needle = search.toLowerCase();
    return raw.filter((c) =>
      c.name.toLowerCase().includes(needle)
      || c.data_type.toLowerCase().includes(needle)
      || (c.default_expr || '').toLowerCase().includes(needle),
    );
  }, [raw, search]);
  const rows = useSorted(filtered, sort, COLUMN_SORTS);

  const columns: Column<TableColumn>[] = [
    { id: 'ordinal', header: '#', sortable: true, numeric: true, width: 56,
      cell: (c) => <span className="text-secondary small">{c.ordinal}</span> },
    { id: 'name', header: t('tableDetail.cols.name'), sortable: true,
      cell: (c) => (
        <span>
          <code className="small">{c.name}</code>
          {c.is_index_leading || c.is_indexed ? (
            <span className="ms-1" title={(c.indexes ?? []).join(', ')}>
              <StatusBadge tone={c.is_index_leading ? 'primary' : 'secondary'}>
                {c.is_index_leading
                  ? t('tableDetail.labels.leadsBadge')
                  : t('tableDetail.labels.idxBadge')}
              </StatusBadge>
            </span>
          ) : null}
        </span>
      ) },
    { id: 'data_type', header: t('tableDetail.cols.type'), sortable: true,
      cell: (c) => <span className="small">{c.data_type}</span> },
    { id: 'nullable', header: t('tableDetail.cols.null'), sortable: true, width: 72,
      cell: (c) => <span className="small text-secondary">{c.nullable ? t('tableDetail.labels.yes') : t('tableDetail.labels.no')}</span> },
    { id: 'null_frac', header: t('tableDetail.cols.nullPct'), sortable: true, numeric: true, width: 90,
      cell: (c) => c.null_frac == null
        ? <span className="text-secondary small">-</span>
        : <span className="small">{fmtPct(c.null_frac)}</span> },
    { id: 'distinct', header: t('tableDetail.cols.distinct'), sortable: true, numeric: true, width: 120,
      cell: (c) => {
        if (c.distinct_estimate == null) {
          return <span className="text-secondary small">{t('tableDetail.labels.notAnalyzed')}</span>;
        }
        return (
          <span className="small">
            {fmtCompact(Math.round(c.distinct_estimate))}
            {c.selectivity != null ? (
              <span className="text-secondary"> ({fmtPct(c.selectivity)})</span>
            ) : null}
          </span>
        );
      } },
    { id: 'correlation', header: t('tableDetail.cols.corr'), sortable: true, numeric: true, width: 80,
      cell: (c) => c.correlation == null
        ? <span className="text-secondary small">-</span>
        : <span className="small" title={t('tableDetail.labels.correlationTitle')}>
            {c.correlation.toFixed(2)}
          </span> },
    { id: 'default', header: t('tableDetail.cols.default'),
      cell: (c) => c.default_expr
        ? <code className="small">{c.default_expr}</code>
        : <span className="text-secondary small">-</span> },
  ];

  if (raw.length === 0) {
    return (
      <DetailCard title={t('tableDetail.cards.columns')} id="columns">
        <EmptyState title={t('tableDetail.empty.noSchemaSnapshot')} />
      </DetailCard>
    );
  }
  return (
    <DetailCard
      id="columns"
      title={t('tableDetail.cards.columnsCount', { count: raw.length })} help={t('tableDetail.help.columns')}
      bodyClassName="p-0"
      actions={
        detail.stats_sampled_at ? (
          <span className="text-secondary small">
            {detail.stats_via_helper
              ? t('tableDetail.labels.statsSampled', { when: fmtRelative(detail.stats_sampled_at) })
              : t('tableDetail.labels.statsSampledPartial', { when: fmtRelative(detail.stats_sampled_at) })}
          </span>
        ) : (
          <span className="text-secondary small">{t('tableDetail.labels.noColumnStats')}</span>
        )
      }
    >
      <DataTable<TableColumn>
        rows={rows}
        columns={columns}
        rowKey={(c) => String(c.ordinal)}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('tableDetail.labels.searchColumns')}
        caption={t('tableDetail.captions.columns')}
      />
    </DetailCard>
  );
}

const INDEX_SORTS: Record<string, (ix: TableIndexDef) => unknown> = {
  index_name: (ix) => ix.index_name,
  size_bytes: (ix) => ix.size_bytes,
  method: (ix) => ix.method,
  idx_scan_recent: (ix) => ix.idx_scan_recent ?? 0,
};

function IndexesCard({ detail }: { detail: TableDetailOut }) {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const raw = detail.indexes;

  const redundantSet = useMemo(() => {
    const set = new Set<string>();
    for (const a of raw) {
      if (a.is_primary || a.is_unique) continue;
      for (const b of raw) {
        if (a.index_name === b.index_name) continue;
        if (a.columns.length === 0 || a.columns.length >= b.columns.length) continue;
        if (a.columns.every((c, i) => c === b.columns[i])) {
          set.add(a.index_name);
          break;
        }
      }
    }
    return set;
  }, [raw]);

  const isUnused = (ix: TableIndexDef) =>
    ix.idx_scan_recent === 0 && !ix.is_primary && !ix.is_unique && ix.is_valid;

  const [sort, setSort] = useState<SortState | undefined>({ id: 'size_bytes', dir: 'desc' });
  const [search, setSearch] = useState('');
  const [filterUnused, setFilterUnused] = useState(false);
  const [filterRedundant, setFilterRedundant] = useState(false);
  const [filterInvalid, setFilterInvalid] = useState(false);

  const filtered = useMemo<TableIndexDef[]>(() => {
    let r = raw;
    if (search) {
      const needle = search.toLowerCase();
      r = r.filter((ix) =>
        ix.index_name.toLowerCase().includes(needle)
        || ix.definition.toLowerCase().includes(needle)
        || ix.columns.some((c) => c.toLowerCase().includes(needle)),
      );
    }
    if (filterUnused) r = r.filter(isUnused);
    if (filterRedundant) r = r.filter((ix) => redundantSet.has(ix.index_name));
    if (filterInvalid) r = r.filter((ix) => !ix.is_valid);
    return r;
  }, [raw, search, filterUnused, filterRedundant, filterInvalid, redundantSet]);
  const rows = useSorted(filtered, sort, INDEX_SORTS);

  const columns: Column<TableIndexDef>[] = [
    {
      id: 'index_name',
      header: t('tableDetail.cols.index'),
      sortable: true,
      cell: (ix) => (
        <div className="d-flex align-items-baseline gap-2 flex-wrap">
          <Link
            to={`/t/${targetId}/indexes/${encodeURIComponent(detail.database)}/${encodeURIComponent(
              detail.schema_name,
            )}/${encodeURIComponent(detail.relation)}/${encodeURIComponent(ix.index_name)}`}
            className="small fw-medium text-decoration-none"
          >
            <code>{ix.index_name}</code>
          </Link>
          {ix.is_primary ? (
            <StatusBadge tone="secondary">{t('tableDetail.labels.pk')}</StatusBadge>
          ) : null}
          {ix.is_unique && !ix.is_primary ? (
            <StatusBadge tone="secondary">{t('tableDetail.labels.unq')}</StatusBadge>
          ) : null}
          {!ix.is_valid ? (
            <StatusBadge tone="danger">{t('tableDetail.labels.invalid')}</StatusBadge>
          ) : null}
          {isUnused(ix) ? (
            <StatusBadge tone="warning">{t('tableDetail.labels.unused')}</StatusBadge>
          ) : null}
          {redundantSet.has(ix.index_name) ? (
            <StatusBadge tone="warning">{t('tableDetail.labels.redundant')}</StatusBadge>
          ) : null}
        </div>
      ),
    },
    {
      id: 'method',
      header: t('tableDetail.cols.method'),
      sortable: true,
      width: 90,
      cell: (ix) => <span className="small text-secondary">{ix.method}</span>,
    },
    {
      id: 'size_bytes',
      header: t('tableDetail.cols.size'),
      sortable: true,
      numeric: true,
      width: 100,
      cell: (ix) => <span className="small">{fmtBytes(ix.size_bytes)}</span>,
    },
    {
      id: 'idx_scan_recent',
      header: t('tableDetail.cols.scans7d'),
      sortable: true,
      numeric: true,
      width: 110,
      cell: (ix) => <span className="small">{fmtCompact(ix.idx_scan_recent ?? 0)}</span>,
    },
    {
      id: 'definition',
      header: t('tableDetail.cols.definition'),
      hiddenByDefault: true,
      cell: (ix) => (
        <code
          className="small text-secondary"
          style={{ wordBreak: 'break-all', whiteSpace: 'normal' }}
        >
          <HighlightedSql text={ix.definition} />
        </code>
      ),
    },
  ];

  const filterChips = (
    <div className="d-flex gap-1 flex-wrap align-items-center">
      <FilterChip pressed={filterUnused} label={t('tableDetail.labels.filterUnused')} onClick={() => setFilterUnused((v) => !v)} />
      <FilterChip pressed={filterRedundant} label={t('tableDetail.labels.filterRedundant')} onClick={() => setFilterRedundant((v) => !v)} />
      <FilterChip pressed={filterInvalid} label={t('tableDetail.labels.filterInvalid')} onClick={() => setFilterInvalid((v) => !v)} />
    </div>
  );

  if (raw.length === 0) {
    return (
      <DetailCard title={t('tableDetail.cards.indexes')}>
        <EmptyState title={t('tableDetail.empty.noIndexes')} />
      </DetailCard>
    );
  }
  return (
    <DetailCard title={t('tableDetail.cards.indexesCount', { count: raw.length })} bodyClassName="p-0">
      <DataTable<TableIndexDef>
        rows={rows}
        columns={columns}
        rowKey={(ix) => ix.index_name}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('tableDetail.labels.searchIndexes')}
        toolbarExtra={filterChips}
        caption={t('tableDetail.captions.indexes')}
      />
    </DetailCard>
  );
}

const PARTITION_SORTS: Record<string, (p: TablePartitionChild) => unknown> = {
  relation: (p) => `${p.schema_name}.${p.relation}`,
  bounds: (p) => p.bounds,
};

function PartitioningCard({ detail, targetId }: { detail: TableDetailOut; targetId: string }) {
  const { t } = useTranslation();
  const parent = detail.partition_parent
    ? {
        schema_name: detail.partition_parent.schema_name,
        relation: detail.partition_parent.relation,
        strategy: detail.partition_parent.strategy,
        key: detail.partition_parent.key,
      }
    : detail.is_partitioned || detail.is_hypertable
      ? {
          schema_name: detail.schema_name,
          relation: detail.relation,
          strategy: detail.partition_strategy,
          key: detail.partition_key,
        }
      : null;
  const currentKey = `${detail.schema_name}.${detail.relation}`;
  const link = (schema_name: string, relation: string) =>
    `/t/${targetId}/tables/${encodeURIComponent(detail.database)}/${encodeURIComponent(schema_name)}/${encodeURIComponent(relation)}`;

  const raw = detail.partitions;
  const [sort, setSort] = useState<SortState | undefined>({ id: 'relation', dir: 'asc' });
  const [search, setSearch] = useState('');

  const filtered = useMemo<TablePartitionChild[]>(() => {
    if (!search) return raw;
    const needle = search.toLowerCase();
    return raw.filter((p) =>
      p.relation.toLowerCase().includes(needle)
      || p.schema_name.toLowerCase().includes(needle)
      || (p.bounds || '').toLowerCase().includes(needle),
    );
  }, [raw, search]);
  const rows = useSorted(filtered, sort, PARTITION_SORTS);

  const columns: Column<TablePartitionChild>[] = [
    {
      id: 'relation',
      header: detail.is_hypertable ? t('tableDetail.cols.chunk') : t('tableDetail.cols.partition'),
      sortable: true,
      cell: (p) => {
        const isCurrent = `${p.schema_name}.${p.relation}` === currentKey;
        return (
          <>
            <Link to={link(p.schema_name, p.relation)} className="text-decoration-none">
              <code className={`small${isCurrent ? ' fw-bold' : ''}`}>
                {p.schema_name}.{p.relation}
              </code>
            </Link>
            {isCurrent ? (
              <StatusBadge tone="primary" className="ms-2">{t('tableDetail.labels.current')}</StatusBadge>
            ) : null}
          </>
        );
      },
    },
    {
      id: 'bounds',
      header: t('tableDetail.cols.bounds'),
      sortable: true,
      cell: (p) => (
        <code
          className="small text-secondary"
          style={{ wordBreak: 'break-all', whiteSpace: 'normal' }}
        >
          {p.bounds || '-'}
        </code>
      ),
    },
  ];

  const title = (
    <span className="d-inline-flex align-items-baseline gap-2 flex-wrap">
      <span>
        {detail.is_hypertable
          ? t('tableDetail.cards.chunksCount', { count: raw.length })
          : t('tableDetail.cards.partitionsCount', { count: raw.length })}
      </span>
      {parent ? (
        <span className="text-secondary fw-normal">
          {parent.strategy ? (
            <Trans
              i18nKey="tableDetail.labels.partitionStrategy"
              values={{ strategy: parent.strategy.toUpperCase(), key: parent.key.join(', ') }}
              components={{ strong: <strong />, code: <code /> }}
            />
          ) : (
            <strong>{t('tableDetail.labels.timescaleHypertable')}</strong>
          )}
          {' · '}
          <Link to={link(parent.schema_name, parent.relation)} className="text-decoration-none">
            <code
              className={parent.schema_name === detail.schema_name
                && parent.relation === detail.relation
                ? 'fw-bold'
                : undefined}
            >
              {parent.schema_name}.{parent.relation}
            </code>
          </Link>
          {' '}<StatusBadge>{t('tableDetail.labels.parent')}</StatusBadge>
        </span>
      ) : null}
    </span>
  );

  return (
    <DetailCard title={title} bodyClassName="p-0">
      <DataTable<TablePartitionChild>
        rows={rows}
        columns={columns}
        rowKey={(p) => `${p.schema_name}.${p.relation}`}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={detail.is_hypertable
          ? t('tableDetail.labels.searchChunks')
          : t('tableDetail.labels.searchChildren')}
        caption={detail.is_hypertable
          ? t('tableDetail.captions.chunks')
          : t('tableDetail.captions.partitions')}
      />
    </DetailCard>
  );
}


const opsRow = (p: TableOpsPoint) => ({ ...p, bucket: new Date(p.bucket).getTime() });

function TableOpsCharts({
  data, dataWas, window, windowMinutes, isLoading,
}: {
  data: TableOpsPoint[];
  dataWas: TableOpsPoint[] | undefined;
  window: string;
  windowMinutes: number;
  isLoading: boolean;
}) {
  const { t } = useTranslation();
  const points = useMemo(() => data.map(opsRow), [data]);
  const pointsWas = useMemo(() => dataWas?.map(opsRow), [dataWas]);
  const charts = [
    {
      title: t('tableDetail.cards.operations', { window }), help: t('tableDetail.help.operations'),
      stacked: true,
      series: [
        { dataKey: 'idx_scan', label: t('tableDetail.series.idxScans'), colorIndex: 0 },
        { dataKey: 'seq_scan', label: t('tableDetail.series.seqScans'), colorIndex: 4 },
      ],
    },
    {
      title: t('tableDetail.cards.writes', { window }), help: t('tableDetail.help.writes'),
      series: [{ dataKey: 'writes', label: t('tableDetail.series.writes'), colorIndex: 2 }],
    },
    {
      title: t('tableDetail.cards.deadTuples', { window }), help: t('tableDetail.help.deadTuples'),
      format: fmtPct,
      series: [{ dataKey: 'dead_ratio', label: t('tableDetail.series.deadPct'), colorIndex: 3 }],
    },
  ];
  return (
    <div className="row g-3">
      {charts.map((chart) => (
        <div key={chart.title} className="col-xl-4">
          <DetailCard title={chart.title} help={chart.help}>
            <Compared current={points} previous={pointsWas}>
              {(rows) => (rows.length === 0 && !isLoading ? (
                <EmptyState title={t('tableDetail.empty.noDataInWindow')} />
              ) : (
                <TimeSeries
                  data={rows}
                  series={chart.series}
                  stacked={chart.stacked}
                  xKey="bucket"
                  height={220}
                  xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
                  yFormatter={chart.format}
                  tooltipFormatter={chart.format}
                  isLoading={isLoading}
                />
              ))}
            </Compared>
          </DetailCard>
        </div>
      ))}
    </div>
  );
}
