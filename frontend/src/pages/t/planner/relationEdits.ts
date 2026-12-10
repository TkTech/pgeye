import { resizeRelation, sameCatalogValue as same, tableName, type ExperimentRelation } from './engine';

interface Edit { original: ExperimentRelation; edited: ExperimentRelation }
const key = (r: ExperimentRelation) => tableName(r.schema, r.name);

export class RelationEdits {
  private edits = new Map<string, Edit>();

  private indexCatalog: ExperimentRelation[] = [];

  remember(original: ExperimentRelation[], edited: ExperimentRelation[]) {
    this.indexCatalog = original;
    const byName = new Map(original.map(r => [key(r), r]));
    edited.forEach(r => {
      const base = byName.get(key(r));
      if (!base) return;
      if (r === base || same(r, base)) this.edits.delete(key(r));
      else this.edits.set(key(r), { original: base, edited: r });
    });
  }

  clear() { this.edits.clear(); this.indexCatalog = []; }

  restore(relations: ExperimentRelation[]) {
    // A partition or incoming foreign key can invalidate edits on another table.
    // Carry index edits together only when their original catalog still matches.
    const catalog = new Map(this.indexCatalog.map(r => [key(r), r]));
    const compatible = this.edits.size > 0 && catalog.size === relations.length
      && relations.every(r => same(catalog.get(key(r)), r));
    return relations.map(r => this.restoreRelation(r, compatible));
  }

  private restoreRelation(r: ExperimentRelation, restoreIndexes: boolean) {
    const saved = this.edits.get(key(r));
    if (!saved) return r;
    const { original, edited } = saved;
    const structure = (rel: ExperimentRelation) => [rel.columns.map(c => [c.name, c.type, c.nullable]),
      rel.partition_by, rel.partition_parent];
    if (!same(structure(original), structure(r))) return r;
    let result = { ...r };
    for (const field of ['rows', 'pages', 'all_visible_pages', 'catalog_tuples', 'catalog_pages'] as const) {
      if (edited[field] !== original[field]) result[field] = edited[field];
    }
    if (edited.rows !== original.rows || edited.pages !== original.pages) {
      result = resizeRelation(result, result.rows, edited.pages !== original.pages ? result.pages : undefined);
    }
    result.columns = r.columns.map((col, i) => {
      const next = { ...col }, old = original.columns[i]!, edit = edited.columns[i]!;
      for (const field of ['n_distinct', 'avg_width', 'correlation', 'null_frac'] as const) {
        if (edit[field] !== old[field]) next[field] = edit[field] ?? null;
        if (edit.inherited_stats?.[field] !== old.inherited_stats?.[field])
          next.inherited_stats = { ...next.inherited_stats, [field]: edit.inherited_stats?.[field] ?? null };
      }
      return next;
    });
    if (restoreIndexes) result.indexes = edited.indexes;
    return result;
  }
}
