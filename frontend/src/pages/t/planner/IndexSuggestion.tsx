import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { PlannerWorker, quoteIdentifier, materializedRelations, scenarioSnapshot, type ExperimentIndex, type SnapshotContext, type ExperimentRelation, type PlanNode, type PlanResult } from './engine';
import type { Settings } from './settings';

function findNode(root: PlanNode, match: (n: PlanNode) => boolean): boolean {
  return match(root) || !!root.Plans?.some(n => findNode(n, match));
}

// Match selective equalities on filtered sequential scans. Each candidate
// must also improve the estimated cost of the complete query.
function candidates(plan: PlanResult, relations: ExperimentRelation[]) {
  const root = plan.explain[0]!.Plan;
  const scans = new Set<string>();
  function visit(n: PlanNode) {
    if (n['Node Type'] === 'Seq Scan' && n['Relation Name'] && n.Filter) scans.add(n['Relation Name']);
    n.Plans?.forEach(visit);
  }
  visit(root);
  if (!scans.size) return [];
  const columns = new Map<string, { relation: ExperimentRelation; column: string }>();
  const count = new Map<string, number>();
  for (const r of relations) count.set(r.name, (count.get(r.name) ?? 0) + 1);
  for (const r of relations) {
    if (!scans.has(r.name) || r.partition_by || r.partition_parent || count.get(r.name) !== 1) continue;
    for (const c of r.columns) {
      if (!r.indexes.some(i => i.columns[0] === c.name))
        columns.set(JSON.stringify([r.name, c.name]), { relation: r, column: c.name });
    }
  }
  const fractions = new Map<string, number>();
  for (const event of plan.trace) {
    if (event.kind !== 'estimator' || event.operator !== '=' || event.columns?.length !== 1 ||
        event.fraction == null || event.fraction > 0.1) continue;
    // Estimator events use PostgreSQL's quote_qualified_identifier output.
    const parts = /^("(?:""|[^"])*"|[^".]+)\.("(?:""|[^"])*"|[^".]+)$/.exec(event.columns[0]!);
    if (!parts) continue;
    const names = parts.slice(1).map(part => part.startsWith('"') ? part.slice(1, -1).replaceAll('""', '"') : part);
    const key = JSON.stringify(names);
    if (columns.has(key)) fractions.set(key, Math.min(event.fraction, fractions.get(key) ?? 1));
  }
  const names = new Set(relations.flatMap(r => [r.name, ...r.indexes.map(i => i.name)]));
  let name = 'query_lab_candidate';
  for (let suffix = 2; names.has(name); suffix++) name = 'query_lab_candidate_' + suffix;
  // Test the most selective candidates first. Each trial adds exactly one index.
  return [...fractions].sort((a, b) => a[1] - b[1]).slice(0, 3).map(([key]) => {
    const { relation, column } = columns.get(key)!;
    const definition = 'CREATE INDEX ' + quoteIdentifier(name) + ' ON ' + quoteIdentifier(relation.schema) + '.' + quoteIdentifier(relation.name) + ' (' + quoteIdentifier(column) + ')';
    const index: ExperimentIndex = { candidate: true, columns: [column], name, definition };
    return { relation, column, definition, index };
  });
}

export interface IndexTrial {
  title: string; definition: string; relations: ExperimentRelation[]; plan: PlanResult; cost: number;
}

// A saved plan has immutable inputs. Revisiting it can reuse every completed trial.
const evaluated = new WeakMap<PlanResult, IndexTrial[]>();

export function IndexSuggestion({ plan, context, relations, request, settings, overrides, version, accepted, disabled, apply }: {
  plan: PlanResult; context: SnapshotContext; relations: ExperimentRelation[]; request: object; settings: Settings; overrides: Settings;
  version: number; accepted: string[]; disabled: boolean; apply: (trial: IndexTrial) => void;
}) {
  const { t } = useTranslation();
  const [cached] = useState(() => evaluated.get(plan));
  const [results, setResults] = useState<IndexTrial[]>(cached ?? []);
  const [finished, setFinished] = useState(!!cached);
  const [failure, setFailure] = useState(false);
  const before = plan.explain[0]?.Plan['Total Cost'];
  useEffect(() => {
    if (cached) return;
    const worker = new PlannerWorker();
    const tested: IndexTrial[] = [];
    let failed = false;
    let active = true;
    async function check() {
      if (before == null) return;
      for (const { relation, column, definition, index } of candidates(plan, relations)) {
        if (!active) return;
        const tables = relations.map(r => r === relation ? { ...r, indexes: [...r.indexes, index] } : r);
        try {
          const proposed = await scenarioSnapshot(worker, version, relations, tables, { ...settings, ...overrides }, context);
          const next = await worker.request<PlanResult>(version, { ...request, snapshot: proposed, trace: true });
          const root = next.explain[0]!.Plan;
          if (active && root['Total Cost'] != null && root['Total Cost'] < before && findNode(root, n => n['Index Name'] === index.name)) {
            const trial = { title: t('lab.indexOn', { table: relation.name, column }), definition, relations: materializedRelations(proposed.relations ?? [], tables), plan: next, cost: root['Total Cost'] };
            tested.push(trial);
            setResults([...tested].sort((a, b) => a.cost - b.cost));
          }
        } catch { failed = true; if (active) setFailure(true); }
      }
    }
    void check().finally(() => {
      worker.stop();
      if (active) {
        if (!failed) evaluated.set(plan, tested.sort((a, b) => a.cost - b.cost));
        setFinished(true);
      }
    });
    return () => { active = false; worker.stop(); };
  }, [cached, plan, context, relations, request, settings, overrides, version, before, t]);
  const visible = results.filter(r => !accepted.includes(r.definition));
  return <>
    {visible.map(trial => <div key={trial.definition} className="pg-lab-recommendation">
      <strong>{trial.title}</strong>
      <p className="text-secondary my-1">{t('lab.testedIndex', { before: before?.toLocaleString() ?? '—', after: trial.cost.toLocaleString() })}</p>
      <details className="mb-2"><summary>{t('planner.indexSql')}</summary><pre className="pg-plan-source mt-1"><code><HighlightedSql text={trial.definition} /></code></pre></details>
      <button type="button" className="btn btn-primary btn-sm" disabled={disabled} onClick={() => apply(trial)}>{t('lab.tryIndex')}</button>
    </div>)}
    {(!finished || !visible.length || failure) && <p className="small text-secondary m-0 p-3" role="status">
      {!finished ? t('lab.checkingSuggestions') : failure ? t('lab.suggestionUnavailable') : t('lab.noSuggestions')}
    </p>}
  </>;
}
