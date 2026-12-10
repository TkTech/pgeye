import type { PlanNode } from './engine';

function operation(node: PlanNode) {
  return [node['Node Type'], node['Index Name'], [node.Schema, node['Relation Name']].filter(Boolean).join('.'),
    node.Alias && node.Alias !== node['Relation Name'] ? node.Alias : undefined].filter(Boolean).join(' · ');
}

const properties = ['Operation', 'Strategy', 'Scan Direction', 'CTE Name', 'Join Type', 'Partial Mode', 'Parallel Aware', 'Workers Planned', 'Disabled',
  'Parent Relationship', 'Sort Key', 'Presorted Key', 'Group Key', 'Index Cond', 'Filter', 'Join Filter', 'Hash Cond', 'Merge Cond'];

export type PlanChange = string | { operation: string; property: string; before: unknown; after: unknown };

export function planChanges(before: PlanNode, after: PlanNode): PlanChange[] {
  const changes: PlanChange[] = [];
  function compare(left?: PlanNode, right?: PlanNode) {
    if (!left || !right) {
      if (left) changes.push('− ' + operation(left));
      if (right) changes.push('+ ' + operation(right));
      return;
    }
    const from = operation(left), to = operation(right);
    if (from !== to) changes.push(from + ' → ' + to);
    else for (const key of properties) {
      if (JSON.stringify(left[key]) !== JSON.stringify(right[key]))
        changes.push({ operation: to, property: key, before: left[key], after: right[key] });
    }
    const count = Math.max(left.Plans?.length ?? 0, right.Plans?.length ?? 0);
    for (let i = 0; i < count; i++) compare(left.Plans?.[i], right.Plans?.[i]);
  }
  compare(before, after);
  return changes;
}
