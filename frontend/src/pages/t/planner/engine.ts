import type { PlannerCatalogOut, PlannerIndex, PlannerRelation } from '@/lib/generated/models';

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
  columns?: string[];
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
export interface PlanResult {
  source_spans?: SourceSpan[];
  origin: 'observed' | 'simulated';
  version?: string;
  explain: { Plan: PlanNode; 'Query Text'?: string }[];
  observed?: { Plan: PlanNode }[] | null;
  trace: TraceEvent[];
  trace_truncated?: boolean;
  warnings: string[];
}
export interface Reference { name: string; schema?: string }
export type ExperimentIndex = Partial<PlannerIndex> & Pick<PlannerIndex, 'name' | 'columns'> & { candidate?: boolean; rows?: number; tree_height?: number };
export type ExperimentRelation = Omit<PlannerRelation, 'indexes'> & {
  indexes: ExperimentIndex[];
};

export function hypotheticalIndexes(relations: ExperimentRelation[]) {
  return relations.flatMap(r => r.indexes.filter(i => i.candidate).map(i => ({
    definition: i.definition, pages: i.pages, rows: i.rows, tree_height: i.tree_height,
  })));
}

export function snapshot(relations: ExperimentRelation[], settings: PlannerCatalogOut['settings'], asOf?: number) {
  return {
    format: 1, settings, as_of_unix_ms: asOf,
    relations: relations.map(({ schema_name, columns, partition_parent, ...rel }) => ({
      ...rel, indexes: rel.indexes.filter(i => !i.candidate), schema: schema_name,
      ...(partition_parent && { partition_parent: { ...partition_parent, schema: partition_parent.schema_name } }),
      columns: columns.map(col => Object.fromEntries(Object.entries(col).filter(([, v]) => v != null))),
    })),
  };
}

export class PlannerWorker {
  private worker: Worker | undefined;
  private next = 0;
  private pending = new Map<number, { resolve: (value: unknown) => void; reject: (err: Error) => void }>();

  stop(reason = 'Planning canceled') {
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
        if (data.error) job?.reject(new Error(data.error));
        else job?.resolve(data.result);
      };
      this.worker.onerror = event => this.stop(event.message || 'Could not load the planner worker');
    }
    const id = ++this.next;
    const timer = window.setTimeout(() => this.stop('Planner exceeded the time limit'), 60000);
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
