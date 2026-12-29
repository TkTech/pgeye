import { HighlightedSql } from '@/components/common/HighlightedSql';
import type { PlanChange } from './planChanges';

// EXPLAIN uses these fields for SQL expressions or lists of expressions.
const expressions = new Set([
  'Output', 'Filter', 'One-Time Filter', 'Join Filter', 'Conflict Filter', 'Run Condition',
  'Index Cond', 'Recheck Cond', 'TID Cond', 'Hash Cond', 'Merge Cond',
  'Sort Key', 'Presorted Key', 'Group Key', 'Hash Key', 'Cache Key', 'Order By',
  'Partition By', 'Window Order By', 'Sampling Parameters', 'Repeatable Seed',
  'Function Call', 'Table Function Call', 'Remote SQL',
]);

export function PlanProperty({ name, value }: { name: string; value: unknown }) {
  if (expressions.has(name)) {
    if (typeof value === 'string') return <HighlightedSql text={value} />;
    if (Array.isArray(value) && value.every(v => typeof v === 'string'))
      return <HighlightedSql text={value.join(', ')} />;
  }
  if (value === undefined) return '—';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

export function PlanChangeDetail({ change }: { change: PlanChange }) {
  if (typeof change === 'string') return change;
  return <>{change.operation} · {change.property}: <PlanProperty name={change.property} value={change.before} />
    {' → '}<PlanProperty name={change.property} value={change.after} /></>;
}
