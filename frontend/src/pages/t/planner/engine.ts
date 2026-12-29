import { t } from 'i18next';
import type { CatalogIndex, IndexDefinition, PlannerCatalogOut, Relation, Snapshot } from '@/lib/generated/models';

export interface PlanNode {
  'Node Type': string;
  'Relation Name'?: string;
  'Index Name'?: string;
  'Total Cost'?: number;
  'Startup Cost'?: number;
  'Plan Rows'?: number;
  'Actual Rows'?: number;
  'Actual Loops'?: number;
  Plans?: PlanNode[];
  [key: string]: unknown;
}
export interface TraceEvent {
  query_block?: number;
  kind: 'relation' | 'path' | 'selectivity' | 'estimator' | 'comparison';
  group?: number;
  alternative_index?: string;
  order_keys?: number;
  alternative_order_keys?: number;
  required_outer?: number;
  alternative_required_outer?: number;
  alternative?: string;
  alternative_cost?: number;
  alternative_startup_cost?: number;
  partial?: boolean;
  function?: string;
  columns?: { relation_number: number; schema: string; table: string; name: string; equality_indexed?: boolean }[];
  number?: number;
  name?: string;
  path?: string;
  relations?: number[];
  decision?: string;
  fraction?: number;
  operator?: string;
  rows?: number;
  index?: string;
  startup_cost?: number;
  total_cost?: number;
}
export interface SourceSpan {
  start: number;
  end: number;
  kind: string;
  name?: string;
  alias?: string;
  schema?: string;
}
export interface ExplainDocument {
  Plan: PlanNode;
  'Query Text'?: string;
  'Planning Time'?: number;
  'Execution Time'?: number;
  Settings?: Record<string, unknown>;
}
export interface PlanResult {
  source_spans?: SourceSpan[];
  origin: 'observed' | 'simulated';
  version?: string;
  explain: ExplainDocument[];
  observed?: ExplainDocument[] | null;
  trace: TraceEvent[];
  trace_truncated?: boolean;
  warnings: string[];
}
export type { PlannerReference as Reference } from '@/lib/generated/models';
export const indexSizeKeys = ['rows', 'pages', 'tree_height'] as const;
export type ExperimentIndex = CatalogIndex & Partial<IndexDefinition>;
export type ExperimentRelation = Omit<Relation, 'indexes'> & {
  schema: string;
  rows: number | null;
  pages: number | null;
  catalog_pages: number | null;
  catalog_tuples: number | null;
  all_visible_pages: number | null;
  indexes: ExperimentIndex[];
};

export function resizeRelation(value: ExperimentRelation, rows: number | null, pages?: number | null): ExperimentRelation {
  const resized = { ...value, rows, catalog_tuples: null, catalog_pages: null };
  if (pages === undefined) return resized;
  const visible = value.all_visible_pages;
  return { ...resized, pages,
    all_visible_pages: visible == null || pages == null ? visible : Math.min(visible, pages) };
}

export function resizeRows(value: ExperimentRelation, rows: number | null, scaleFrom?: ExperimentRelation): ExperimentRelation {
  if (!scaleFrom || rows == null) return resizeRelation(value, rows);
  // Without a measured density, let the planner estimate the new heap size.
  if (scaleFrom.rows === 0 && rows > 0)
    return { ...resizeRelation(value, rows, null), all_visible_pages: null };
  if (!scaleFrom.rows || scaleFrom.pages == null) return resizeRelation(value, rows);
  const factor = rows / scaleFrom.rows;
  const pages = Math.ceil(scaleFrom.pages * factor);
  return { ...resizeRelation(value, rows, pages), all_visible_pages: scaleFrom.all_visible_pages == null ? null
    : Math.min(pages, Math.ceil(scaleFrom.all_visible_pages * factor)) };
}

// Optional catalog fields can be null or absent, and PostgreSQL JSONB reorders object keys.
export function sameCatalogValue(left: unknown, right: unknown): boolean {
  if (left === right || (left == null && right == null)) return true;
  if (Array.isArray(left) || Array.isArray(right))
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length
      && left.every((value, i) => sameCatalogValue(value, right[i]));
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
  const a = left as Record<string, unknown>, b = right as Record<string, unknown>;
  return Object.keys(a).every(k => sameCatalogValue(a[k], b[k]))
    && Object.keys(b).every(k => b[k] == null || Object.hasOwn(a, k));
}

export type SnapshotContext = Omit<Snapshot, 'relations' | 'settings'>;

export function snapshot(relations: ExperimentRelation[], settings: Record<string, string>, context: SnapshotContext = {}): Snapshot {
  return { format: 1, ...context, settings, relations };
}

export interface LabCatalog {
  context: SnapshotContext;
  relations: ExperimentRelation[];
  settings: Record<string, string>;
  warnings: string[];
}

export function labCatalog({ snapshot, warnings }: PlannerCatalogOut): LabCatalog {
  const { relations, settings, ...context } = snapshot;
  return { context, settings: settings ?? {}, relations: materializedRelations(relations ?? []), warnings };
}

export async function applyPrelude(worker: PlannerWorker, version: number, ddl: string, catalog: LabCatalog) {
  const result = await worker.request<Snapshot>(version, { apply: ddl, snapshot: snapshot(catalog.relations, catalog.settings, catalog.context) });
  return materializedRelations(result.relations ?? [], catalog.relations);
}

export const tableName = (schema: string, name: string) => JSON.stringify([schema, name]);

export function materializedRelations(relations: Relation[], previous: ExperimentRelation[] = []): ExperimentRelation[] {
  const byName = new Map(previous.map(r => [tableName(r.schema, r.name), r]));
  return relations.map(r => {
    const schema = r.schema ?? 'public';
    const original = byName.get(tableName(schema, r.name));
    return { ...r, schema, rows: r.rows ?? null, pages: r.pages ?? null, catalog_pages: r.catalog_pages ?? null,
      catalog_tuples: r.catalog_tuples ?? null, all_visible_pages: r.all_visible_pages ?? null,
      indexes: (r.indexes ?? []).map(i => {
        if (i.name == null) throw new Error(t('lab.unnamedIndex'));
        const prior = original?.indexes.find(idx => idx.name === i.name);
        return { ...i, name: i.name, columns: i.columns ?? prior?.columns ?? [] };
      }) };
  });
}

export const quoteIdentifier = (name: string) => '"' + name.replaceAll('"', '""') + '"';

export async function scenarioSnapshot(worker: PlannerWorker, version: number, original: ExperimentRelation[],
  edited: ExperimentRelation[], settings: Record<string, string>, context: SnapshotContext = {}) {
  const statements: string[] = [];
  const additions: string[] = [];
  const constraintEdits = new Set<string>();
  const tables = edited.map(r => {
    if (new Set(r.indexes.map(i => i.name)).size !== r.indexes.length)
      throw new Error(t('lab.duplicateIndex', { table: r.schema + '.' + r.name }));
    const baseline = original.find(t => t.schema === r.schema && t.name === r.name);
    const preserved = new Set<string>();
    const indexes = (baseline?.indexes ?? []).map(idx => {
      const next = r.indexes.find(i => i.name === idx.name);
      if (next && next.definition === idx.definition) return next;
      // pgwhatif checks the replacement against the original constraint keys.
      if (next && (idx.primary || idx.constraint) && !r.partition_by && !r.partition_parent) {
        if (idx.definition) constraintEdits.add(idx.definition);
        if (next.definition) constraintEdits.add(next.definition);
        preserved.add(idx.name);
        return { ...idx, ...next, constraint: true, constraint_keys: idx.constraint_keys ?? idx.columns };
      }
      statements.push('DROP INDEX ' + quoteIdentifier(r.schema) + '.' + quoteIdentifier(idx.name));
      return idx;
    });
    for (const idx of r.indexes) {
      const prior = baseline?.indexes.find(i => i.name === idx.name);
      const sameDefinition = prior && prior.definition === idx.definition;
      if (r.partition_by && indexSizeKeys.some(k =>
        (idx[k] ?? null) !== (sameDefinition ? prior[k] ?? null : null)))
        throw new Error(t('lab.partitionIndexSize'));
      if (idx.definition && !preserved.has(idx.name) && !sameDefinition) {
        additions.push(idx.definition);
      }
    }
    return { ...r, indexes };
  });
  // Replacing an exclusion index could change its operators.
  for (const definition of constraintEdits) {
    const parsed = await worker.request<{ unique: boolean }>(version, { describe_index: definition });
    if (!parsed.unique) throw new Error(t('lab.constraintEdit'));
  }
  const initial = snapshot(tables, settings, context);
  const ddl = [...statements, ...additions];
  if (!ddl.length) return initial;
  const proposed = await worker.request<Snapshot>(version, { apply: ddl.join('\n;\n'), snapshot: initial });
  // Estimates are properties of the resulting index, separate from its DDL.
  for (const r of proposed.relations ?? []) {
    const edit = edited.find(t => t.schema === r.schema && t.name === r.name);
    for (const idx of r.indexes ?? []) {
      const size = edit?.indexes.find(i => i.name === idx.name);
      for (const key of indexSizeKeys) {
        if (size?.[key] != null) idx[key] = size[key];
      }
    }
  }
  return proposed;
}

export class PlannerWorker {
  private worker: Worker | undefined;
  private next = 0;
  private pending = new Map<number, { resolve: (value: unknown) => void; reject: (err: Error) => void }>();

  stop(reason: string = t('lab.planningCanceled')) {
    this.worker?.terminate();
    this.worker = undefined;
    for (const { reject } of this.pending.values()) reject(new Error(reason));
    this.pending.clear();
  }

  async request<T>(version: number, request: object): Promise<T> {
    if (!this.worker) {
      this.worker = new Worker(import.meta.env.BASE_URL + 'pgwhatif/worker.mjs', { type: 'module' });
      this.worker.onmessage = ({ data }: MessageEvent<{ id: number; result?: unknown; error?: string }>) => {
        const job = this.pending.get(data.id);
        this.pending.delete(data.id);
        if (data.error) job?.reject(new Error(data.error === 'collation 100 is not included in the snapshot'
          ? t('lab.unsupportedCollation') : data.error));
        else job?.resolve(data.result);
      };
      this.worker.onerror = event => this.stop(event.message || t('lab.workerLoadFailed'));
    }
    const id = ++this.next;
    const timer = window.setTimeout(() => this.stop(t('lab.planningTimeout')), 60000);
    try {
      return await new Promise<T>((resolve, reject) => {
        this.pending.set(id, { resolve: value => resolve(value as T), reject });
        this.worker!.postMessage({ id, version, request });
      });
    } finally {
      clearTimeout(timer);
    }
  }
}
