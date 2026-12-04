import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft } from 'lucide-react';

import { useVacuumRunDetail } from '@/lib/generated/collection/collection';
import type { VacuumRunDetailOut } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { DetailCard } from '@/components/common/DetailCard';
import { DefinitionTable } from '@/components/common/DefinitionTable';
import { EmptyState } from '@/components/common/EmptyState';
import { StatusBadge } from '@/components/common/StatusBadge';
import { ResourceDetail } from '@/components/common/ResourceDetail';
import { TimeSeries, type PhaseBand } from '@/components/charts/TimeSeries';
import { fmtAxisTime, fmtBytes, fmtCompact, fmtDuration, fmtInt } from '@/lib/format';
import { REFETCH } from '@/lib/refetchIntervals';

const enc = encodeURIComponent;

export default function VacuumDetailPage() {
  const { t } = useTranslation();
  const {
    targetId = '',
    database = '',
    schema_name = '',
    relation = '',
    pid = '',
    started = '',
  } = useParams();
  const q = useVacuumRunDetail<VacuumRunDetailOut>(
    targetId,
    database,
    schema_name,
    relation,
    Number(pid),
    Number(started),
    { query: { refetchInterval: REFETCH.MEDIUM } },
  );
  return (
    <ResourceDetail
      query={q}
      fallbackTitle={t('vacuumDetail.title')}
      notFoundLabel={t('vacuumDetail.notFound')}
      loadFailedLabel={t('common.loadFailed')}
    >
      {(d) => <VacuumDetailView d={d} targetId={targetId} />}
    </ResourceDetail>
  );
}

function VacuumDetailView({ d, targetId }: { d: VacuumRunDetailOut; targetId: string }) {
  const { t } = useTranslation();

  const { data, bands, windowMinutes } = useMemo(() => {
    const block = d.block_size;
    const data = d.points.map((p) => ({
      bucket: new Date(p.sampled_at).getTime(),
      scanned: p.heap_blks_scanned * block,
      vacuumed: p.heap_blks_vacuumed * block,
      dead: p.num_dead_tuples,
    }));
    const bands: PhaseBand[] = [];
    for (const p of d.points) {
      const ts = new Date(p.sampled_at).getTime();
      const label = p.phase || t('vacuumDetail.labels.unknownPhase');
      const last = bands[bands.length - 1];
      if (last && last.label === label) {
        last.to = ts;
      } else {
        if (last) last.to = ts;
        bands.push({ from: ts, to: ts, label, colorIndex: bands.length });
      }
    }
    const first = data[0]?.bucket ?? 0;
    const lastTs = data[data.length - 1]?.bucket ?? first;
    return { data, bands, windowMinutes: Math.max((lastTs - first) / 60000, 1) };
  }, [d.points, d.block_size, t]);

  const heapTotalBytes = d.heap_blks_total * d.block_size;

  return (
    <>
      <PageHeader
        title={t('vacuumDetail.title')}
        actions={
          <Link
            to={`/t/${targetId}/vacuum`}
            className="btn btn-sm btn-outline-secondary d-inline-flex align-items-center gap-1"
          >
            <ArrowLeft size={14} /> {t('vacuumDetail.labels.back')}
          </Link>
        }
      />

      <div className="mb-3">
        <DetailCard title={t('vacuumDetail.cards.information')}>
          <DefinitionTable
            caption={t('vacuumDetail.captions.information')}
            rows={[
              {
                id: 'table',
                term: t('vacuumDetail.info.table'),
                value: (
                  <Link
                    to={`/t/${targetId}/tables/${enc(d.database)}/${enc(d.schema_name)}/${enc(d.relation)}`}
                    className="text-decoration-none"
                  >
                    <code>{d.database}.{d.schema_name}.{d.relation}</code>
                  </Link>
                ),
              },
              {
                id: 'start',
                term: t('vacuumDetail.info.start'),
                value: new Date(d.started_at).toLocaleString(),
              },
              {
                id: 'end',
                term: t('vacuumDetail.info.end'),
                value: d.running ? (
                  <StatusBadge tone="info">{t('vacuumDetail.labels.running')}</StatusBadge>
                ) : (
                  new Date(d.ended_at).toLocaleString()
                ),
              },
              {
                id: 'duration',
                term: t('vacuumDetail.info.duration'),
                value: fmtDuration(d.duration_seconds),
              },
              {
                id: 'heap',
                term: t('vacuumDetail.info.heapTotal'),
                value: `${fmtBytes(heapTotalBytes)} · ${fmtInt(d.heap_blks_total)} ${t('vacuumDetail.labels.blocks')}`,
              },
              {
                id: 'dead',
                term: t('vacuumDetail.info.maxDeadTuples'),
                value: fmtCompact(d.peak_dead_tuples),
              },
              {
                id: 'passes',
                term: t('vacuumDetail.info.indexPasses'),
                value: fmtInt(d.index_vacuum_passes),
              },
              { id: 'pid', term: t('vacuumDetail.info.pid'), value: <code>{d.pid}</code> },
            ]}
          />
        </DetailCard>
      </div>

      <div className="mb-3">
        <DetailCard title={t('vacuumDetail.cards.heapProgress')} help={t('vacuumDetail.help.heapProgress')}>
          {data.length === 0 ? (
            <EmptyState title={t('vacuumDetail.empty.noSamples')} />
          ) : (
            <TimeSeries
              data={data}
              xKey="bucket"
              height={260}
              yFormatter={fmtBytes}
              tooltipFormatter={fmtBytes}
              xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
              bands={bands}
              series={[
                { dataKey: 'scanned', label: t('vacuumDetail.series.scanned'), colorIndex: 0 },
                { dataKey: 'vacuumed', label: t('vacuumDetail.series.vacuumed'), colorIndex: 2 },
              ]}
            />
          )}
        </DetailCard>
      </div>

      <div className="mb-3">
        <DetailCard title={t('vacuumDetail.cards.deadTuples')} help={t('vacuumDetail.help.deadTuples')}>
          {data.length === 0 ? (
            <EmptyState title={t('vacuumDetail.empty.noSamples')} />
          ) : (
            <TimeSeries
              data={data}
              xKey="bucket"
              height={200}
              yFormatter={fmtCompact}
              tooltipFormatter={fmtCompact}
              xFormatter={(v) => fmtAxisTime(v, windowMinutes)}
              bands={bands}
              series={[
                { dataKey: 'dead', label: t('vacuumDetail.series.deadTuples'), colorIndex: 3 },
              ]}
            />
          )}
        </DetailCard>
      </div>
    </>
  );
}
