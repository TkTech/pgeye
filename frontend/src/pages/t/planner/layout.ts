import type { PlanNode, SourceSpan } from './engine';

export const cardWidth = 192;
export const cardHeight = 66;
const column = cardWidth + 22;
const row = cardHeight + 25;
const margin = 16;

export interface Operation {
  id: string;
  node: PlanNode;
  parent?: Operation;
  children: Operation[];
  depth: number;
  x: number;
  y: number;
  start: number;
  width: number;
}

export type Metric = 'cost' | 'time';
export const executionTime = (node: PlanNode) => typeof node['Actual Total Time'] === 'number'
  ? node['Actual Total Time'] * (node['Actual Loops'] ?? 1) : undefined;

export function planLayout(root: PlanNode, metric: Metric) {
  const operations: Operation[] = [];
  let leaves = 0;
  let levels = 1;
  function visit(node: PlanNode, id: string, depth: number, parent?: Operation): Operation {
    const op: Operation = { node, id, depth, ...(parent && { parent }), children: [], x: 0,
      y: margin + depth * row, start: 0, width: 1 };
    operations.push(op);
    levels = Math.max(levels, depth + 1);
    op.children = (node.Plans ?? []).map((child, i) => visit(child, id + '.' + i, depth + 1, op));
    const first = op.children[0];
    const last = op.children.at(-1);
    op.x = first && last ? (first.x + last.x) / 2 : margin + leaves++ * column;
    return op;
  }
  const tree = visit(root, '0', 0);
  const weight = (op: Operation) => Math.max(0, metric === 'time'
    ? executionTime(op.node) ?? 0 : op.node['Total Cost'] ?? 0);
  function distribute(op: Operation) {
    const sum = op.children.reduce((total, c) => total + weight(c), 0);
    const extent = Math.max(sum, weight(op));
    let start = op.start;
    for (const child of op.children) {
      child.start = start;
      child.width = op.width * (extent ? weight(child) / extent : 1 / op.children.length);
      start += child.width;
      distribute(child);
    }
  }
  distribute(tree);
  return { operations, levels, width: margin * 2 + leaves * column - 22,
    height: margin * 2 + levels * row - 25 };
}

// Postgres reports byte offsets in the original UTF-8 SQL. Browser string
// offsets count UTF-16 code units, including both halves of a surrogate pair.
export function sourceRanges(sql: string, spans: SourceSpan[]) {
  const offsets = new Map<number, number>([[0, 0]]);
  let bytes = 0;
  let units = 0;
  for (const char of sql) {
    const point = char.codePointAt(0)!;
    bytes += point < 128 ? 1 : point < 2048 ? 2 : point < 65536 ? 3 : 4;
    units += char.length;
    offsets.set(bytes, units);
  }
  return spans.flatMap(span => {
    const start = offsets.get(span.start);
    const end = offsets.get(span.end);
    return start != null && end != null && end > start
      ? [{ ...span, start, end, text: sql.slice(start, end) }] : [];
  });
}

type Range = ReturnType<typeof sourceRanges>[number];

function keyWords(expr: unknown): string[] {
  const text = Array.isArray(expr) ? expr.join(' ') : typeof expr === 'string' ? expr : '';
  return [...text.matchAll(/(?:^|[^\w.])(?:[\w"]+\.)?("(?:""|[^"])+"|[a-z_][\w$]*)/gi)]
    .map(m => m[1]!.replace(/^"|"$/g, '').toLowerCase())
    .filter(w => !['and', 'or', 'desc', 'asc', 'nulls', 'first', 'last'].includes(w));
}

export function relatedRanges(op: Operation, ranges: Range[]) {
  const node = op.node;
  const unique = (candidates: Range[]) => candidates.length === 1 ? candidates : [];
  const type = node['Node Type'];
  const relation = node['Relation Name'] ?? node['CTE Name'];
  const alias = node.Alias;
  const matches = unique(ranges.filter(s => s.kind === 'relation' &&
    (s.name === relation || (alias && s.alias === alias && !relation)) &&
    (!node.Schema || !s.schema || node.Schema === s.schema) && (!alias || s.alias === alias)));
  function clause(kind: string, expr?: unknown) {
    const keys = keyWords(expr);
    return unique(ranges.filter(s => s.kind === kind && keys.every(k =>
      keyWords(s.text).includes(k) || s.text.toLowerCase().includes('"' + k + '"'))));
  }
  const predicate = node['Index Cond'] ?? node.Filter ?? node['Recheck Cond'];
  if (matches.length && predicate) {
    const owners = ranges.filter(s => s.kind === 'relation');
    if (owners.length === 1) matches.push(...clause('filter', predicate));
  }
  if (matches.length) return matches;
  if (type === 'Limit') return [...clause('limit'), ...clause('offset')];
  if (type.includes('Sort') && node['Sort Key']) return clause('order', node['Sort Key']);
  if (node['Group Key']) return clause('group', node['Group Key']);
  if (node['Hash Cond'] || node['Merge Cond'] || node['Join Filter']) {
    return clause('join', node['Hash Cond'] ?? node['Merge Cond'] ?? node['Join Filter']);
  }
  if (type === 'Aggregate' || type === 'Result') return clause('projection');
  return [];
}

export function operationFamily(node: PlanNode) {
  const type = node['Node Type'];
  if (/scan/i.test(type)) return 'scan';
  if (/join|loop/i.test(type)) return 'join';
  if (/sort|group|agg|unique|window/i.test(type)) return 'shape';
  return 'flow';
}
