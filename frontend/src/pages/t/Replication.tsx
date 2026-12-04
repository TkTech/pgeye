import { useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useQuery } from '@tanstack/react-query';

import {
  archiver,
  archiverSeries,
  replication,
  replicationSeries,
  replicationSlots,
  replicationSlotsSeries,
  useLogicalDecoding,
  usePublications,
  useReplicationSlotsWalStatusChanges,
  useReplicationSyncStateChanges,
} from '@/lib/generated/collection/collection';
import type {
  ArchiverOut,
  ArchiverSeriesPoint,
  LogicalDecodingRow,
  PublicationRow,
  ReplicationOut,
  ReplicationRow,
  ReplicationSeries,
  ReplicationSlotRow,
  ReplicationSlotSeries,
  SyncQuorum,
  SyncStateTransition,
  WalStatusTransition,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DefinitionTable } from '@/components/common/DefinitionTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { StatusBadge } from '@/components/common/StatusBadge';
import { Compared } from '@/components/charts/Compared';
import { TimeSeries, type SeriesDef } from '@/components/charts/TimeSeries';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtMs, fmtPct, fmtRelative } from '@/lib/format';
import { useSorted } from '@/lib/sort';
import { useAsOf, useTimeRange } from '@/contexts/TimeRangeContext';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery } from '@/lib/timeSelection';

export default function ReplicationPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();
  const { params, window, compareParams, compareQuery } = useTimeRange('metrics');
  const windowMinutes = params.minutes;

  const asOf = useAsOf();
  const repl = useQuery({
    queryKey: ['replication', targetId, asOf],
    queryFn: ({ signal }) => replication(targetId, asOf, { signal }),
    refetchInterval: pollEvery(asOf, REFETCH.MEDIUM),
  });
  const slots = useQuery({
    queryKey: ['replication-slots', targetId, asOf],
    queryFn: ({ signal }) => replicationSlots(targetId, asOf, { signal }),
    refetchInterval: pollEvery(asOf, REFETCH.MEDIUM),
  });
  const slotsSeries = useQuery({
    queryKey: ['replication-slots-series', targetId, params],
    queryFn: ({ signal }) => replicationSlotsSeries(targetId, params, { signal }),
    refetchInterval: pollEvery(params, REFETCH.SLOW),
  });
  const replSeries = useQuery({
    queryKey: ['replication-series', targetId, params],
    queryFn: ({ signal }) => replicationSeries(targetId, params, { signal }),
    refetchInterval: pollEvery(params, REFETCH.SLOW),
  });
  const archSeries = useQuery({
    queryKey: ['archiver-series', targetId, params],
    queryFn: ({ signal }) => archiverSeries(targetId, params, { signal }),
    refetchInterval: pollEvery(params, REFETCH.SLOW),
  });
  const slotsSeriesWas = useQuery({
    queryKey: ['replication-slots-series', targetId, compareParams],
    queryFn: ({ signal }) => replicationSlotsSeries(targetId, compareParams, { signal }),
    ...compareQuery,
  }).data;
  const replSeriesWas = useQuery({
    queryKey: ['replication-series', targetId, compareParams],
    queryFn: ({ signal }) => replicationSeries(targetId, compareParams, { signal }),
    ...compareQuery,
  }).data;
  const archSeriesWas = useQuery({
    queryKey: ['archiver-series', targetId, compareParams],
    queryFn: ({ signal }) => archiverSeries(targetId, compareParams, { signal }),
    ...compareQuery,
  }).data;
  const arch = useQuery({
    queryKey: ['archiver', targetId, asOf],
    queryFn: ({ signal }) => archiver(targetId, asOf, { signal }),
    refetchInterval: pollEvery(asOf, REFETCH.SLOW),
  });
  const syncChangesQ = useReplicationSyncStateChanges(
    targetId,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const walChangesQ = useReplicationSlotsWalStatusChanges(
    targetId,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const decodingQ = useLogicalDecoding(
    targetId,
    params,
    { query: { refetchInterval: pollEvery(params, REFETCH.SLOW) } },
  );
  const pubsQ = usePublications(targetId, {
    query: { refetchInterval: REFETCH.CONFIG },
  });

  return (
    <>
      <PageHeader title={t('replication.title')} />

      <CardStack>
        {repl.data?.sync_quorum && repl.data.sync_quorum.mode !== 'off' ? (
          <QuorumBanner q={repl.data.sync_quorum} />
        ) : repl.data && asOf.until && repl.data.sync_quorum == null ? (
          <p className="text-muted small mb-0">{t('replication.labels.quorumHistoryUnavailable')}</p>
        ) : null}

        <div className="row g-3">
          <div className="col-12">
            <DetailCard title={t('replication.cards.replicas')} help={t('replication.help.replicas')} bodyClassName="p-0">
              <ReplicasView
                data={repl.data}
                isLoading={repl.isLoading}
                isFetching={repl.isFetching}
              />
            </DetailCard>
          </div>
        </div>

        <div>
          <DetailCard title={t('replication.cards.syncStateChanges', { window })} help={t('replication.help.syncStateChanges')} bodyClassName="p-0">
            <SyncStateChangesTable
              items={syncChangesQ.data?.items ?? []}
              isLoading={syncChangesQ.isLoading}
              isError={syncChangesQ.isError}
              isFetching={syncChangesQ.isFetching}
            />
          </DetailCard>
        </div>

        <div>
          <DetailCard title={t('replication.cards.replayLagByReplica', { window })} help={t('replication.help.replayLagByReplica')}>
            <Compared current={replSeries.data?.items ?? []} previous={replSeriesWas?.items}>
              {(replicas) => (
                <ReplicationLagChart replicas={replicas} windowMinutes={windowMinutes} isLoading={replSeries.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>

        <StagedLagSection
          replicas={replSeries.data?.items ?? []}
          replicasWas={replSeriesWas?.items}
          windowMinutes={windowMinutes}
          window={window}
          isLoading={replSeries.isLoading}
        />

        <div>
          <DetailCard title={t('replication.cards.slotWalRetention', { window })} help={t('replication.help.slotWalRetention')}>
            <Compared current={slotsSeries.data?.items ?? []} previous={slotsSeriesWas?.items}>
              {(slots) => (
                <SlotRetentionChart slots={slots} windowMinutes={windowMinutes} isLoading={slotsSeries.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>

        <div>
          <DetailCard title={t('replication.cards.walStatusChanges', { window })} help={t('replication.help.walStatusChanges')} bodyClassName="p-0">
            <WalStatusChangesTable
              items={walChangesQ.data?.items ?? []}
              isLoading={walChangesQ.isLoading}
              isError={walChangesQ.isError}
              isFetching={walChangesQ.isFetching}
            />
          </DetailCard>
        </div>

        <div>
          <DetailCard title={t('replication.cards.logicalDecoding', { window })} help={t('replication.help.logicalDecoding')} bodyClassName="p-0">
            <LogicalDecodingTable
              items={decodingQ.data?.items ?? []}
              isLoading={decodingQ.isLoading}
              isFetching={decodingQ.isFetching}
            />
          </DetailCard>
        </div>

        <div>
          <DetailCard title={t('replication.cards.publications')} bodyClassName="p-0">
            <PublicationsTable
              items={pubsQ.data?.items ?? []}
              isLoading={pubsQ.isLoading}
              isFetching={pubsQ.isFetching}
            />
          </DetailCard>
        </div>

        <div className="row g-3">
          <div className="col-md-6">
            <DetailCard title={t('replication.cards.replicationSlots')} bodyClassName="p-0">
              <ReplicationSlotsTable
                items={slots.data?.items ?? []}
                isLoading={slots.isLoading}
                isFetching={slots.isFetching}
              />
            </DetailCard>
          </div>
          <div className="col-md-6">
            <DetailCard title={t('replication.cards.walArchiver')} help={t('replication.help.walArchiver')}>
              <ArchiverCard data={arch.data} />
            </DetailCard>
          </div>
        </div>

        <div>
          <DetailCard title={t('replication.cards.archiverActivity', { window })} help={t('replication.help.archiverActivity')}>
            <Compared current={archSeries.data?.points ?? []} previous={archSeriesWas?.points}>
              {(points) => (
                <ArchiverSeriesChart points={points} windowMinutes={windowMinutes} isLoading={archSeries.isLoading} />
              )}
            </Compared>
          </DetailCard>
        </div>
      </CardStack>
    </>
  );
}

function describeQuorum(q: SyncQuorum, t: TFunction): string {
  if (q.mode === 'off') return t('replication.labels.quorumOff');
  if (q.mode === 'unparsed') return t('replication.labels.quorumUnparsed', { raw: q.raw });
  const peers = q.is_wildcard ? '*' : q.names.join(', ');
  const word = q.mode === 'any' ? 'ANY' : 'FIRST';
  return t('replication.labels.quorumPolicy', { word, required: q.required, peers });
}

const REPLICA_SORT: Record<string, (r: ReplicationRow) => unknown> = {
  app: (r) => r.application_name,
  state: (r) => r.state,
  sync: (r) => r.sync_state,
  replayLag: (r) => r.replay_lag_bytes,
  lastSample: (r) => new Date(r.sampled_at).getTime(),
};

function ReplicasView({
  data,
  isLoading,
  isFetching,
}: {
  data: ReplicationOut | undefined;
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'replayLag', dir: 'desc' });

  const items = useMemo(() => data?.items ?? [], [data]);
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((r) =>
      [r.application_name, r.state, r.sync_state, r.client_addr, String(r.pid)].some((v) =>
        (v ?? '').toLowerCase().includes(needle),
      ),
    );
  }, [items, search]);
  const rows = useSorted(filtered, sort, REPLICA_SORT);

  const columns: Column<ReplicationRow>[] = useMemo(
    () => [
      {
        id: 'app',
        header: t('replication.cols.app'),
        sortable: true,
        cell: (r) => (
          <>
            {r.application_name || '-'}
            {r.in_quorum ? (
              <StatusBadge tone="secondary" className="ms-2">
                {t('replication.labels.inQuorum')}
              </StatusBadge>
            ) : null}
          </>
        ),
      },
      {
        id: 'state',
        header: t('replication.cols.state'),
        sortable: true,
        cell: (r) => <span className="small">{r.state}</span>,
      },
      {
        id: 'sync',
        header: t('replication.cols.sync'),
        sortable: true,
        cell: (r) => {
          const lagging = r.in_quorum && r.sync_state !== 'sync' && r.sync_state !== 'quorum';
          return (
            <code
              className={`small${lagging ? ' text-warning fw-medium' : ''}`}
              title={lagging ? t('replication.labels.notDeliveringSyncHint') : undefined}
            >
              {r.sync_state}
            </code>
          );
        },
      },
      {
        id: 'replayLag',
        header: t('replication.cols.replayLag'),
        sortable: true,
        numeric: true,
        cell: (r) => (
          <>
            {fmtBytes(r.replay_lag_bytes)}
            {r.replay_lag_ms ? (
              <span className="text-secondary small ms-1">({fmtMs(r.replay_lag_ms)})</span>
            ) : null}
          </>
        ),
      },
      {
        id: 'lastSample',
        header: t('replication.cols.lastSample'),
        sortable: true,
        cell: (r) => <span className="small text-secondary">{fmtRelative(r.sampled_at)}</span>,
      },
    ],
    [t],
  );

  if (!data && !isLoading) return <EmptyState title={t('replication.empty.noData')} />;
  return (
    <DataTable<ReplicationRow>
      rows={rows}
      columns={columns}
      rowKey={(r) => String(r.pid)}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchReplicas')}
      caption={t('replication.cards.replicas')}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noActiveReplicas')} />}
    />
  );
}

const SLOT_SORT: Record<string, (s: ReplicationSlotRow) => unknown> = {
  slot: (s) => s.slot_name,
  type: (s) => s.slot_type,
  status: (s) => s.wal_status,
  walRetained: (s) => s.retained_wal_bytes,
  safeSize: (s) => s.safe_wal_size_bytes,
  restartLsn: (s) => s.restart_lsn,
  confirmedLsn: (s) => s.confirmed_flush_lsn,
};

function ReplicationSlotsTable({
  items,
  isLoading,
  isFetching,
}: {
  items: ReplicationSlotRow[];
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'walRetained', dir: 'desc' });

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((s) =>
      [s.slot_name, s.slot_type, s.database, s.wal_status].some((v) =>
        (v ?? '').toLowerCase().includes(needle),
      ),
    );
  }, [items, search]);
  const rows = useSorted(filtered, sort, SLOT_SORT);

  const columns: Column<ReplicationSlotRow>[] = useMemo(
    () => [
      {
        id: 'slot',
        header: t('replication.cols.slot'),
        sortable: true,
        cell: (s) => (
          <span className="small">
            <code>{s.slot_name}</code>
            {!s.active ? (
              <StatusBadge tone="warning" className="ms-2">
                {t('replication.labels.inactive')}
              </StatusBadge>
            ) : null}
            {s.conflicting ? (
              <span title={t('replication.labels.conflictingHint')}>
                <StatusBadge tone="danger" className="ms-2">
                  {t('replication.labels.conflicting')}
                </StatusBadge>
              </span>
            ) : null}
            {s.failover ? (
              <span title={t('replication.labels.failoverHint')}>
                <StatusBadge tone="success" className="ms-2">
                  {t('replication.labels.failover')}
                </StatusBadge>
              </span>
            ) : null}
          </span>
        ),
      },
      {
        id: 'type',
        header: t('replication.cols.type'),
        sortable: true,
        cell: (s) => (
          <span className="small text-secondary">
            {s.slot_type}
            {s.database ? ` · ${s.database}` : ''}
          </span>
        ),
      },
      {
        id: 'status',
        header: t('replication.cols.status'),
        sortable: true,
        cell: (s) => <code className="small">{s.wal_status || '-'}</code>,
      },
      {
        id: 'walRetained',
        header: t('replication.cols.walRetained'),
        sortable: true,
        numeric: true,
        cell: (s) => {
          const gib = s.retained_wal_bytes / 1024 ** 3;
          const tone =
            s.wal_status === 'lost' || gib > 10
              ? 'text-danger'
              : gib > 1 || !s.active
                ? 'text-warning'
                : undefined;
          const toneHint =
            tone === 'text-danger'
              ? t('replication.labels.walCriticalHint')
              : tone === 'text-warning'
                ? t('replication.labels.walElevatedHint')
                : undefined;
          return (
            <span className={tone} title={toneHint}>
              {fmtBytes(s.retained_wal_bytes)}
            </span>
          );
        },
      },
      {
        id: 'safeSize',
        header: t('replication.cols.safeSize'),
        sortable: true,
        numeric: true,
        cell: (s) =>
          s.safe_wal_size_bytes !== null ? (
            <span
              className={`small${s.safe_wal_size_bytes < 0 ? ' text-danger' : ''}`}
              title={
                s.safe_wal_size_bytes < 0 ? t('replication.labels.safeSizeOverHint') : undefined
              }
            >
              {fmtBytes(s.safe_wal_size_bytes)}
            </span>
          ) : (
            <span className="small text-secondary">-</span>
          ),
      },
      {
        id: 'restartLsn',
        header: t('replication.cols.restartLsn'),
        sortable: true,
        cell: (s) =>
          s.restart_lsn ? (
            <code className="small">{s.restart_lsn}</code>
          ) : (
            <span className="small text-secondary">-</span>
          ),
      },
      {
        id: 'confirmedLsn',
        header: t('replication.cols.confirmedLsn'),
        sortable: true,
        cell: (s) =>
          s.confirmed_flush_lsn ? (
            <code className="small">{s.confirmed_flush_lsn}</code>
          ) : (
            <span className="small text-secondary">-</span>
          ),
      },
    ],
    [t],
  );

  return (
    <DataTable<ReplicationSlotRow>
      rows={rows}
      columns={columns}
      rowKey={(s) => s.slot_name}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchSlots')}
      caption={t('replication.cards.replicationSlots')}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noSlotsReported')} />}
    />
  );
}

function ArchiverCard({ data }: { data: ArchiverOut | undefined }) {
  const { t } = useTranslation();
  if (!data || data.sampled_at === null) {
    return <EmptyState title={t('replication.empty.noArchiverSample')} />;
  }
  return (
    <div>
      <div className="mb-2">
        <StatusBadge tone={data.failing ? 'danger' : 'success'} dot>
          {data.failing
            ? t('replication.labels.archiverFailing')
            : t('replication.labels.archiverHealthy')}
        </StatusBadge>
        {data.failing ? (
          <span className="small text-secondary ms-2">
            {t('replication.labels.archiverFailingHint')}
          </span>
        ) : null}
      </div>
      <DefinitionTable
        caption={t('replication.cards.walArchiver')}
        rows={[
          {
            id: 'archived',
            term: t('replication.labels.archived'),
            value: (
              <>
                {fmtCompact(data.archived_count)}{' '}
                <span className="text-secondary small">
                  {t('replication.labels.lastAt', {
                    when: fmtRelative(data.last_archived_time),
                  })}
                </span>
              </>
            ),
          },
          {
            id: 'failed',
            term: t('replication.labels.failed'),
            value: (
              <>
                {fmtCompact(data.failed_count)}{' '}
                {data.last_failed_time ? (
                  <span className="text-secondary small">
                    {t('replication.labels.lastAt', {
                      when: fmtRelative(data.last_failed_time),
                    })}
                  </span>
                ) : null}
              </>
            ),
          },
          {
            id: 'lastArchivedWal',
            term: t('replication.labels.lastArchivedWal'),
            value: <code className="small">{data.last_archived_wal || '-'}</code>,
          },
        ]}
      />
    </div>
  );
}

function QuorumBanner({ q }: { q: SyncQuorum }) {
  const { t } = useTranslation();
  const summary = describeQuorum(q, t);
  if (!q.applies) {
    return (
      <div className="alert alert-secondary py-2 px-3 mb-3 small d-flex align-items-center gap-2">
        <StatusBadge tone="secondary">{t('replication.labels.quorumNotApplicable')}</StatusBadge>
        <span>
          {t('replication.labels.quorumPolicyPrefix')} <code>{summary}</code> ·{' '}
          {t('replication.labels.quorumStandby')}
        </span>
      </div>
    );
  }
  const cls = q.met ? 'alert-success' : 'alert-danger';
  const tag = q.met ? t('replication.labels.quorumMet') : t('replication.labels.quorumUnmet');
  return (
    <div className={`alert ${cls} py-2 px-3 mb-3 small d-flex align-items-center gap-2`}>
      <StatusBadge tone={q.met ? 'success' : 'danger'} dot>
        {tag}
      </StatusBadge>
      <span>
        {t('replication.labels.quorumPolicyPrefix')} <code>{summary}</code> ·{' '}
        {t('replication.labels.quorumDelivering', {
          syncing: q.syncing,
          required: q.required,
        })}
      </span>
    </div>
  );
}

function replicaKey(r: ReplicationSeries): string {
  return `pid_${r.pid}`;
}

function replicaLabel(r: ReplicationSeries, t: TFunction): string {
  const base = r.application_name || t('replication.labels.pid', { pid: r.pid });
  return r.client_addr ? `${base} (${r.client_addr})` : base;
}

function ReplicationLagChart({
  replicas,
  windowMinutes,
  isLoading,
}: {
  replicas: ReplicationSeries[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const { data, series } = useMemo(() => {
    if (replicas.length === 0) return { data: [], series: [] };
    const bucketMap = new Map<number, Record<string, number | null>>();
    for (const r of replicas) {
      for (const p of r.points) {
        const t = new Date(p.bucket).getTime();
        let row = bucketMap.get(t);
        if (!row) {
          row = { bucket: t };
          bucketMap.set(t, row);
        }
        row[replicaKey(r)] = p.replay_lag_bytes;
      }
    }
    const data = Array.from(bucketMap.values()).sort(
      (a, b) => (a.bucket as number) - (b.bucket as number),
    );
    const series: SeriesDef[] = replicas.map((r, i) => ({
      dataKey: replicaKey(r),
      label: replicaLabel(r, t),
      colorIndex: i,
    }));
    return { data, series };
  }, [replicas, t]);

  if (replicas.length === 0 && !isLoading) {
    return <EmptyState title={t('replication.empty.noReplicasInWindow')} />;
  }
  return (
    <TimeSeries
      data={data}
      series={series}
      xKey="bucket"
      height={220}
      yFormatter={fmtBytes}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={fmtBytes}
      isLoading={isLoading}
    />
  );
}

function StagedLagSection({
  replicas,
  replicasWas,
  windowMinutes,
  window,
  isLoading,
}: {
  replicas: ReplicationSeries[];
  replicasWas: ReplicationSeries[] | undefined;
  windowMinutes: number;
  window: string;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  if (replicas.length === 0 && !isLoading) return null;
  return (
    <DetailCard title={t('replication.cards.lagByStage', { window })} help={t('replication.help.lagByStage')}>
      {replicas.length === 0 ? (
        <div style={{ minHeight: 220 }} />
      ) : (
        <div className="row g-3">
          {replicas.map((r) => (
            <div key={r.pid} className={replicas.length > 1 ? 'col-md-6' : 'col-12'}>
              <div className="small text-secondary mb-1">{replicaLabel(r, t)}</div>
              <Compared
                current={r}
                previous={replicasWas?.find(
                  (was) => was.application_name === r.application_name && was.client_addr === r.client_addr,
                )}
              >
                {(replica) => <StagedLagChart replica={replica} windowMinutes={windowMinutes} />}
              </Compared>
            </div>
          ))}
        </div>
      )}
    </DetailCard>
  );
}

function StagedLagChart({
  replica,
  windowMinutes,
}: {
  replica: ReplicationSeries;
  windowMinutes: number;
}) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      replica.points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        write: p.write_lag_bytes,
        flush: p.flush_lag_bytes,
        replay: p.replay_lag_bytes,
      })),
    [replica],
  );
  return (
    <TimeSeries
      data={data}
      xKey="bucket"
      height={200}
      yFormatter={fmtBytes}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={fmtBytes}
      series={[
        { dataKey: 'write', label: t('replication.series.write'), colorIndex: 0 },
        { dataKey: 'flush', label: t('replication.series.flush'), colorIndex: 3 },
        { dataKey: 'replay', label: t('replication.series.replay'), colorIndex: 4 },
      ]}
    />
  );
}

function SlotRetentionChart({
  slots,
  windowMinutes,
  isLoading,
}: {
  slots: ReplicationSlotSeries[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const { data, series } = useMemo(() => {
    if (slots.length === 0) {
      return { data: [], series: [] };
    }

    const bucketMap = new Map<number, Record<string, number | null>>();
    for (const slot of slots) {
      for (const p of slot.points) {
        const t = new Date(p.bucket).getTime();
        let row = bucketMap.get(t);
        if (!row) {
          row = { bucket: t };
          bucketMap.set(t, row);
        }
        row[slot.slot_name] = p.retained_wal_bytes;
        if (p.safe_wal_size_bytes !== null) {
          row[`${slot.slot_name}__safe`] = p.safe_wal_size_bytes;
        }
      }
    }
    const data = Array.from(bucketMap.values()).sort(
      (a, b) => (a.bucket as number) - (b.bucket as number),
    );

    const CLIMBING_BYTES_PER_HOUR = 1024 * 1024;

    const series: SeriesDef[] = [];
    slots.forEach((slot, i) => {
      const climbing =
        slopeBytesPerHour(slot.points) > CLIMBING_BYTES_PER_HOUR;
      series.push({
        dataKey: slot.slot_name,
        label: climbing
          ? t('replication.series.slotClimbing', { slot: slot.slot_name })
          : slot.slot_name,
        colorIndex: i,
        color: climbing ? 'var(--pg-danger)' : undefined,
      });
      const hasSafe = data.some(
        (row) => row[`${slot.slot_name}__safe`] != null,
      );
      if (hasSafe) {
        series.push({
          dataKey: `${slot.slot_name}__safe`,
          label: t('replication.series.slotSafe', { slot: slot.slot_name }),
          colorIndex: i,
          color: climbing ? 'var(--pg-danger)' : undefined,
          dashed: true,
        });
      }
    });
    return { data, series };
  }, [slots, t]);

  if (slots.length === 0 && !isLoading) {
    return <EmptyState title={t('replication.empty.noSlotsInWindow')} />;
  }

  return (
    <TimeSeries
      data={data}
      series={series}
      xKey="bucket"
      height={240}
      yFormatter={fmtBytes}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={fmtBytes}
      isLoading={isLoading}
    />
  );
}

function slopeBytesPerHour(
  points: ReplicationSlotSeries['points'],
): number {
  const samples: { x: number; y: number }[] = [];
  for (const p of points) {
    if (p.retained_wal_bytes !== null) {
      samples.push({ x: new Date(p.bucket).getTime(), y: p.retained_wal_bytes });
    }
  }
  if (samples.length < 2) return 0;
  const xMean = samples.reduce((sum, p) => sum + p.x, 0) / samples.length;
  const yMean = samples.reduce((sum, p) => sum + p.y, 0) / samples.length;
  let num = 0;
  let den = 0;
  for (const { x, y } of samples) {
    const dx = x - xMean;
    num += dx * (y - yMean);
    den += dx * dx;
  }
  if (den === 0) return 0;
  return (num / den) * 3600 * 1000;
}

type SyncStateRow = SyncStateTransition & { key: string };

const SYNC_CHANGE_SORT: Record<string, (it: SyncStateRow) => unknown> = {
  when: (it) => new Date(it.at).getTime(),
  app: (it) => it.application_name || it.pid,
  from: (it) => it.from_state,
  to: (it) => it.to_state,
  client: (it) => it.client_addr,
};

function SyncStateChangesTable({
  items,
  isError,
  isLoading,
  isFetching,
}: {
  items: SyncStateTransition[];
  isError: boolean;
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'when', dir: 'desc' });

  const keyed = useMemo(
    () => items.map((it, i): SyncStateRow => ({ ...it, key: `${it.pid}-${it.at}-${i}` })),
    [items],
  );
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return keyed;
    return keyed.filter((it) =>
      [it.application_name, it.from_state, it.to_state, it.client_addr, String(it.pid)].some((v) =>
        (v ?? '').toLowerCase().includes(needle),
      ),
    );
  }, [keyed, search]);
  const rows = useSorted(filtered, sort, SYNC_CHANGE_SORT);

  const columns: Column<SyncStateRow>[] = useMemo(
    () => [
      {
        id: 'when',
        header: t('replication.cols.when'),
        sortable: true,
        cell: (it) => <span className="small text-secondary">{fmtRelative(it.at)}</span>,
      },
      {
        id: 'app',
        header: t('replication.cols.app'),
        sortable: true,
        cell: (it) => it.application_name || t('replication.labels.pid', { pid: it.pid }),
      },
      {
        id: 'from',
        header: t('replication.cols.from'),
        sortable: true,
        cell: (it) => <code className="small">{it.from_state || '-'}</code>,
      },
      {
        id: 'to',
        header: t('replication.cols.to'),
        sortable: true,
        cell: (it) => {
          const lostSync = it.from_state === 'sync' && it.to_state !== 'sync';
          return (
            <span className="small">
              <code className={lostSync ? 'text-danger fw-medium' : undefined}>
                {it.to_state || '-'}
              </code>
              {lostSync ? (
                <StatusBadge tone="danger" className="ms-2">
                  {t('replication.labels.lostSync')}
                </StatusBadge>
              ) : null}
            </span>
          );
        },
      },
      {
        id: 'client',
        header: t('replication.cols.client'),
        sortable: true,
        cell: (it) => (
          <span className="small text-secondary">
            {it.client_addr ? <code>{it.client_addr}</code> : '-'}
          </span>
        ),
      },
    ],
    [t],
  );

  return (
    <DataTable<SyncStateRow>
      rows={rows}
      columns={columns}
      rowKey={(it) => it.key}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchSyncChanges')}
      caption={t('replication.captions.syncStateChanges')}
      isError={isError}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noSyncStateChanges')} />}
    />
  );
}

type WalStatusRow = WalStatusTransition & { key: string };

const WAL_CHANGE_SORT: Record<string, (it: WalStatusRow) => unknown> = {
  when: (it) => new Date(it.at).getTime(),
  slot: (it) => it.slot_name,
  from: (it) => it.from_status,
  to: (it) => it.to_status,
};

function WalStatusChangesTable({
  items,
  isError,
  isLoading,
  isFetching,
}: {
  items: WalStatusTransition[];
  isError: boolean;
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'when', dir: 'desc' });

  const keyed = useMemo(
    () => items.map((it, i): WalStatusRow => ({ ...it, key: `${it.slot_name}-${it.at}-${i}` })),
    [items],
  );
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return keyed;
    return keyed.filter((it) =>
      [it.slot_name, it.slot_type, it.database, it.from_status, it.to_status].some((v) =>
        (v ?? '').toLowerCase().includes(needle),
      ),
    );
  }, [keyed, search]);
  const rows = useSorted(filtered, sort, WAL_CHANGE_SORT);

  const columns: Column<WalStatusRow>[] = useMemo(
    () => [
      {
        id: 'when',
        header: t('replication.cols.when'),
        sortable: true,
        cell: (it) => <span className="small text-secondary">{fmtRelative(it.at)}</span>,
      },
      {
        id: 'slot',
        header: t('replication.cols.slot'),
        sortable: true,
        cell: (it) => (
          <span className="small">
            <code>{it.slot_name}</code>
            <span className="text-secondary ms-2">
              {it.slot_type}
              {it.database ? ` · ${it.database}` : ''}
            </span>
          </span>
        ),
      },
      {
        id: 'from',
        header: t('replication.cols.from'),
        sortable: true,
        cell: (it) => <code className="small">{it.from_status || '-'}</code>,
      },
      {
        id: 'to',
        header: t('replication.cols.to'),
        sortable: true,
        cell: (it) => {
          const lost = it.to_status === 'lost';
          const atRisk = it.to_status === 'extended' || it.to_status === 'unreserved';
          const cls = lost ? 'text-danger fw-medium' : atRisk ? 'text-warning' : undefined;
          return (
            <span className="small">
              <code
                className={cls}
                title={atRisk ? t('replication.labels.slotAtRiskHint') : undefined}
              >
                {it.to_status || '-'}
              </code>
              {lost ? (
                <StatusBadge tone="danger" className="ms-2">
                  {t('replication.labels.slotInvalidated')}
                </StatusBadge>
              ) : null}
            </span>
          );
        },
      },
    ],
    [t],
  );

  return (
    <DataTable<WalStatusRow>
      rows={rows}
      columns={columns}
      rowKey={(it) => it.key}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchSlots')}
      caption={t('replication.captions.walStatusChanges')}
      isError={isError}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noWalStatusChanges')} />}
    />
  );
}

const DECODING_SORT: Record<string, (it: LogicalDecodingRow) => unknown> = {
  slot: (it) => it.slot_name,
  totalDecoded: (it) => it.total_bytes,
  spilled: (it) => it.spill_bytes,
  spillRatio: (it) => it.spill_ratio,
  streamed: (it) => it.stream_bytes,
  lastSample: (it) => new Date(it.sampled_at).getTime(),
};

function LogicalDecodingTable({
  items,
  isLoading,
  isFetching,
}: {
  items: LogicalDecodingRow[];
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'totalDecoded', dir: 'desc' });

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((it) => it.slot_name.toLowerCase().includes(needle));
  }, [items, search]);
  const rows = useSorted(filtered, sort, DECODING_SORT);

  const columns: Column<LogicalDecodingRow>[] = useMemo(
    () => [
      {
        id: 'slot',
        header: t('replication.cols.slot'),
        sortable: true,
        cell: (it) => <code className="small">{it.slot_name}</code>,
      },
      {
        id: 'totalDecoded',
        header: t('replication.cols.totalDecoded'),
        sortable: true,
        numeric: true,
        cell: (it) => (
          <>
            {fmtBytes(it.total_bytes)}
            <span className="text-secondary small ms-1">
              {t('replication.labels.txnCount', {
                count: it.total_txns,
                value: fmtCompact(it.total_txns),
              })}
            </span>
          </>
        ),
      },
      {
        id: 'spilled',
        header: t('replication.cols.spilled'),
        sortable: true,
        numeric: true,
        cell: (it) => (
          <>
            {fmtBytes(it.spill_bytes)}
            {it.spill_count > 0 ? (
              <span className="text-secondary small ms-1">
                {t('replication.labels.eventCount', {
                  count: it.spill_count,
                  value: fmtCompact(it.spill_count),
                })}
              </span>
            ) : null}
          </>
        ),
      },
      {
        id: 'spillRatio',
        header: t('replication.cols.spillRatio'),
        sortable: true,
        numeric: true,
        cell: (it) => {
          const ratio = it.spill_ratio;
          const ratioCls =
            ratio != null && ratio >= 0.1
              ? 'text-danger fw-medium'
              : ratio != null && ratio >= 0.05
                ? 'text-warning'
                : undefined;
          const ratioHint =
            ratioCls === 'text-danger fw-medium'
              ? t('replication.labels.spillHighHint')
              : ratioCls === 'text-warning'
                ? t('replication.labels.spillElevatedHint')
                : undefined;
          return (
            <span className={ratioCls} title={ratioHint}>
              {ratio != null ? fmtPct(ratio) : '-'}
            </span>
          );
        },
      },
      {
        id: 'streamed',
        header: t('replication.cols.streamed'),
        sortable: true,
        numeric: true,
        cell: (it) => (
          <>
            {fmtBytes(it.stream_bytes)}
            {it.stream_count > 0 ? (
              <span className="text-secondary small ms-1">
                {t('replication.labels.eventCount', {
                  count: it.stream_count,
                  value: fmtCompact(it.stream_count),
                })}
              </span>
            ) : null}
          </>
        ),
      },
      {
        id: 'lastSample',
        header: t('replication.cols.lastSample'),
        sortable: true,
        cell: (it) => <span className="small text-secondary">{fmtRelative(it.sampled_at)}</span>,
      },
    ],
    [t],
  );

  return (
    <DataTable<LogicalDecodingRow>
      rows={rows}
      columns={columns}
      rowKey={(it) => it.slot_name}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchSlots')}
      caption={t('replication.captions.logicalDecoding')}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noLogicalDecoding')} />}
    />
  );
}

function pubEvents(p: PublicationRow): string {
  return (
    [
      p.pubinsert ? 'I' : null,
      p.pubupdate ? 'U' : null,
      p.pubdelete ? 'D' : null,
      p.pubtruncate ? 'T' : null,
    ]
      .filter(Boolean)
      .join(' / ') || '-'
  );
}

const PUBLICATION_SORT: Record<string, (p: PublicationRow) => unknown> = {
  database: (p) => p.database,
  name: (p) => p.pubname,
  owner: (p) => p.pubowner,
  events: (p) => pubEvents(p),
  tables: (p) => (p.puballtables ? Number.POSITIVE_INFINITY : p.tables.length),
  lastSeen: (p) => new Date(p.sampled_at).getTime(),
};

function PublicationsTable({
  items,
  isLoading,
  isFetching,
}: {
  items: PublicationRow[];
  isLoading?: boolean;
  isFetching?: boolean;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'database', dir: 'asc' });

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((p) =>
      [p.database, p.pubname, p.pubowner].some((v) => (v ?? '').toLowerCase().includes(needle)),
    );
  }, [items, search]);
  const rows = useSorted(filtered, sort, PUBLICATION_SORT);

  const columns: Column<PublicationRow>[] = useMemo(
    () => [
      {
        id: 'database',
        header: t('replication.cols.database'),
        sortable: true,
        cell: (p) => <span className="small">{p.database}</span>,
      },
      {
        id: 'name',
        header: t('replication.cols.name'),
        sortable: true,
        cell: (p) => (
          <>
            <code>{p.pubname}</code>
            {p.puballtables ? (
              <StatusBadge tone="secondary" className="ms-2">
                {t('replication.labels.allTables')}
              </StatusBadge>
            ) : null}
            {p.pubviaroot ? (
              <span title={t('replication.labels.viaRootHint')}>
                <StatusBadge tone="secondary" className="ms-2">
                  {t('replication.labels.viaRoot')}
                </StatusBadge>
              </span>
            ) : null}
          </>
        ),
      },
      {
        id: 'owner',
        header: t('replication.cols.owner'),
        sortable: true,
        cell: (p) => <span className="small text-secondary">{p.pubowner || '-'}</span>,
      },
      {
        id: 'events',
        header: t('replication.cols.events'),
        sortable: true,
        cell: (p) => <span className="small">{pubEvents(p)}</span>,
      },
      {
        id: 'tables',
        header: t('replication.cols.tables'),
        sortable: true,
        numeric: true,
        cell: (p) =>
          p.puballtables ? (
            <span className="text-secondary">{t('replication.labels.allTablesCount')}</span>
          ) : (
            fmtCompact(p.tables.length)
          ),
      },
      {
        id: 'lastSeen',
        header: t('replication.cols.lastSeen'),
        sortable: true,
        cell: (p) => <span className="small text-secondary">{fmtRelative(p.sampled_at)}</span>,
      },
    ],
    [t],
  );

  return (
    <DataTable<PublicationRow>
      rows={rows}
      columns={columns}
      rowKey={(p) => `${p.database}|${p.pubname}`}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('replication.labels.searchPublications')}
      caption={t('replication.cards.publications')}
      isLoading={isLoading}
      isFetching={isFetching}
      emptyState={<EmptyState title={t('replication.empty.noPublications')} />}
    />
  );
}

function ArchiverSeriesChart({
  points,
  windowMinutes,
  isLoading,
}: {
  points: ArchiverSeriesPoint[];
  windowMinutes: number;
  isLoading?: boolean;
}) {
  const { t } = useTranslation();
  const data = useMemo(
    () =>
      points.map((p) => ({
        bucket: new Date(p.bucket).getTime(),
        archived: p.archived,
        failed: p.failed,
      })),
    [points],
  );
  if (points.length === 0 && !isLoading) {
    return <EmptyState title={t('replication.empty.noArchiverSamples')} />;
  }
  return (
    <TimeSeries
      data={data}
      stacked
      xKey="bucket"
      height={220}
      xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
      tooltipFormatter={fmtCompact}
      isLoading={isLoading}
      series={[
        { dataKey: 'archived', label: t('replication.series.archived'), colorIndex: 2 },
        {
          dataKey: 'failed',
          label: t('replication.series.failed'),
          colorIndex: 4,
          color: 'var(--pg-danger)',
        },
      ]}
    />
  );
}
