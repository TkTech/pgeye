import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useActivityBackends } from '@/lib/generated/collection/collection';
import type { BackendRow } from '@/lib/generated/models';
import { DetailCard } from '@/components/common/DetailCard';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { fmtCompact, fmtRelative } from '@/lib/format';
import { cmp, cmpAge } from '@/lib/sort';
import { useAsOf } from '@/contexts/TimeRangeContext';
import { REFETCH } from '@/lib/refetchIntervals';
import { BackendQueryCell } from './BackendQueryCell';
import { pollEvery } from '@/lib/timeSelection';

interface Props {
  targetId: string;
}

export function BackendPanels({ targetId }: Props) {
  const { t } = useTranslation();
  const asOf = useAsOf();
  const { data } = useActivityBackends(targetId, asOf, {
    query: { refetchInterval: pollEvery(asOf, REFETCH.LIVE) },
  });
  const backends = useMemo(() => data?.backends ?? [], [data]);
  const [stateFilter, setStateFilter] = useState<string | null>(null);

  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const b of backends) m.set(b.state || 'unknown', (m.get(b.state || 'unknown') ?? 0) + 1);
    return m;
  }, [backends]);

  if (!data) return null;

  return (
    <DetailCard
      title={t('activity.cards.backends', { count: backends.length })} help={t('activity.help.backends')}
      bodyClassName="p-0"
      actions={<StateStrip counts={counts} selected={stateFilter} onSelect={setStateFilter} />}
    >
      <BackendsTable rows={backends} targetId={targetId} state={stateFilter} />
    </DetailCard>
  );
}

const STATE_ORDER = [
  { key: 'idle in transaction', labelKey: 'activity.idleTx', tone: 'text-bg-danger' },
  {
    key: 'idle in transaction (aborted)',
    labelKey: 'activity.labels.idleTxAborted',
    tone: 'text-bg-danger',
  },
  { key: 'active', labelKey: 'activity.active', tone: 'text-bg-success' },
  { key: 'waiting', labelKey: 'activity.waiting', tone: 'text-bg-warning' },
  { key: 'idle', labelKey: 'activity.idle', tone: 'text-bg-secondary' },
  { key: 'unknown', labelKey: 'activity.labels.unknownState', tone: 'text-bg-light' },
] as const satisfies ReadonlyArray<{ key: string; labelKey: string; tone: string }>;

function StateStrip({ counts, selected, onSelect }: {
  counts: Map<string, number>;
  selected: string | null;
  onSelect: (state: string | null) => void;
}) {
  const { t } = useTranslation();
  const chips: Array<{
    state: string;
    label: string;
    count: number;
    tone: string;
    hintKey?: ReturnType<typeof stateHintKey>;
  }> = [];
  const consumed = new Set<string>();
  for (const { key, labelKey, tone } of STATE_ORDER) {
    const n = counts.get(key) ?? 0;
    if (n > 0) chips.push({ state: key, label: t(labelKey), count: n, tone, hintKey: stateHintKey(key) });
    consumed.add(key);
  }
  for (const [k, n] of counts) {
    if (consumed.has(k) || n === 0) continue;
    chips.push({ state: k, label: k, count: n, tone: 'text-bg-light' });
  }
  if (chips.length === 0) return null;
  return (
    <div className="d-flex flex-wrap gap-2">
      {chips.map((c) => (
        <button
          key={c.state}
          type="button"
          className={`badge pg-state-chip ${c.tone}`}
          title={c.hintKey ? t(c.hintKey) : undefined}
          aria-pressed={selected === c.state}
          onClick={() => onSelect(selected === c.state ? null : c.state)}
        >
          {c.label} · {c.count}
          {c.hintKey ? (
            <span className="visually-hidden"> {t('activity.labels.needsAttention')}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

function BackendsTable({ rows, targetId, state }: { rows: BackendRow[]; targetId: string; state: string | null }) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | undefined>({ id: 'xact_age', dir: 'desc' });
  const [search, setSearch] = useState('');

  const data = useMemo<BackendRow[]>(() => {
    let r = state === null ? rows : rows.filter((b) => (b.state || 'unknown') === state);
    if (search) {
      const needle = search.toLowerCase();
      r = r.filter(
        (b) =>
          String(b.pid).includes(needle)
          || b.state.toLowerCase().includes(needle)
          || b.backend_type.toLowerCase().includes(needle)
          || b.application_name.toLowerCase().includes(needle)
          || b.database.toLowerCase().includes(needle)
          || b.username.toLowerCase().includes(needle)
          || b.client_addr.toLowerCase().includes(needle)
          || (b.query_text || '').toLowerCase().includes(needle)
          || b.wait_event_type.toLowerCase().includes(needle)
          || b.wait_event.toLowerCase().includes(needle),
      );
    }
    if (!sort) return r;
    const dir = sort.dir;
    const out = [...r];
    out.sort((a, b) => {
      switch (sort.id) {
        case 'pid': return cmp(a.pid, b.pid, dir);
        case 'state': return cmp(a.state, b.state, dir);
        case 'backend_type': return cmp(a.backend_type, b.backend_type, dir);
        case 'application_name': return cmp(a.application_name, b.application_name, dir);
        case 'database': return cmp(a.database, b.database, dir);
        case 'username': return cmp(a.username, b.username, dir);
        case 'client_addr': return cmp(a.client_addr, b.client_addr, dir);
        case 'xact_age': return cmpAge(a.xact_start, b.xact_start, dir);
        case 'query_age': return cmpAge(a.query_start, b.query_start, dir);
        case 'wait': return cmp(waitLabel(a), waitLabel(b), dir);
        case 'backend_xmin': return cmp(a.backend_xmin, b.backend_xmin, dir);
        default: return 0;
      }
    });
    return out;
  }, [rows, sort, search, state]);

  const columns: Column<BackendRow>[] = [
    { id: 'pid', header: t('activity.cols.pid'), sortable: true, numeric: true, width: 72,
      cell: (b) => <code className="small">{b.pid}</code> },
    { id: 'state', header: t('activity.cols.state'), sortable: true,
      cell: (b) => {
        const hintKey = stateHintKey(b.state);
        return (
          <span
            className={`small ${stateTone(b.state)}`}
            title={hintKey ? t(hintKey) : undefined}
          >
            {b.state || '-'}
            {hintKey ? (
              <span className="visually-hidden"> {t('activity.labels.needsAttention')}</span>
            ) : null}
          </span>
        );
      } },
    { id: 'backend_type', header: t('activity.cols.type'), sortable: true,
      cell: (b) => <span className="small text-secondary">{b.backend_type || '-'}</span> },
    { id: 'application_name', header: t('activity.cols.app'), sortable: true,
      cell: (b) => (
        <span className="small text-truncate d-inline-block" style={{ maxWidth: 160 }} title={b.application_name}>
          {b.application_name || '-'}
        </span>
      ) },
    { id: 'database', header: t('activity.cols.database'), sortable: true, hiddenByDefault: true,
      cell: (b) => <span className="small">{b.database || '-'}</span> },
    { id: 'username', header: t('activity.cols.user'), sortable: true, hiddenByDefault: true,
      cell: (b) => <span className="small">{b.username || '-'}</span> },
    { id: 'client_addr', header: t('activity.cols.client'), sortable: true, hiddenByDefault: true,
      cell: (b) => <code className="small">{b.client_addr || '-'}</code> },
    { id: 'xact_age', header: t('activity.cols.txnAge'), sortable: true, numeric: true,
      cell: (b) => (
        <span className="small text-nowrap">
          {b.xact_start ? fmtRelative(b.xact_start) : '-'}
        </span>
      ) },
    { id: 'query_age', header: t('activity.cols.queryAge'), sortable: true, numeric: true, hiddenByDefault: true,
      cell: (b) => (
        <span className="small text-nowrap text-secondary">
          {b.query_start ? fmtRelative(b.query_start) : '-'}
        </span>
      ) },
    { id: 'wait', header: t('activity.cols.wait'), sortable: true,
      cell: (b) => waitLabel(b)
        ? <code className="small">{waitLabel(b)}</code>
        : <span className="text-secondary small">-</span> },
    { id: 'backend_xmin', header: t('activity.cols.xmin'), sortable: true, numeric: true, hiddenByDefault: true,
      cell: (b) => b.backend_xmin > 0
        ? <span className="pg-num">{fmtCompact(b.backend_xmin)}</span>
        : <span className="text-secondary small">-</span> },
    { id: 'query', header: t('activity.cols.query'),
      cell: (b) => <BackendQueryCell row={b} targetId={targetId} /> },
  ];

  return (
    <DataTable<BackendRow>
      rows={data}
      columns={columns}
      rowKey={(b) => String(b.pid)}
      sort={sort}
      onSortChange={setSort}
      search={search}
      onSearchChange={setSearch}
      searchPlaceholder={t('activity.labels.searchBackends')}
      caption={t('activity.captions.backends')}
    />
  );
}


function waitLabel(b: BackendRow): string {
  if (!b.wait_event_type && !b.wait_event) return '';
  return [b.wait_event_type, b.wait_event].filter(Boolean).join(':');
}

function stateTone(state: string): string {
  if (state.startsWith('idle in transaction')) return 'text-danger';
  if (state === 'active') return 'text-success';
  if (state === 'waiting') return 'text-warning';
  return 'text-secondary';
}

function stateHintKey(state: string) {
  if (state.startsWith('idle in transaction')) return 'activity.labels.idleTxHint' as const;
  if (state === 'waiting') return 'activity.labels.waitingHint' as const;
  return undefined;
}
