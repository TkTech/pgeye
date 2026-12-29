import type { PlanNode } from './engine';

function operation(node: PlanNode, other?: PlanNode) {
  const schema = other?.['Text Format'] && !other.Schema ? undefined : node.Schema;
  return [node['Node Type'], node['Index Name'], [schema, node['Relation Name']].filter(Boolean).join('.'),
    node.Alias && node.Alias !== node['Relation Name'] ? node.Alias : undefined].filter(Boolean).join(' · ');
}

// PostgreSQL spells these clauses out in text EXPLAIN whenever they are present.
const textClauses = new Set(['Sort Key', 'Presorted Key', 'Group Key', 'Grouping Sets', 'Index Cond', 'Recheck Cond', 'Filter', 'Join Filter', 'Hash Cond', 'Merge Cond']);
const properties = ['Operation', 'Strategy', 'Scan Direction', 'CTE Name', 'Join Type', 'Partial Mode', 'Parallel Aware', 'Workers Planned', 'Disabled',
  'Parent Relationship', ...textClauses];

export type PlanChange = string | { operation: string; property: string; before: unknown; after: unknown };

export function planChanges(before: PlanNode, after: PlanNode): PlanChange[] {
  const changes: PlanChange[] = [];
  function compare(left?: PlanNode, right?: PlanNode) {
    if (!left || !right) {
      if (left) changes.push('− ' + operation(left));
      if (right) changes.push('+ ' + operation(right));
      return;
    }
    const from = operation(left, right), to = operation(right, left);
    if (from !== to) changes.push(from + ' → ' + to);
    else for (const key of properties) {
      if (!textClauses.has(key) && ((left['Text Format'] && left[key] === undefined) || (right['Text Format'] && right[key] === undefined))) continue;
      if (JSON.stringify(left[key]) !== JSON.stringify(right[key]))
        changes.push({ operation: to, property: key, before: left[key], after: right[key] });
    }
    const count = Math.max(left.Plans?.length ?? 0, right.Plans?.length ?? 0);
    for (let i = 0; i < count; i++) compare(left.Plans?.[i], right.Plans?.[i]);
  }
  compare(before, after);
  return changes;
}
