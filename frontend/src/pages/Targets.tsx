import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Plus } from 'lucide-react';

import { useListTargets } from '@/lib/generated/targets/targets';
import type { TargetOut } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { EmptyState } from '@/components/common/EmptyState';
import { StatusBadge } from '@/components/common/StatusBadge';
import { DataTable, type Column } from '@/components/common/DataTable';
import { fmtRelative } from '@/lib/format';

type Tone = 'success' | 'warning' | 'danger' | 'info' | 'secondary' | 'primary';

const TARGET_STATUS_TONE: Record<string, Tone> = {
  active: 'success',
  pending: 'info',
  stale: 'warning',
  disabled: 'secondary',
};

function targetStatusTone(status: string): Tone {
  return TARGET_STATUS_TONE[status] ?? 'secondary';
}

export default function TargetsPage() {
  const { t } = useTranslation();
  const { data: targets = [], isLoading } = useListTargets<TargetOut[]>();

  const columns: Column<TargetOut>[] = [
    {
      id: 'name',
      header: t('targets.cols.name'),
      cell: (r) => (
        <Link to={`/t/${r.id}/overview`} className="text-decoration-none">
          {r.name}
        </Link>
      ),
    },
    {
      id: 'status',
      header: t('targets.cols.status'),
      cell: (r) => (
        <StatusBadge tone={targetStatusTone(r.status)} dot>
          {t(`targets.status.${r.status}`, { defaultValue: r.status })}
        </StatusBadge>
      ),
    },
    {
      id: 'hostname',
      header: t('targets.cols.hostname'),
      cell: (r) => r.hostname_hint || '-',
    },
    {
      id: 'server',
      header: t('targets.cols.postgres'),
      cell: (r) => r.server_version || '-',
    },
    {
      id: 'last_seen',
      header: t('targets.detail.lastSeen'),
      cell: (r) => fmtRelative(r.last_seen_at),
    },
  ];

  if (!isLoading && targets.length === 0) {
    return (
      <>
        <PageHeader title={t('targets.title')} />
        <EmptyState
          title={t('targets.empty.title')}
          body={t('targets.empty.subtitle')}
          action={
            <Link to="/targets/new" className="btn btn-primary btn-sm">
              {t('targets.empty.cta')}
            </Link>
          }
        />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={t('targets.title')}
        actions={
          <Link to="/targets/new" className="btn btn-sm btn-primary d-inline-flex align-items-center gap-1">
            <Plus size={14} aria-hidden="true" /> {t('targets.addTarget')}
          </Link>
        }
      />
      <div className="card">
        <DataTable<TargetOut>
          rows={targets}
          columns={columns}
          rowKey={(r) => r.id}
          isLoading={isLoading}
          caption={t('targets.captions.targets')}
        />
      </div>
    </>
  );
}
