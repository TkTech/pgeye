import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertCircle, CheckCircle2, CircleHelp, Database } from 'lucide-react';

import {
  useTimescaleHypertables,
  useTimescaleJobs,
  useTimescaleOverview,
} from '@/lib/generated/collection/collection';
import type {
  HypertableRow,
  JobRow,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { FilterChip } from '@/components/common/FilterChip';
import { MetricCard } from '@/components/charts/MetricCard';
import { EmptyState } from '@/components/common/EmptyState';
import { fmtBytes, fmtCompact, fmtMs, fmtRelative } from '@/lib/format';
import { cmp, useSorted } from '@/lib/sort';
import { REFETCH } from '@/lib/refetchIntervals';

function runDurationMs(j: JobRow): number | null {
  if (!j.last_run_started || !j.last_run_finished) return null;
  const ms = new Date(j.last_run_finished).getTime() - new Date(j.last_run_started).getTime();
  return ms >= 0 ? ms : null;
}

function jobStatus(job: JobRow) {
  switch (job.last_run_status.toLowerCase()) {
    case 'failed':
    case 'error':
      return 'failed';
    case 'success':
      return 'success';
    default:
      return 'unknown';
  }
}

const statusRank = { success: 0, unknown: 1, failed: 2 };

const JOB_SORT: Record<string, (j: JobRow) => unknown> = {
  database: (j) => j.database,
  job: (j) => j.application_name || j.proc_name,
  target: (j) => `${j.hypertable_schema}.${j.hypertable_name}`,
  last_run: (j) => j.last_run_finished,
  duration: runDurationMs,
  next_run: (j) => j.next_start,
  total_runs: (j) => j.total_runs,
  total_failures: (j) => j.total_failures,
};

const HYPERTABLE_SORT: Record<string, (h: HypertableRow) => unknown> = {
  database: (h) => h.database,
  hypertable: (h) => `${h.schema_name}.${h.hypertable}`,
  num_chunks: (h) => h.num_chunks,
  num_compressed_chunks: (h) => h.num_compressed_chunks,
  total_bytes: (h) => h.total_bytes,
  compression_ratio: (h) => h.compression_ratio,
};

function DatabaseChips({
  databases,
  value,
  onChange,
}: {
  databases: string[];
  value: string | null;
  onChange: (next: string | null) => void;
}) {
  const { t } = useTranslation();
  if (value) {
    return (
      <FilterChip
        label={t('timescale.labels.databaseFilter', { database: value })}
        onClick={() => onChange(null)}
      />
    );
  }
  if (databases.length <= 1) return null;
  return (
    <>
      {databases.map((d) => (
        <FilterChip key={d} label={d} pressed={false} onClick={() => onChange(d)} />
      ))}
    </>
  );
}

export default function TimescalePage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();

  return (
    <>
      <PageHeader title={t('timescale.title')} />
      <CardStack gap={4}>
        <OverviewSection targetId={targetId} />
        <JobsSection targetId={targetId} />
        <HypertablesSection targetId={targetId} />
      </CardStack>
    </>
  );
}


function OverviewSection({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const q = useTimescaleOverview(targetId, {
    query: { refetchInterval: REFETCH.SLOW },
  });
  const o = q.data;
  if (!o) return null;

  const stats: {
    id: string;
    label: string;
    help: string;
    value: string;
    hint?: string;
    tone?: 'warning' | 'danger' | undefined;
  }[] = [
    {
      id: 'hypertables',
      label: t('timescale.cards.hypertables'),
      help: t('timescale.help.hypertables'),
      value: o.hypertable_count.toLocaleString(),
    },
    {
      id: 'chunks',
      label: t('timescale.cards.chunks'),
      help: t('timescale.help.chunks'),
      value: o.chunk_count.toLocaleString(),
      hint: t('timescale.labels.compressedChunks', {
        count: o.compressed_chunk_count,
        formatted: o.compressed_chunk_count.toLocaleString(),
      }),
    },
    {
      id: 'total_size',
      label: t('timescale.cards.totalSize'),
      help: t('timescale.help.totalSize'),
      value: fmtBytes(o.total_bytes),
    },
    {
      id: 'compression_ratio',
      label: t('timescale.cards.compressionRatio'),
      help: t('timescale.help.compressionRatio'),
      value: o.compression_ratio ? `${o.compression_ratio.toFixed(2)}×` : '-',
    },
    {
      id: 'failing_jobs',
      label: t('timescale.cards.failingJobs'),
      help: t('timescale.help.failingJobs'),
      value: o.failing_job_count.toLocaleString(),
      tone: o.failing_job_count > 0 ? 'danger' : undefined,
    },
  ];

  return (
    <section>
      <div className="row g-3">
        {stats.map((s) => (
          <div className="col-md" key={s.id}>
            <MetricCard label={s.label} help={s.help} value={s.value} hint={s.hint} tone={s.tone} />
          </div>
        ))}
      </div>
    </section>
  );
}


function JobsSection({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const q = useTimescaleJobs(targetId, { query: { refetchInterval: REFETCH.SLOW } });
  const raw = useMemo(() => q.data?.items ?? [], [q.data]);

  const [sort, setSort] = useState<SortState | undefined>({ id: 'status', dir: 'desc' });
  const [search, setSearch] = useState('');
  const [dbFilter, setDbFilter] = useState<string | null>(null);
  const [failedOnly, setFailedOnly] = useState(false);

  const databases = useMemo(
    () => Array.from(new Set(raw.map((j) => j.database))).sort(),
    [raw],
  );

  const filtered = useMemo(() => {
    let r = raw;
    if (dbFilter) r = r.filter((j) => j.database === dbFilter);
    if (failedOnly) r = r.filter((job) => jobStatus(job) === 'failed');
    if (search) {
      const needle = search.toLowerCase();
      r = r.filter((j) =>
        [
          j.application_name,
          j.proc_name,
          j.hypertable_schema,
          j.hypertable_name,
          j.database,
        ]
          .filter(Boolean)
          .some((s) => s!.toLowerCase().includes(needle)),
      );
    }
    return r;
  }, [raw, search, dbFilter, failedOnly]);

  const sorted = useSorted(filtered, sort, JOB_SORT);
  const rows = useMemo(() => {
    if (sort?.id !== 'status') return sorted;
    const factor = sort.dir === 'desc' ? 1 : -1;
    return [...sorted].sort((a, b) => {
      const difference = statusRank[jobStatus(b)] - statusRank[jobStatus(a)];
      if (difference) return difference * factor;
      return cmp(a.last_run_finished, b.last_run_finished, 'desc');
    });
  }, [sorted, sort]);

  const columns: Column<JobRow>[] = [
    {
      id: 'status',
      header: <span className="visually-hidden">{t('timescale.cols.status')}</span>,
      width: 32,
      sortable: true,
      cell: (j) => {
        const status = jobStatus(j);
        const { icon: Icon, tone, label } = {
          failed: { icon: AlertCircle, tone: 'text-danger', label: t('timescale.labels.jobFailed') },
          success: { icon: CheckCircle2, tone: 'text-success', label: t('timescale.labels.jobSucceeded') },
          unknown: { icon: CircleHelp, tone: 'text-secondary', label: t('timescale.labels.jobUnknown') },
        }[status];
        return <Icon size={16} className={tone} role="img" aria-label={label} />;
      },
    },
    { id: 'database', header: t('timescale.cols.database'), sortable: true, cell: (j) => j.database },
    {
      id: 'job',
      header: t('timescale.cols.job'),
      sortable: true,
      cell: (j) => (
        <>
          <div className="fw-medium">{j.application_name || j.proc_name}</div>
          <div className="text-secondary small">{j.proc_name}</div>
        </>
      ),
    },
    {
      id: 'target',
      header: t('timescale.cols.target'),
      sortable: true,
      cell: (j) =>
        j.hypertable_schema && j.hypertable_name ? (
          <span className="text-secondary">
            {j.hypertable_schema}.{j.hypertable_name}
          </span>
        ) : (
          <span className="text-secondary">-</span>
        ),
    },
    {
      id: 'schedule',
      header: t('timescale.cols.schedule'),
      cell: (j) => (
        <span className="text-secondary">
          {j.scheduled
            ? j.schedule_interval || t('timescale.labels.scheduled')
            : t('timescale.labels.paused')}
        </span>
      ),
    },
    {
      id: 'last_run',
      header: t('timescale.cols.lastRun'),
      sortable: true,
      cell: (j) => {
        const failed = jobStatus(j) === 'failed';
        return (
          <>
            <div className="text-secondary">
              {j.last_run_finished ? fmtRelative(j.last_run_finished) : '-'}
            </div>
            {failed && j.last_run_error_message ? (
              <div
                className="text-danger text-truncate small"
                style={{ maxWidth: 320 }}
                title={j.last_run_error_message}
              >
                {j.last_run_error_message}
              </div>
            ) : null}
          </>
        );
      },
    },
    {
      id: 'duration',
      header: t('timescale.cols.duration'),
      sortable: true,
      numeric: true,
      cell: (j) => {
        const ms = runDurationMs(j);
        return ms === null
          ? <span className="text-secondary">-</span>
          : <span>{fmtMs(ms)}</span>;
      },
    },
    {
      id: 'next_run',
      header: t('timescale.cols.nextRun'),
      sortable: true,
      cell: (j) => (
        <span className="text-secondary">
          {j.next_start ? fmtRelative(j.next_start) : '-'}
        </span>
      ),
    },
    {
      id: 'total_runs',
      header: t('timescale.cols.runs'),
      sortable: true,
      numeric: true,
      cell: (j) => fmtCompact(j.total_runs),
    },
    {
      id: 'total_failures',
      header: t('timescale.cols.failures'),
      sortable: true,
      numeric: true,
      cell: (j) => (
        <span className={j.total_failures > 0 ? 'text-danger' : undefined}>
          {fmtCompact(j.total_failures)}
        </span>
      ),
    },
  ];

  const filterChips = (
    <div className="d-flex gap-1 flex-wrap align-items-center">
      <DatabaseChips databases={databases} value={dbFilter} onChange={setDbFilter} />
      <FilterChip
        label={t('timescale.labels.failedOnly')}
        pressed={failedOnly}
        onClick={() => setFailedOnly((v) => !v)}
      />
    </div>
  );

  return (
    <DetailCard
      title={t('timescale.cards.backgroundJobs')}
      subtitle={t('timescale.cards.backgroundJobsSubtitle')}
      bodyClassName="p-0"
    >
      <DataTable<JobRow>
        caption={t('timescale.captions.jobs')}
        rows={rows}
        columns={columns}
        rowKey={(j) => `${j.database}:${j.job_id}`}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('timescale.labels.searchJobs')}
        toolbarExtra={filterChips}
        isLoading={q.isLoading}
        isFetching={q.isFetching}
        emptyState={
          <div className="pg-empty">
            <div className="fw-medium">{t('timescale.empty.noJobsMatch')}</div>
          </div>
        }
      />
    </DetailCard>
  );
}


function HypertablesSection({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const q = useTimescaleHypertables(targetId, {
    query: { refetchInterval: REFETCH.SLOW },
  });
  const raw = useMemo(() => q.data?.items ?? [], [q.data]);

  const [sort, setSort] = useState<SortState | undefined>({ id: 'total_bytes', dir: 'desc' });
  const [search, setSearch] = useState('');
  const [dbFilter, setDbFilter] = useState<string | null>(null);

  const databases = useMemo(
    () => Array.from(new Set(raw.map((h) => h.database))).sort(),
    [raw],
  );

  const filtered = useMemo(() => {
    let r = raw;
    if (dbFilter) r = r.filter((h) => h.database === dbFilter);
    if (search) {
      const needle = search.toLowerCase();
      r = r.filter((h) =>
        `${h.schema_name}.${h.hypertable}`.toLowerCase().includes(needle)
        || h.database.toLowerCase().includes(needle),
      );
    }
    return r;
  }, [raw, search, dbFilter]);

  const rows = useSorted(filtered, sort, HYPERTABLE_SORT);

  const columns: Column<HypertableRow>[] = [
    {
      id: 'icon',
      header: '',
      width: 28,
      cell: () => <Database size={14} className="text-secondary" />,
    },
    { id: 'database', header: t('timescale.cols.database'), sortable: true, cell: (h) => h.database },
    {
      id: 'hypertable',
      header: t('timescale.cols.hypertable'),
      sortable: true,
      cell: (h) => (
        <Link
          to={`/t/${targetId}/tables/${encodeURIComponent(h.database)}/${encodeURIComponent(
            h.schema_name,
          )}/${encodeURIComponent(h.hypertable)}`}
          className="text-decoration-none"
        >
          <code>{h.schema_name}.{h.hypertable}</code>
        </Link>
      ),
    },
    {
      id: 'num_chunks',
      header: t('timescale.cols.chunks'),
      sortable: true,
      numeric: true,
      cell: (h) => fmtCompact(h.num_chunks),
    },
    {
      id: 'num_compressed_chunks',
      header: t('timescale.cols.compressed'),
      sortable: true,
      numeric: true,
      cell: (h) =>
        h.compression_enabled
          ? `${h.num_compressed_chunks.toLocaleString()} / ${h.num_chunks.toLocaleString()}`
          : '-',
    },
    {
      id: 'total_bytes',
      header: t('timescale.cols.totalSize'),
      sortable: true,
      numeric: true,
      cell: (h) => fmtBytes(h.total_bytes),
    },
    {
      id: 'compression_ratio',
      header: t('timescale.cols.compressionRatio'),
      sortable: true,
      numeric: true,
      cell: (h) =>
        h.compression_ratio ? `${h.compression_ratio.toFixed(2)}×` : '-',
    },
  ];

  const filterChips = (
    <div className="d-flex gap-1 flex-wrap align-items-center">
      <DatabaseChips databases={databases} value={dbFilter} onChange={setDbFilter} />
    </div>
  );

  if (raw.length === 0 && !q.isLoading) {
    return (
      <EmptyState
        title={t('timescale.empty.noHypertables')}
        body={t('timescale.empty.noHypertablesBody')}
      />
    );
  }

  return (
    <DetailCard
      title={t('timescale.cards.hypertables')}
      subtitle={t('timescale.cards.hypertablesSubtitle')}
      bodyClassName="p-0"
    >
      <DataTable<HypertableRow>
        caption={t('timescale.captions.hypertables')}
        rows={rows}
        columns={columns}
        rowKey={(h) => `${h.database}:${h.schema_name}.${h.hypertable}`}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('timescale.labels.searchHypertables')}
        toolbarExtra={filterChips}
        isLoading={q.isLoading}
        isFetching={q.isFetching}
        emptyState={
          <div className="pg-empty">
            <div className="fw-medium">{t('timescale.empty.noHypertablesMatch')}</div>
          </div>
        }
      />
    </DetailCard>
  );
}
