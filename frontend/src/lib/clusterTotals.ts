import type { DatabaseRow, StatementClusterSeriesPoint } from '@/lib/generated/models';

export interface ClusterTotals {
  transactionsPerSecond: number;
  rollbackShare: number | null;
  cacheHit: number | null;
  deadlocks: number;
}

export function clusterTotals(rows: DatabaseRow[] | undefined, minutes: number): ClusterTotals | undefined {
  if (!rows) return undefined;
  let commits = 0;
  let rollbacks = 0;
  let hit = 0;
  let read = 0;
  let deadlocks = 0;
  for (const row of rows) {
    commits += row.xact_commit;
    rollbacks += row.xact_rollback;
    hit += row.blks_hit;
    read += row.blks_read;
    deadlocks += row.deadlocks;
  }
  const transactions = commits + rollbacks;
  return {
    transactionsPerSecond: transactions / (minutes * 60),
    rollbackShare: transactions > 0 ? rollbacks / transactions : null,
    cacheHit: hit + read > 0 ? hit / (hit + read) : null,
    deadlocks,
  };
}

export function meanQueryTime(points: StatementClusterSeriesPoint[] | undefined): number | null {
  let time = 0;
  let calls = 0;
  for (const point of points ?? []) {
    time += point.total_exec_time_ms ?? 0;
    calls += point.calls ?? 0;
  }
  return calls > 0 ? time / calls : null;
}
