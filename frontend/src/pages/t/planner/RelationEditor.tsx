import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { DetailCard } from '@/components/common/DetailCard';
import { HelpTip } from '@/components/common/HelpTip';
import { resizeRelation, resizeRows } from './engine';
import { IndexDesigner, type CheckIndex } from './IndexDesigner';
import type { ExperimentRelation } from './engine';

type Stat = 'n_distinct' | 'null_frac' | 'avg_width' | 'correlation';
const stats: Stat[] = ['n_distinct', 'null_frac', 'avg_width', 'correlation'];

export function RelationEditor({ value, onChange, target, database, check, onExplore }: {
  target: string; database: string; check: CheckIndex; onExplore: (rows: number, scaleFrom: ExperimentRelation | undefined) => void;
  value: ExperimentRelation; onChange: (next: ExperimentRelation) => void;
}) {
  const { t } = useTranslation();
  const statHelp: Record<Stat, string> = {
    n_distinct: t('planner.statHelp.n_distinct'),
    null_frac: t('planner.statHelp.null_frac'),
    avg_width: t('planner.statHelp.avg_width'),
    correlation: t('planner.statHelp.correlation'),
  };
  const rows = value.rows;
  const [scaleFrom, setScaleFrom] = useState<ExperimentRelation>();
  const [original] = useState(value);
  const table = value.schema + '.' + value.name;
  const numberInput = (label: string, n: number | null | undefined, update: (n: number | null) => void,
    min = 0, max?: number, step: number | string = 1) => (
    <input aria-label={label} type="number" className="form-control form-control-sm"
      min={min} max={max} step={step} placeholder="—" value={n ?? ''}
      onChange={e => update(e.target.value === '' ? null : e.target.valueAsNumber)} />
  );
  function resize(rows: number | null) {
    applySize(resizeRows(value, rows, scaleFrom));
  }
  function applySize(next: ExperimentRelation) {
    onChange(next.rows === original.rows && next.pages === original.pages
      ? { ...next, catalog_pages: original.catalog_pages, catalog_tuples: original.catalog_tuples } : next);
  }
  function updatePages(next: ExperimentRelation) {
    if (scaleFrom) setScaleFrom(next);
    applySize(next);
  }
  return (
    <div className="pg-plan-relation p-3">
      {value.partition_by ? <p className="small text-secondary"><strong>{t('planner.partitionedTable')}</strong> · {t('planner.partitionSizes')}</p> : <>
        <div className="row g-3 mb-2">
          {[
            [t('planner.rows'), numberInput(t('planner.rows') + ' ' + table, value.rows, resize)],
            [t('planner.heapPages'), numberInput(t('planner.heapPages') + ' ' + table, value.pages, pages => updatePages(resizeRelation(value, value.rows, pages)))],
            [t('planner.visiblePages'), numberInput(t('planner.visiblePages') + ' ' + table, value.all_visible_pages, pages => updatePages({ ...value, all_visible_pages: pages }))],
          ].map(([label, input]) => <label className="col-sm-4 small" key={String(label)}>{label}{input}</label>)}
        </div>
        {rows != null && <button type="button" className="btn btn-sm btn-outline-secondary mb-2" onClick={() => onExplore(rows, scaleFrom)}>{t('lab.exploreRows')}</button>}
        <label className="form-check small mb-3"><input className="form-check-input" type="checkbox" checked={!!scaleFrom} onChange={e => setScaleFrom(e.target.checked ? value : undefined)} />{t('planner.scalePages')}</label>
      </>}
      <DetailCard title={t('planner.columnStats')} bodyClassName="table-responsive">
        <table className="table table-sm small align-middle mb-0" aria-label={t('planner.columnStats')}>
          <thead><tr><th scope="col">{t('planner.column')}</th>{stats.map(s => <th scope="col" key={s}>
            <span className="d-inline-flex align-items-center gap-1">
              <code>{s}</code><HelpTip label={t('planner.aboutStatistic', { statistic: s })} text={statHelp[s]} />
            </span>
          </th>)}</tr></thead>
          <tbody>{value.columns.map(c => <tr key={c.name}>
            <th scope="row" className="font-mono">{c.name}<small className="d-block fw-normal text-secondary">{c.type}</small></th>
            {stats.map(s => <td key={s}>{numberInput(c.name + ' ' + s, value.partition_by ? c.inherited_stats?.[s] : c[s], n => onChange({
              ...value, columns: value.columns.map(col => col.name !== c.name ? col : value.partition_by
                ? { ...col, inherited_stats: { ...col.inherited_stats, [s]: n } } : { ...col, [s]: n }),
            }), s === 'correlation' || s === 'n_distinct' ? -1 : 0,
            s === 'null_frac' || s === 'correlation' ? 1 : undefined, s === 'avg_width' ? 1 : 'any')}</td>)}
          </tr>)}</tbody>
        </table>
      </DetailCard>
      <IndexDesigner value={value} target={target} database={database} check={check} />
    </div>
  );
}
