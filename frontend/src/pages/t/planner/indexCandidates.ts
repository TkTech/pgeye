import { quoteIdentifier, tableName, type ExperimentIndex, type ExperimentRelation, type PlanNode, type PlanResult } from './engine.ts';

export function indexCandidates(plan: PlanResult, relations: ExperimentRelation[]) {
  const root = plan.explain[0]!.Plan;
  const scans = new Set<string>();
  function visit(n: PlanNode) {
    if (n['Node Type'] === 'Seq Scan' && n['Relation Name'] && typeof n.Schema === 'string' && n.Filter) scans.add(tableName(n.Schema, n['Relation Name']));
    n.Plans?.forEach(visit);
  }
  visit(root);
  if (!scans.size) return [];
  const tables = new Map(relations.filter(r => !r.partition_by && !r.partition_parent && scans.has(tableName(r.schema, r.name)))
    .map(r => [tableName(r.schema, r.name), r]));
  const candidates = new Map<string, { relation: ExperimentRelation; column: string; fraction: number }>();
  for (const event of plan.trace) {
    if (event.kind !== 'estimator' || event.operator !== '=' || event.columns?.length !== 1 ||
        event.fraction == null || event.fraction > 0.1) continue;
    const ref = event.columns[0]!;
    if (ref.equality_indexed) continue;
    const relation = tables.get(tableName(ref.schema, ref.table));
    if (!relation) continue;
    const key = JSON.stringify([ref.schema, ref.table, ref.name]);
    if (event.fraction < (candidates.get(key)?.fraction ?? Infinity))
      candidates.set(key, { relation, column: ref.name, fraction: event.fraction });
  }
  const names = new Set(relations.flatMap(r => [r.name, ...r.indexes.map(i => i.name)]));
  let name = 'query_lab_candidate';
  for (let suffix = 2; names.has(name); suffix++) name = 'query_lab_candidate_' + suffix;
  return [...candidates.values()].sort((a, b) => a.fraction - b.fraction).slice(0, 3).map(({ relation, column }) => {
    const definition = 'CREATE INDEX ' + quoteIdentifier(name) + ' ON ' + quoteIdentifier(relation.schema) + '.' + quoteIdentifier(relation.name) + ' (' + quoteIdentifier(column) + ')';
    const index: ExperimentIndex = { columns: [column], name, definition };
    return { relation, column, definition, index };
  });
}
