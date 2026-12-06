import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { IndexDesigner, type CheckIndex } from './IndexDesigner';
import type { ExperimentRelation } from './engine';

type Stat = 'n_distinct' | 'null_frac' | 'avg_width' | 'correlation';
const stats: Stat[] = ['n_distinct', 'null_frac', 'avg_width', 'correlation'];

export function RelationEditor({ value, base, onChange, target, database, check }: {
  target: string; database: string; check: CheckIndex;
  value: ExperimentRelation; base: ExperimentRelation; onChange: (next: ExperimentRelation) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [scale, setScale] = useState(true);
  const table = value.schema_name + '.' + value.name;
  const numberInput = (label: string, n: number | null | undefined, update: (n: number | null) => void,
    min = 0, max?: number, step: number | string = 1) => (
    <input aria-label={label} type="number" className="form-control form-control-sm"
      min={min} max={max} step={step} placeholder="—" value={n ?? ''}
      onChange={e => update(e.target.value === '' ? null : e.target.valueAsNumber)} />
  );
  function resize(rows: number | null) {
    if (scale && rows != null && base.rows && base.pages != null) {
      const factor = rows / base.rows;
      onChange({ ...value, rows, catalog_tuples: null, catalog_pages: null,
        all_visible_pages: base.all_visible_pages == null ? null : Math.ceil(base.all_visible_pages * factor), pages: Math.ceil(base.pages * factor),
        indexes: value.indexes.map(i => {
          const original = base.indexes.find(x => x.name === i.name);
          return original?.pages != null ? { ...i, pages: Math.ceil(original.pages * factor) } : i;
        }) });
    } else onChange({ ...value, rows, catalog_tuples: null, catalog_pages: null });
  }
  return (
    <details className="pg-plan-relation" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="d-flex align-items-center gap-2">
        <strong className="font-mono">{table}</strong>
        <small className="text-secondary ms-auto">{value.partition_by ? t('planner.partitionedTable') : t('planner.tableRows', { rows: value.rows?.toLocaleString() ?? '—' })}</small>
      </summary>
      {open && <div className="p-3 border-top">
        {value.partition_by ? <p className="small text-secondary">{t('planner.partitionSizes')}</p> : <>
          <div className="row g-3 mb-2">
            {[
              [t('planner.rows'), numberInput(t('planner.rows') + ' ' + table, value.rows, resize)],
              [t('planner.heapPages'), numberInput(t('planner.heapPages') + ' ' + table, value.pages, pages => onChange({ ...value, pages, catalog_tuples: null, catalog_pages: null }))],
              [t('planner.visiblePages'), numberInput(t('planner.visiblePages') + ' ' + table, value.all_visible_pages, pages => onChange({ ...value, all_visible_pages: pages }))],
            ].map(([label, input]) => <label className="col-sm-4 small" key={String(label)}>{label}{input}</label>)}
          </div>
          <label className="form-check small mb-3"><input className="form-check-input" type="checkbox" checked={scale} onChange={e => setScale(e.target.checked)} />{t('planner.scalePages')}</label>
        </>}
        <div className="table-responsive">
          <table className="table table-sm small align-middle" aria-label={t('planner.columnStats')}>
            <thead><tr><th scope="col">{t('planner.column')}</th>{stats.map(s => <th scope="col" key={s}><code>{s}</code></th>)}</tr></thead>
            <tbody>{value.columns.map((c, i) => <tr key={c.name}>
              <th scope="row" className="font-mono">{c.name}<small className="d-block fw-normal text-secondary">{c.type}</small></th>
              {stats.map(s => <td key={s}>{numberInput(c.name + ' ' + s, value.partition_by ? c.inherited_stats?.[s] : c[s], n => onChange({
                ...value, columns: value.columns.map((col, j) => i !== j ? col : value.partition_by
                  ? { ...col, inherited_stats: { ...col.inherited_stats, [s]: n } } : { ...col, [s]: n }),
              }), s === 'correlation' || s === 'n_distinct' ? -1 : 0,
              s === 'null_frac' || s === 'correlation' ? 1 : undefined, s === 'avg_width' ? 1 : 'any')}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
        <IndexDesigner value={value} onChange={onChange} target={target} database={database} check={check} />
      </div>}
    </details>
  );
}
