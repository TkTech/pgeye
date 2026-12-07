import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Play, RotateCcw } from 'lucide-react';

import { CardStack } from '@/components/common/CardStack';
import { DetailCard } from '@/components/common/DetailCard';
import { FormMessage } from '@/components/common/FormMessage';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';
import { PageHeader } from '@/components/common/PageHeader';
import { StatusBadge } from '@/components/common/StatusBadge';
import { useTimeRange } from '@/contexts/TimeRangeContext';
import { getIndexReplay, plannerCatalog, useListDatabases, useStatementDetail } from '@/lib/generated/collection/collection';
import { useGetTarget } from '@/lib/generated/targets/targets';
import type { PlannerCatalogOut } from '@/lib/generated/models';
import { PlanExplorer } from './planner/PlanExplorer';
import { SqlEditor } from './planner/SqlEditor';
import { RelationEditor } from './planner/RelationEditor';
import { PlannerWorker, hypotheticalIndexes, snapshot, type ExperimentIndex, type ExperimentRelation, type PlanResult, type Reference, type SourceSpan } from './planner/engine';

const versions = [19, 18, 17, 16, 15, 14];

interface Baseline {
  plan: PlanResult;
  sourceSql: string;
  asOf: number;
  catalog: PlannerCatalogOut;
  request: Record<string, unknown>;
}

interface AdvisorExperiment {
  version: number;
  base: Baseline;
  relations: ExperimentRelation[];
  scenario: PlanResult;
}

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
      const { catalog, change, sql } = capture;
      if (!catalog.version || database !== capture.database) throw new Error(t('recommendations.unavailable'));
      const asOf = Date.parse(capture.as_of);
      if (evidence && Date.parse(evidence) !== asOf) throw new Error(t('recommendations.updatedEvidence'));
      const worker = new PlannerWorker();
      signal.throwIfAborted();
      const stop = () => worker.stop();
      signal.addEventListener('abort', stop, { once: true });
      try {
        const request = { sql, mode: 'generic' };
        const plan = await worker.request<PlanResult>(catalog.version, { ...request, snapshot: snapshot(catalog.relations, catalog.settings, asOf) });
        const relations: ExperimentRelation[] = catalog.relations.map(r => {
          if (r.name !== capture.relation || r.schema_name !== capture.schema_name) return r;
          const indexes: ExperimentIndex[] = r.indexes.filter(i => !change.omit?.includes(i.name));
          if (change.create_sql) indexes.push({ name: change.index_name, columns: change.keys, definition: change.create_sql, candidate: true });
          return { ...r, indexes };
        });
        const scenario = await worker.request<PlanResult>(catalog.version, { ...request, snapshot: snapshot(relations, catalog.settings, asOf),
          hypothetical_indexes: hypotheticalIndexes(relations) });
        return { version: catalog.version, base: { plan, sourceSql: sql, asOf, catalog, request }, scenario, relations };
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
  return <Experiment key={JSON.stringify([targetId, fingerprint, database, recommendation, evidence])} initial={experiment.data}
    targetId={targetId} fingerprint={fingerprint ?? ''} database={database} />;
}

function Experiment({ targetId, fingerprint, database, initial }: { targetId: string; fingerprint: string; database: string; initial: AdvisorExperiment | undefined }) {
  const { t } = useTranslation();
  const { params } = useTimeRange('metrics');
  const target = useGetTarget(targetId).data;
  const dbs = useListDatabases(targetId, params).data;
  const statement = useStatementDetail(targetId, fingerprint, { ...params, ...(database && { database }) },
    { query: { enabled: !!fingerprint } });
  const [dbEdit, setDb] = useState<string>();
  const db = dbEdit ?? (database || statement.data?.databases[0]?.database || dbs?.items[0]?.database || '');
  const major = Number(target?.server_version?.match(/\b(\d+)(?=\.|\b|beta\d|rc\d|devel)/i)?.[1]);
  const [versionEdit, setVersion] = useState<number | undefined>(initial?.version);
  const version = versionEdit ?? (major || 19);
  const [kind, setKind] = useState<'sql' | 'explain'>('sql');
  const [sqlEdit, setSql] = useState<string | undefined>(initial?.base.sourceSql);
  const [observed, setObserved] = useState('');
  const [matchingSql, setMatchingSql] = useState<{ embedded: string | undefined; value: string }>();
  const embeddedSql = useMemo(() => {
    try {
      const parsed: unknown = JSON.parse(observed);
      const doc: unknown = Array.isArray(parsed) ? parsed[0] : parsed;
      if (!doc || typeof doc !== 'object' || !('Query Text' in doc)) return undefined;
      const query = doc['Query Text'];
      return typeof query === 'string' ? query : undefined;
    } catch { return undefined; }
  }, [observed]);
  const inputSql = sqlEdit ?? statement.data?.query_text ?? '';
  const replaySql = matchingSql && matchingSql.embedded === embeddedSql ? matchingSql.value : embeddedSql ?? inputSql;
  const sql = kind === 'explain' ? replaySql : inputSql;
  const [mode, setMode] = useState('generic');
  const [types, setTypes] = useState('');
  const [bindings, setBindings] = useState('');
  const [bindingError, setBindingError] = useState('');
  const bindingInput = useRef<HTMLInputElement>(null);
  const [base, setBase] = useState<Baseline | undefined>(initial?.base);
  const [relations, setRelations] = useState<ExperimentRelation[]>(initial?.relations ?? []);
  const [scenario, setScenario] = useState<PlanResult | undefined>(initial?.scenario);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [worker] = useState(() => new PlannerWorker());
  const token = useRef(0);
  const controller = useRef<AbortController>(undefined);
  useEffect(() => () => { token.current++; controller.current?.abort(); worker.stop(); }, [worker]);

  function invalidate() {
    token.current++;
    controller.current?.abort();
    if (busy) worker.stop();
    setBindingError('');
    setBusy(''); setError(''); setBase(undefined); setScenario(undefined); setRelations([]);
  }
  function showBindingError(message: string) {
    setBindingError(message);
    bindingInput.current?.focus();
  }
  function updateRelations(next: ExperimentRelation[]) {
    setScenario(undefined); setError(''); setRelations(next);
  }
  async function checkIndex(relation: ExperimentRelation, definition: string, original?: ExperimentIndex) {
    const id = ++token.current;
    setBusy(t('planner.checkingIndex'));
    try {
      const def = await worker.request<{ name: string; schema: string; table: string }>(version, { describe_index: definition });
      if (def.schema !== relation.schema_name || def.table !== relation.name) throw new Error(t('planner.wrongTable'));
      // Constraints belong to the captured index and cannot be recovered from CREATE INDEX.
      const index: ExperimentIndex = {
        name: def.name, columns: [], definition, candidate: !original || original.candidate === true,
        primary: original?.primary ?? false, immediate: original?.immediate ?? true,
      };
      const updated = relations.map(r => r === relation ? { ...r, indexes: [...r.indexes.filter(i => i !== original), index] } : r);
      await worker.request(version, { sql: 'SELECT 1', trace: false, snapshot: snapshot(updated, base?.catalog.settings ?? {}, base?.asOf),
        hypothetical_indexes: hypotheticalIndexes(updated) });
      if (token.current !== id) throw new DOMException('Planning canceled', 'AbortError');
      return index;
    } finally {
      if (token.current === id) setBusy('');
    }
  }
  async function run(whatIf: boolean) {
    const id = ++token.current;
    controller.current = new AbortController();
    setError('');
    try {
      if (whatIf && base) {
        setBusy(t('planner.replanning'));
        const plan = await worker.request<PlanResult>(version, {
          ...base.request, snapshot: snapshot(relations, base.catalog.settings, base.asOf), hypothetical_indexes: hypotheticalIndexes(relations),
        });
        if (token.current === id) setScenario(plan);
        return;
      }
      setBusy(t('planner.preparing'));
      const asOf = Date.now();
      const query = sql.trim();
      const imported = kind === 'explain' ? observed.trim() : '';
      const request: Record<string, unknown> = {
        sql: query, mode, ...(imported && { explain: imported }),
        parameter_types: types.trim() ? JSON.parse(types) : [],
      };
      if (mode === 'custom' && query) {
        const input = bindings.trim() || '[]';
        let values: unknown;
        try { values = JSON.parse(input); }
        catch { /* Invalid JSON and invalid array elements use the same field guidance. */ }
        if (!Array.isArray(values) || !values.every(v => v === null || ['number', 'string', 'boolean'].includes(typeof v))) {
          showBindingError(t('planner.invalidValues'));
          return;
        }
        // This is a validated, flat array. Send numeric tokens as PostgreSQL text
        // bindings so the JS number representation never changes a digit.
        const tokens = input.match(/"(?:\\.|[^"\\])*"|[^,\s[\]]+/g) ?? [];
        request.parameters = values.map((value: unknown, i) => typeof value === 'number' ? tokens[i] : value);
      }
      const importedPlan = imported ? await worker.request<PlanResult>(version, { explain: imported }) : undefined;
      const sourceSql = query || importedPlan?.explain[0]?.['Query Text'] || '';
      let catalog: PlannerCatalogOut = { version, relations: [], settings: {}, warnings: [] };
      let plan = importedPlan;
      try {
        if (query) {
          const refs = await worker.request<Reference[]>(version, { sql: query, references_only: true });
          if (token.current !== id) return;
          setBusy(t('planner.loadingCatalog'));
          catalog = await plannerCatalog(targetId, { database: db, references:
            [...new Map(refs.map(r => [JSON.stringify(r), { name: r.name, schema_name: r.schema ?? null }])).values()],
          }, { signal: controller.current.signal });
          if (token.current !== id) return;
          setBusy(t('planner.building'));
          plan = await worker.request<PlanResult>(version, { ...request, snapshot: snapshot(catalog.relations, catalog.settings, asOf) });
        }
      } catch (err) {
        if (!plan) throw err;
        catalog.warnings.push(t('planner.replayFailed', { reason: err instanceof Error ? err.message : String(err) }));
      }
      if (!plan || token.current !== id) return;
      if (plan.origin === 'observed' && sourceSql) {
        try { plan.source_spans = await worker.request<SourceSpan[]>(version, { sql: sourceSql, source_only: true }); }
        catch { catalog.warnings.push(t('planner.sourceUnavailable')); }
      }
      if (token.current !== id) return;
      setBase({ plan, catalog, request, sourceSql, asOf }); setRelations(catalog.relations); setScenario(undefined);
    } catch (err) {
      if (token.current !== id) return;
      const message = err instanceof Error ? err.message : String(err);
      const count = mode === 'custom' && /^expected (\d+) parameter values$/.exec(message);
      if (count) showBindingError(t('planner.valueCount', { count: Number(count[1]) }));
      else setError(message);
    } finally {
      if (token.current === id) setBusy('');
    }
  }
  const root = base?.plan.explain[0]?.Plan;
  const observedPlan = base?.plan.observed?.[0];
  const simulated = base?.plan.origin === 'simulated';
  const scenarioRoot = scenario?.explain[0]?.Plan;
  const delta = scenarioRoot && root ? (scenarioRoot['Total Cost'] ?? 0) - (root['Total Cost'] ?? 0) : null;
  const hasChanges = base && relations.some((rel, i) => rel !== base.catalog.relations[i] && JSON.stringify(rel) !== JSON.stringify(base.catalog.relations[i]));
  const warnings = [...new Set([...(base?.catalog.warnings ?? []), ...(scenario ?? base?.plan)?.warnings ?? []])];

  return <>
    <PageHeader title={<span className="d-inline-flex align-items-center gap-2">
      {t('planner.title')} <span className="d-inline-flex fs-6"><StatusBadge tone="info">{t('common.beta')}</StatusBadge></span>
    </span>} />
    <CardStack>
      <DetailCard title={t('planner.input')} actions={<div className="btn-group btn-group-sm">
        {(['sql', 'explain'] as const).map(k => <button key={k} type="button" aria-pressed={kind === k}
          className={'btn btn-outline-secondary' + (k === kind ? ' active' : '')}
          onClick={() => { if (k !== kind) { invalidate(); setKind(k); } }}>
          {k === 'sql' ? t('planner.sql') : t('planner.explain')}
        </button>)}
      </div>}>
        <form onSubmit={e => { e.preventDefault(); void run(false); }}>
          <div className="row g-3 mb-3">
            <label className="col-sm-5 small fw-semibold">{t('planner.database')}
              <select aria-label={t('planner.database')} className="form-select form-select-sm mt-1" value={db} onChange={e => { invalidate(); setDb(e.target.value); }}>
                {[...new Set([db, ...(dbs?.items ?? []).map(d => d.database)])].filter(Boolean).map(d => <option key={d}>{d}</option>)}
              </select>
            </label>
            <label className="col-sm-3 small fw-semibold">{t('planner.engine')}
              <select aria-label={t('planner.engine')} className="form-select form-select-sm mt-1" value={version} onChange={e => { invalidate(); setVersion(Number(e.target.value)); }}>
                {!versions.includes(version) && <option value={version}>{t('planner.unsupported', { version })}</option>}
                {versions.map(v => <option key={v} value={v}>{t('planner.engineVersion', { version: v })}{v === major ? ' · ' + t('planner.target') : ''}</option>)}
              </select>
            </label>
            <label className="col-sm-4 small fw-semibold">{t('planner.mode')}
              <select aria-label={t('planner.mode')} className="form-select form-select-sm mt-1" value={mode} onChange={e => { invalidate(); setMode(e.target.value); }}>
                <option value="generic">{t('planner.generic')}</option><option value="custom">{t('planner.custom')}</option>
              </select>
            </label>
          </div>
          {kind === 'explain' && <label className="small fw-semibold d-block mb-3">{t('planner.observed')}
            <textarea aria-label={t('planner.observed')} className="form-control font-mono mt-1" rows={5} spellCheck={false}
              value={observed} placeholder={t('planner.explainPlaceholder')} onChange={e => { invalidate(); setObserved(e.target.value); }} />
          </label>}
          <div>
            <div className="small fw-semibold">{kind === 'sql' ? t('planner.sql') : t('planner.matchingSql')}</div>
            <SqlEditor value={sql} target={targetId} database={db} onChange={value => { invalidate(); if (kind === 'explain') setMatchingSql({ embedded: embeddedSql, value }); else setSql(value); }} />
            <small className="text-secondary">{t('planner.completionHint')}</small>
          </div>
          {sql && <details className="small mt-2" open={mode === 'custom' || undefined}>
            <summary className="text-secondary">{t('planner.parameters')}</summary>
            <div className="row g-2 my-1">
              <label className="col-sm small">{t('planner.types')}
                <input aria-label={t('planner.types')} className="form-control form-control-sm font-mono" placeholder={t('planner.inferTypes')} value={types} onChange={e => { invalidate(); setTypes(e.target.value); }} />
              </label>
              {mode === 'custom' && <label className="col-sm small">{t('planner.values')}
                <input ref={bindingInput} aria-label={t('planner.values')} aria-describedby="planner-values-help"
                  aria-invalid={!!bindingError} className={'form-control form-control-sm font-mono' + (bindingError ? ' is-invalid' : '')}
                  value={bindings} onChange={e => { invalidate(); setBindings(e.target.value); }} />
                <small id="planner-values-help" className={bindingError ? 'invalid-feedback' : 'form-text'}>{bindingError || t('planner.valuesHint')}</small>
              </label>}
            </div>
          </details>}
          <div className="d-flex flex-wrap align-items-center gap-3 mt-3">
            <button type="submit" className="btn btn-primary btn-sm" disabled={!!busy || !versions.includes(version) || !(kind === 'sql' ? sql.trim() : observed.trim())}>
              <Play size={14} aria-hidden="true" /> {kind === 'explain' && !sql.trim() ? t('planner.inspect') : t('planner.build')}
            </button>
            <small className="text-secondary" role="status">{busy || t('planner.local')}</small>
          </div>
        </form>
      </DetailCard>
      <FormMessage msg={error ? { kind: 'err', text: error } : null} />
      {base && root && <>
        {simulated && relations.length > 0 && <DetailCard title={t('planner.inputs')} help={t('planner.inputsHelp')} bodyClassName="p-0">
          <fieldset disabled={!!busy} className="border-0 p-0 m-0">
            {relations.map((rel, i) => <RelationEditor key={JSON.stringify([rel.schema_name, rel.name])} value={rel} base={base.catalog.relations[i]!} target={targetId} database={db} check={checkIndex}
              onChange={next => updateRelations(relations.map((r, j) => i === j ? next : r))} />)}
            <div className="p-3 border-top d-flex gap-2">
              <button className="btn btn-primary btn-sm" disabled={!hasChanges} onClick={() => void run(true)}>{t('planner.runScenario')}</button>
              <button className="btn btn-outline-secondary btn-sm" disabled={!hasChanges} onClick={() => updateRelations(base.catalog.relations)}>
                <RotateCcw size={14} aria-hidden="true" /> {t('planner.reset')}
              </button>
            </div>
          </fieldset>
        </DetailCard>}
        <PlanExplorer key={scenario ? 'scenario' : 'baseline'} sql={base.sourceSql} spans={base.plan.source_spans}
          actions={<>
            {base.plan.version && <StatusBadge>{t('planner.engineVersion', { version: base.plan.version })}</StatusBadge>}
            {delta != null && <StatusBadge tone={delta < 0 ? 'success' : delta > 0 ? 'warning' : 'secondary'}>{t('planner.delta', { cost: delta.toLocaleString(undefined, { maximumFractionDigits: 2, signDisplay: 'exceptZero' }) })}</StatusBadge>}
          </>}
          plans={[
            ...(observedPlan ? [{ key: 'observed', title: t('planner.observed'), document: observedPlan }] : []),
            { key: 'baseline', title: simulated ? t('planner.baseline') : t('planner.observed'), document: base.plan.explain[0]!, result: base.plan },
            ...(scenarioRoot && scenario ? [{ key: 'scenario', title: t('planner.scenario'), document: scenario.explain[0]!, result: scenario }] : []),
          ]} />
        {!simulated && <p className="text-secondary small mb-0">{t('planner.observedHint')}</p>}
        {warnings.length > 0 && <details className="card"><summary className="card-header fw-semibold">{t('planner.assumptions', { count: warnings.length })}</summary>
          <ul className="small my-3 pe-3">{warnings.map(w => <li key={w}>{w}</li>)}</ul></details>}
      </>}
    </CardStack>
  </>;
}
