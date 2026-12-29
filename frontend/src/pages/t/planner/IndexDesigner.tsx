import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Pencil, Plus, X } from 'lucide-react';

import { DetailCard } from '@/components/common/DetailCard';
import { HighlightedSql } from '@/components/common/HighlightedSql';
import { indexSizeKeys, quoteIdentifier, type ExperimentIndex, type ExperimentRelation } from './engine';
import { StatusBadge } from '@/components/common/StatusBadge';
import { SqlEditor } from './SqlEditor';

export type IndexSize = Pick<ExperimentIndex, (typeof indexSizeKeys)[number]>;
export type CheckIndex = (rel: ExperimentRelation, definition: string | null, size: IndexSize, original?: ExperimentIndex) => Promise<void>;

interface Props {
  value: ExperimentRelation;
  target: string;
  database: string;
  check: CheckIndex;
}

function initialDefinition(relation: ExperimentRelation, original?: ExperimentIndex) {
  if (original?.definition) return original.definition;
  const stem = relation.name.slice(0, 26) + '_whatif';
  let name = stem + '_idx';
  for (let suffix = 2; relation.indexes.some(index => index.name === name); suffix++)
    name = stem + '_' + suffix + '_idx';
  const columns = original?.columns.length ? original.columns : relation.columns.slice(0, 1).map(c => c.name);
  return (original?.primary || original?.constraint ? 'CREATE UNIQUE INDEX ' : 'CREATE INDEX ') + quoteIdentifier(original?.name ?? name) + '\nON ' + quoteIdentifier(relation.schema) + '.' +
    quoteIdentifier(relation.name) + ' (' + columns.map(quoteIdentifier).join(', ') + ')';
}

function Draft({ value, target, database, check, original, close }: Props & {
  original?: ExperimentIndex | undefined; close: () => void;
}) {
  const { t } = useTranslation();
  const [definition, setDefinition] = useState(() => initialDefinition(value, original));
  const [size, setSize] = useState<IndexSize>(() => {
    const estimates: IndexSize = {};
    for (const key of indexSizeKeys) if (original?.[key] != null) estimates[key] = original[key];
    return estimates;
  });
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const fields = { rows: t('lab.indexRows'), pages: t('lab.pages'), tree_height: t('lab.treeHeight') };

  async function apply() {
    if (Object.values(size).some(n => n != null && (!Number.isSafeInteger(n) || n < 0))) {
      setError(t('lab.invalidIndexSize'));
      return;
    }
    if (original && definition === original.definition && indexSizeKeys.every(k =>
      (size[k] ?? null) === (original[k] ?? null))) {
      close();
      return;
    }
    setBusy(true);
    setError('');
    try {
      await check(value, definition, size, original);
      close();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return <fieldset disabled={busy} className="border rounded p-3 mt-2">
    <legend className="float-none w-auto h6 mb-1">{original ? t('planner.editIndex') : t('planner.newIndex')}</legend>
    <SqlEditor target={target} database={database} value={definition} onChange={text => { setDefinition(text); setError(''); }}
      label={t('planner.indexSql')} readOnly={busy} />
    {!value.partition_by && <details className="mt-2 small"><summary>{t('lab.indexEstimates')}</summary>
      <div className="row g-2 mt-1">
        {indexSizeKeys.map(key => <label key={key} className="col-sm">
          {fields[key]}
          <input aria-label={fields[key]} className="form-control form-control-sm" type="number" min={0}
            step={1} value={size[key] ?? ''} placeholder={t('lab.estimated')} onChange={e => {
              const next = { ...size };
              if (!e.target.value) delete next[key]; else next[key] = e.target.valueAsNumber;
              setSize(next);
            }} />
        </label>)}
      </div><small className="form-text">{t('lab.partialEstimateHint')}</small>
    </details>}
    {error && <div role="alert" className="alert alert-danger py-2 small mt-2 mb-0">{error}</div>}
    <div className="d-flex gap-2 mt-2">
      <button type="button" className="btn btn-primary btn-sm" onClick={() => void apply()} disabled={!definition.trim()}>
        {busy ? t('planner.checkingIndex') : t('planner.applyIndex')}</button>
      <button type="button" className="btn btn-sm btn-outline-secondary" onClick={close}>{t('planner.cancelIndex')}</button>
    </div>
  </fieldset>;
}

export function IndexDesigner(props: Props) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState<string | null>(null);
  const { value, check } = props;
  const [removeError, setRemoveError] = useState('');
  async function remove(index: ExperimentIndex) {
    setRemoveError('');
    try { await check(value, null, {}, index); setEditing(null); }
    catch (error) { setRemoveError(error instanceof Error ? error.message : String(error)); }
  }
  return <DetailCard className="mt-3" title={t('planner.indexes')}>
    {removeError && <div role="alert" className="alert alert-danger py-2">{removeError}</div>}
    {value.indexes.map(index => <div key={index.name} className="d-flex align-items-start gap-2 border-bottom py-1 small">
      <details className="pg-plan-index-definition flex-grow-1"><summary className="font-mono text-break">{index.name}</summary>
        <pre className="pg-plan-source my-1"><code><HighlightedSql text={index.definition ?? index.columns.join(', ')} /></code></pre>
        <div className="d-flex gap-2 flex-wrap mb-1">
          {index.primary && <StatusBadge>PRIMARY KEY</StatusBadge>}{index.immediate === false && <StatusBadge>DEFERRABLE</StatusBadge>}
          {index.pages != null && <span>{t('lab.indexPages', { count: index.pages })}</span>}
        </div>
      </details>
      <button className="btn btn-sm p-0 text-secondary" aria-label={t('planner.editNamedIndex', { name: index.name })}
        onClick={() => setEditing(index.name)}><Pencil size={14} /></button>
      <button className="btn btn-sm p-0 text-secondary" aria-label={t('planner.removeIndex', { name: index.name })}
        onClick={() => void remove(index)}><X size={14} /></button>
    </div>)}
    {editing === null ? <button className="btn btn-sm btn-outline-secondary mt-2" onClick={() => setEditing('')}>
      <Plus size={14} /> {t('planner.newIndex')}</button> : <Draft key={editing} {...props} original={value.indexes.find(i => i.name === editing)} close={() => setEditing(null)} />}
  </DetailCard>;
}
