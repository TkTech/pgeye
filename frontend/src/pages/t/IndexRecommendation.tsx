import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { CardStack } from '@/components/common/CardStack';
import { CopyButton } from '@/components/common/CopyButton';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { PageHeader } from '@/components/common/PageHeader';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';
import { QueryLink } from '@/components/queries/QueryLink';
import { fmtCost, fmtInt, fmtMs, fmtSpan } from '@/lib/format';
import { useGetIndexRecommendation } from '@/lib/generated/collection/collection';
import type { IndexRecommendationDetail, QueryEvidence } from '@/lib/generated/models';
import { useSorted } from '@/lib/sort';
import { ActionBadge } from './indexes/RecommendationsCard';

const sorts = {
  calls: (q: QueryEvidence) => q.calls, before: (q: QueryEvidence) => q.before, after: (q: QueryEvidence) => q.after,
  observed: (q: QueryEvidence) => q.calls ? q.runtime_ms / q.calls : null,
};

export default function IndexRecommendation() {
  const { t } = useTranslation();
  const { targetId = '', recommendationId = '' } = useParams();
  const report = useGetIndexRecommendation(targetId, recommendationId);
  if (report.isError) return <RetryMessage text={t('recommendations.unavailable')} onRetry={() => void report.refetch()} />;
  if (!report.data) return <Spinner label={t('common.loading')} />;
  return <Recommendation target={targetId} data={report.data} />;
}

function Recommendation({ target, data }: { target: string; data: IndexRecommendationDetail }) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState>();
  const rows = useSorted([...data.queries].sort((a, b) =>
    (b.before - b.after) * b.calls - (a.before - a.after) * a.calls), sort, sorts);
  const columns: Column<QueryEvidence>[] = [
    { id: 'statement', header: t('recommendations.statement'), cell: q =>
      <QueryLink targetId={target} database={data.database} fingerprint={q.fingerprint} sql={q.sql} /> },
    { id: 'calls', header: t('recommendations.calls'), numeric: true, sortable: true, cell: q => fmtInt(q.calls) },
    { id: 'observed', header: t('recommendations.observed'), numeric: true, sortable: true, cell: q => fmtMs(sorts.observed(q)) },
    { id: 'before', header: t('recommendations.before'), numeric: true, sortable: true, cell: q => fmtCost(q.before) },
    { id: 'after', header: t('recommendations.after'), numeric: true, sortable: true, cell: q =>
      <span className={q.after < q.before ? 'text-success-emphasis' : undefined}>{fmtCost(q.after)}</span> },
    { id: 'inspect', header: t('planner.title'), cell: q =>
      <Link className="btn btn-sm btn-outline-secondary" to={`/t/${target}/queries/${q.fingerprint}/planner?` +
        new URLSearchParams({ db: data.database, recommendation: data.id, evidence: data.until })}>{t('recommendations.inspect')}</Link> },
  ];
  const { change } = data;
  return <>
    <PageHeader title={t('recommendations.detailTitle', { table: data.relation })} />
    <CardStack>
      <DetailCard title={t('recommendations.proposedChange')} actions={<>
        <span className="small font-mono text-secondary text-break">{data.database}.{data.schema_name}.{data.relation}</span>
        <ActionBadge action={change.action} />
      </>}>
        <p className="fw-medium mb-2">{data.summary}</p>
        <div className="alert alert-info py-2 px-3 small">{t('recommendations.stagingCaution')}</div>
        {data.status !== 'open' && <p className="small text-secondary">{t('recommendations.historical')}</p>}
        {change.partitioned && <p className="small">{t('recommendations.partitionBuild')}</p>}
        <div className="d-grid gap-1">{data.commands.map(sql =>
          <div key={sql} className="pg-recommendation-sql"><pre><HighlightedSql text={sql} /></pre><CopyButton text={sql} /></div>
        )}</div>
        {change.omit?.length ? <p className="mt-2 mb-0 small text-secondary">{t('recommendations.dropNote')}</p> : null}
      </DetailCard>
      <DetailCard title={t('recommendations.impact')} bodyClassName="p-0" help={t('recommendations.costHelp')}>
        <div className="px-3 py-2 small d-flex align-items-center flex-wrap gap-3 border-bottom">
          <strong>{t('recommendations.coverage', { replayed: data.queries.length, total: data.total_queries })}</strong>
          <span>{t('recommendations.coveredCalls', { calls: fmtInt(rows.reduce((sum,q) => sum + q.calls, 0)), total: fmtInt(data.total_calls) })}</span>
          <span className="text-secondary">{t('recommendations.period', { span: fmtSpan(Date.parse(data.since), Date.parse(data.until)) })}</span>
        </div>
        {!!data.unattributed_queries && <p className="px-3 py-2 mb-0 small border-bottom">
          {t('recommendations.attributionGap', { count: data.unattributed_queries, calls: fmtInt(data.unattributed_calls ?? 0) })}
        </p>}
        <DataTable rows={rows} columns={columns} rowKey={q => q.fingerprint} caption={t('recommendations.impact')} sort={sort} onSortChange={setSort} />
      </DetailCard>
      {data.warnings.length > 0 && <details className="card px-3 py-2 small">
        <summary>{t('recommendations.plannerNotes', { version: data.version })}</summary>
        <ul className="mt-2 mb-0">{data.warnings.map(w => <li key={w}>{w}</li>)}</ul>
      </details>}
    </CardStack>
  </>;
}
