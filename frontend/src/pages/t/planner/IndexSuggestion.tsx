import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { PlannerWorker, materializedRelations, scenarioSnapshot, type SnapshotContext, type ExperimentRelation, type PlanNode, type PlanResult } from './engine';
import { indexCandidates } from './indexCandidates';
import type { Settings } from './settings';

function findNode(root: PlanNode, match: (n: PlanNode) => boolean): boolean {
  return match(root) || !!root.Plans?.some(n => findNode(n, match));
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
      for (const { relation, column, definition, index } of indexCandidates(plan, relations)) {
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
