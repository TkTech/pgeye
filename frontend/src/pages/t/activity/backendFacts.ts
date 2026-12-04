import type { BackendRow, BackendsLatestOut } from '@/lib/generated/models';

export interface AgedBackend {
  seconds: number;
  backend: BackendRow;
}

export interface BackendFacts {
  longestTransaction: AgedBackend | null;
  longestQuery: AgedBackend | null;
  idleInTransaction: number;
  oldestIdleInTransaction: AgedBackend | null;
}

const idleInTx = (b: BackendRow) => b.state.startsWith('idle in transaction');

export function backendFacts(data: BackendsLatestOut | undefined): BackendFacts {
  const facts: BackendFacts = {
    longestTransaction: null,
    longestQuery: null,
    idleInTransaction: 0,
    oldestIdleInTransaction: null,
  };
  if (!data?.sampled_at) return facts;
  const at = Date.parse(data.sampled_at);
  const age = (since: string | null | undefined) => (since ? Math.max(0, (at - Date.parse(since)) / 1000) : null);
  const older = (best: AgedBackend | null, seconds: number | null, backend: BackendRow) =>
    (seconds !== null && (best === null || seconds > best.seconds) ? { seconds, backend } : best);
  for (const backend of data.backends) {
    const txn = age(backend.xact_start);
    facts.longestTransaction = older(facts.longestTransaction, txn, backend);
    if (backend.state === 'active') facts.longestQuery = older(facts.longestQuery, age(backend.query_start), backend);
    if (idleInTx(backend)) {
      facts.idleInTransaction += 1;
      facts.oldestIdleInTransaction = older(facts.oldestIdleInTransaction, txn, backend);
    }
  }
  return facts;
}
