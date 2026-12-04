import { useTranslation } from 'react-i18next';

import { DataTable, type Column } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';
import { fmtDuration, fmtSampleTime } from '@/lib/format';
import { useLockContention } from '@/lib/generated/collection/collection';
import type { BackendRow, LockContentionOut, LockWait } from '@/lib/generated/models';
import { REFETCH } from '@/lib/refetchIntervals';
import { pollEvery, type WindowParams } from '@/lib/timeSelection';
import { BackendQueryCell } from '../activity/BackendQueryCell';

export function LockContentionCard({ targetId, params, sampledAt, onLatest }: {
  targetId: string;
  params: WindowParams;
  sampledAt: string | null;
  onLatest: () => void;
}) {
  const { t } = useTranslation();
  const { data, isLoading, isError } = useLockContention(
    targetId,
    sampledAt ? { sampled_at: sampledAt } : params,
    { query: { refetchInterval: sampledAt ? false : pollEvery(params, REFETCH.MEDIUM) } },
  );
  const count = data?.waiters.length ?? 0;

  return (
    <DetailCard
      title={<span className="d-flex align-items-center gap-2">
        {t('activity.cards.lockContention')}
        {count > 0 && <StatusBadge tone="warning">{t('activity.labels.waiters', { count })}</StatusBadge>}
      </span>}
      help={t('activity.help.lockContention')}
      subtitle={sampledAt ? t('locks.selectedSnapshot', { when: fmtSampleTime(sampledAt) })
        : data?.sampled_at && t('locks.latestSnapshot', { when: fmtSampleTime(data.sampled_at) })}
      actions={sampledAt && <button type="button" className="btn btn-sm btn-outline-secondary" onClick={onLatest}>
        {t('locks.showLatest')}
      </button>}
      bodyClassName="p-0"
    >
      {isError ? <EmptyState title={t('common.unavailable')} />
        : isLoading ? <Spinner label={t('common.loading')} />
        : !data?.sampled_at ? <EmptyState title={sampledAt ? t('locks.noSnapshotAtPeak') : t('locks.noSnapshot')} />
        : count > 0 ? <WaitingSessions data={data} targetId={targetId} sampledAt={Date.parse(data.sampled_at)} />
        : <EmptyState title={t('activity.empty.noLockContention')} body={t('activity.empty.noLockContentionBody')} />}
      {data && data.entries_truncated > 0 && (
        <p className="small text-secondary mx-3 my-2">{t('activity.labels.partialLockSnapshot', { count: data.entries_truncated })}</p>
      )}
    </DetailCard>
  );
}

function WaitingSessions({ data, targetId, sampledAt }: { data: LockContentionOut; targetId: string; sampledAt: number }) {
  const { t } = useTranslation();
  const sessions = new Map(data.sessions.map((s) => [s.pid, s]));
  return (
    <div className="pg-lock-waits">
      {data.waiters.map((waiter) => (
        <section className="pg-lock-group" key={waiter.pid} aria-label={t('activity.labels.waitingPid', { pid: waiter.pid })}>
          <SessionTable waiter={waiter} sessions={sessions} targetId={targetId} sampledAt={sampledAt} />
          <div className="pg-lock-blockers">
            <SessionTable blockers waiter={waiter} sessions={sessions} targetId={targetId} sampledAt={sampledAt} />
          </div>
        </section>
      ))}
    </div>
  );
}

function SessionTable({ waiter, sessions, targetId, sampledAt, blockers = false }: {
  waiter: LockWait;
  sessions: Map<number, BackendRow>;
  targetId: string;
  sampledAt: number;
  blockers?: boolean;
}) {
  const { t } = useTranslation();
  const caption = blockers ? t('activity.labels.blockedBy') : t('activity.labels.waitingSession');
  const pids = blockers ? waiter.blocking_pids ?? [] : [waiter.pid];
  const rows = pids.map((pid) => ({ pid, session: sessions.get(pid) }));
  const age = (start: string) => fmtDuration((sampledAt - Date.parse(start)) / 1000);
  const relation = [waiter.database, waiter.schema_name, waiter.relation].filter(Boolean).join('.');
  const columns: Column<(typeof rows)[number]>[] = [
    { id: 'pid', header: t('activity.cols.pid'), cell: ({ pid }) => <span className="font-monospace">{pid || '–'}</span> },
    {
      id: 'query', header: t('activity.cols.query'),
      cell: ({ session }) => session ? (
        <>
          <BackendQueryCell row={session} targetId={targetId} />
          {session.query_start && <div className="small text-secondary">{t('activity.cols.queryAge')} {age(session.query_start)}</div>}
        </>
      ) : '-',
    },
    { id: 'user', header: t('activity.cols.user'), cell: ({ session }) => session?.username || '-' },
    { id: 'app', header: t('activity.cols.app'), cell: ({ session }) => session?.application_name || '-' },
    { id: 'client', header: t('activity.cols.client'), cell: ({ session }) => session?.client_addr || '-' },
    {
      id: 'lock', header: blockers ? t('activity.cols.heldLock') : t('activity.cols.requestedLock'),
      cell: ({ pid }) => blockers ? waiter.blocker_held_modes[pid]?.join(', ') || '-' : (
        <>
          {waiter.mode || waiter.wait_event || '-'}
          <div className="small text-secondary">{[waiter.locktype, relation].filter(Boolean).join(' · ')}</div>
        </>
      ),
    },
    {
      id: 'state', header: t('activity.cols.state'),
      cell: ({ pid, session }) => (
        <>
          <span className={session?.state.startsWith('idle in transaction') ? 'text-danger' : undefined}>
            {pid === 0 ? t('activity.labels.preparedTransaction') : session?.state || '-'}
          </span>
          {session?.xact_start && <div className="small text-secondary">{t('activity.cols.txnAge')} {age(session.xact_start)}</div>}
        </>
      ),
    },
  ];

  return (
    <DataTable
      caption={caption}
      toolbarExtra={<h3 className="order-first h6 mb-0">{caption}</h3>}
      rows={rows}
      columns={columns}
      rowKey={({ pid }) => String(pid)}
    />
  );
}
