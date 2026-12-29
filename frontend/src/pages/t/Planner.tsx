import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { ApiError } from '@/lib/fetcher';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { getIndexReplay, plannerCatalog, usePlannerDatabases, useStatementDetail } from '@/lib/generated/collection/collection';
import { useGetTarget } from '@/lib/generated/targets/targets';
import { Experiment, type AdvisorExperiment } from './planner/Experiment';
import { PlannerWorker, labCatalog, materializedRelations, scenarioSnapshot, snapshot, type ExperimentIndex, type ExperimentRelation, type PlanResult } from './planner/engine';

export default function PlannerPage() {
  const { targetId = '', fingerprint } = useParams();
  const [search] = useSearchParams();
  const database = search.get('db') || '';
  const { t } = useTranslation();
  const recommendation = search.get('recommendation');
  const evidence = search.get('evidence');
  const experiment = useQuery({
    queryKey: ['recommendation-replay', targetId, recommendation, fingerprint, database, evidence],
    enabled: !!recommendation && !!fingerprint, retry: false, staleTime: 300_000,
    queryFn: async ({ signal }): Promise<AdvisorExperiment> => {
      const capture = await getIndexReplay(targetId, recommendation!, fingerprint!, { signal });
      const { change, sql } = capture;
      const catalog = labCatalog(capture.catalog);
      const version = catalog.context.version;
      if (!version || database !== capture.database) throw new Error(t('recommendations.unavailable'));
      const asOf = Date.parse(capture.as_of);
      if (evidence && Date.parse(evidence) !== asOf) throw new Error(t('recommendations.updatedEvidence'));
      // Older recommendation evidence stores its timestamp alongside the catalog.
      catalog.context.as_of_unix_ms ??= asOf;
      const worker = new PlannerWorker();
      signal.throwIfAborted();
      const stop = () => worker.stop();
      signal.addEventListener('abort', stop, { once: true });
      try {
        const request = { sql, mode: 'generic' };
        const plan = await worker.request<PlanResult>(version, { ...request, snapshot: snapshot(catalog.relations, catalog.settings, catalog.context) });
        const relations: ExperimentRelation[] = catalog.relations.map(r => {
          if (r.name !== capture.table.name || r.schema !== capture.table.schema) return r;
          const indexes: ExperimentIndex[] = r.indexes.filter(i => !change.omit?.includes(i.name));
          if (change.create_sql) indexes.push({ name: change.index_name, columns: change.keys, definition: change.create_sql });
          return { ...r, indexes };
        });
        const proposed = await scenarioSnapshot(worker, version, catalog.relations, relations, catalog.settings, catalog.context);
        const scenario = await worker.request<PlanResult>(version, { ...request, snapshot: proposed });
        return { version, base: { plan, sourceSql: sql, catalog, request }, scenario, relations: materializedRelations(proposed.relations ?? [], relations) };
      } finally { signal.removeEventListener('abort', stop); stop(); }
    },
  });
  if (recommendation && fingerprint && !experiment.data) {
    if (experiment.isError) return <>
      <RetryMessage text={experiment.error.message} onRetry={() => void experiment.refetch()} />
      <Link to={`/t/${targetId}/indexes/recommendations/${recommendation}`}>{t('recommendations.viewRecommendation')}</Link>
    </>;
    return <Spinner label={t('recommendations.replaying')} />;
  }
  return <TargetExperiment key={JSON.stringify([targetId, fingerprint, database, recommendation, evidence])} initial={experiment.data}
    targetId={targetId} fingerprint={fingerprint ?? ''} database={database} />;
}

function TargetExperiment({ targetId, fingerprint, database, initial }: { targetId: string; fingerprint: string; database: string; initial: AdvisorExperiment | undefined }) {
  const { t } = useTranslation();
  const { params } = useTimeRange('metrics');
  const target = useGetTarget(targetId);
  const dbs = usePlannerDatabases(targetId);
  const statement = useStatementDetail(targetId, fingerprint, { ...params, ...(database && { database }) },
    { query: { enabled: !!fingerprint } });
  const [dbEdit, setDb] = useState<string>();
  const db = dbEdit ?? (database || statement.data?.databases[0]?.database || dbs.data?.[0]?.database || '');
  const major = Number(target.data?.server_version?.match(/\b(\d+)(?=\.|\b|beta\d|rc\d|devel)/i)?.[1]);
  if (dbs.isError && !dbs.data) return <RetryMessage text={t('lab.catalogLoadError')} onRetry={() => void dbs.refetch()} />;
  if (fingerprint && !initial) {
    if (statement.isPending || dbs.isPending || target.isPending) return <Spinner label={t('planner.preparing')} />;
    if (statement.isError && !statement.data && !(statement.error instanceof ApiError && statement.error.status === 404)) return <RetryMessage text={statement.error instanceof Error ? statement.error.message : t('common.loadFailed')}
      onRetry={() => void statement.refetch()} />;
  }
  return <Experiment autoPlan={!!fingerprint && !!statement.data?.query_text?.trim()} major={major}
    target={{ targetId, db, databases: dbs.data ?? [], onDatabase: setDb, loadCatalog: async (refs, searchPath, signal) => labCatalog(await plannerCatalog(targetId, {
      database: db, search_path: searchPath || null,
      references: [...new Map(refs.map(r => [JSON.stringify(r), r])).values()],
    }, { signal })) }} statementSql={statement.data?.query_text ?? undefined} initial={initial} />;
}
