import type { TFunction } from 'i18next';
import { sameCatalogValue as same, type ExperimentRelation, type ExplainDocument, type PlanResult } from './engine';
import { displaySetting, pathPenaltySetting, plannerSettings, type Settings } from './settings';

export interface Inputs {
  relations: ExperimentRelation[];
  overrides: Settings;
}

export interface Variation extends Inputs {
  id: number;
  title: string;
  parent?: number;
  document: ExplainDocument;
  result?: PlanResult | undefined;
  // Identifies the recommendation already tried on this particular parent plan.
  recommendation?: string;
}

export const BASELINE = 0;
export const OBSERVED = -1;
export const noOverrides: Settings = {};

export function sameInputs(a: Inputs, b: Inputs) {
  return same(a.relations, b.relations) && same(a.overrides, b.overrides);
}

export function describeEdits(before: Inputs, after: Inputs, t: TFunction) {
  const edits: string[] = [];
  for (const key of new Set([...Object.keys(before.overrides), ...Object.keys(after.overrides)])) {
    if (before.overrides[key] !== after.overrides[key]) edits.push(key + ' = ' + (after.overrides[key] ?? t('lab.originalValue')));
  }
  after.relations.forEach((rel, i) => {
    const old = before.relations[i];
    if (!old || same(old, rel)) return;
    const table = rel.schema + '.' + rel.name;
    if (rel.rows !== old.rows) {
      const value = rel.rows?.toLocaleString() ?? '—';
      edits.push(rel.pages !== old.pages && rel.pages != null
        ? t('lab.rowPageTrial', { table, value, pages: rel.pages.toLocaleString() }) : t('lab.rowTrial', { table, value }));
    }
    for (const idx of rel.indexes) {
      if (!same(idx, old.indexes.find(other => other.name === idx.name))) edits.push(idx.name);
    }
    for (const idx of old.indexes) {
      if (!rel.indexes.some(other => other.name === idx.name)) edits.push(t('lab.withoutIndex', { index: idx.name }));
    }
    if (rel.rows === old.rows && (rel.pages !== old.pages || rel.all_visible_pages !== old.all_visible_pages || !same(rel.columns, old.columns)))
      edits.push(t('lab.tableEstimates', { table }));
  });
  if (edits.length > 1) return t('lab.otherEdits', { first: edits[0]!, count: edits.length - 1 });
  return edits[0] ?? t('planner.scenario');
}

export function costComparison(variation: Variation, baseline: PlanResult, settings: Settings, version: number, t: TFunction) {
  if (variation.id <= BASELINE) return;
  const defaults = plannerSettings(version);
  const changed = Object.keys(variation.overrides).filter(key =>
    displaySetting(version, key, variation.overrides[key]!) !== displaySetting(version, key, settings[key] ?? defaults[key]?.initial ?? ''));
  if (changed.some(key => key.endsWith('_cost'))) return { text: t('lab.costScale'), tone: 'secondary' } as const;
  if (changed.some(key => pathPenaltySetting(key, version))) return { text: t('lab.penaltyLabel'), tone: 'secondary' } as const;
  const cost = variation.document.Plan['Total Cost'], original = baseline.explain[0]?.Plan['Total Cost'];
  if (cost == null || original == null) return;
  const delta = cost - original;
  return { text: t('planner.delta', { cost: delta.toLocaleString(undefined, { maximumFractionDigits: 2, signDisplay: 'exceptZero' }) }),
    tone: delta < 0 ? 'success' : delta > 0 ? 'warning' : 'secondary' } as const;
}
