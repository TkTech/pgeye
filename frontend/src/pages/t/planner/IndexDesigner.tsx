import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Pencil, Plus, X } from 'lucide-react';

import type { ExperimentIndex, ExperimentRelation } from './engine';
import { SqlEditor } from './SqlEditor';

const identifier = (s: string) => '"' + s.replaceAll('"', '""') + '"';
export type CheckIndex = (rel: ExperimentRelation, definition: string, original?: ExperimentIndex) => Promise<ExperimentIndex>;

interface Props {
  value: ExperimentRelation;
  target: string;
  database: string;
  check: CheckIndex;
  onChange: (next: ExperimentRelation) => void;
}

function initialDefinition(relation: ExperimentRelation, original?: ExperimentIndex) {
  if (original?.definition) return original.definition;
  const stem = relation.name.slice(0, 26) + '_whatif';
  let name = stem + '_idx';
  for (let suffix = 2; relation.indexes.some(index => index.name === name); suffix++)
    name = stem + '_' + suffix + '_idx';
  const columns = original?.columns.length ? original.columns : relation.columns.slice(0, 1).map(c => c.name);
  return 'CREATE INDEX ' + identifier(original?.name ?? name) + '\nON ' + identifier(relation.schema_name) + '.' +
    identifier(relation.name) + ' (' + columns.map(identifier).join(', ') + ')';
}

function Draft({ value, target, database, check, onChange, original, close }: Props & {
  original?: ExperimentIndex | undefined; close: () => void;
}) {
  const { t } = useTranslation();
  const [definition, setDefinition] = useState(() => initialDefinition(value, original));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function apply() {
    if (definition === original?.definition) {
      close();
      return;
    }
    setBusy(true);
    setError('');
    try {
      const candidate = await check(value, definition, original);
      onChange({ ...value, indexes: original ? value.indexes.map(i => i.name === original.name ? candidate : i)
        : [...value.indexes, candidate] });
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
  const { value, onChange } = props;
  return <div className="mt-3"><h3 className="h6">{t('planner.indexes')}</h3>
    {value.indexes.map(index => <div key={index.name} className="d-flex align-items-start gap-2 border-bottom py-1 small">
      <details className="pg-plan-index-definition flex-grow-1"><summary className="font-mono text-break">{index.name}</summary>
        <pre className="pg-plan-source my-1"><code>{index.definition ?? index.columns.join(', ')}</code></pre></details>
      <button className="btn btn-sm p-0 text-secondary" aria-label={t('planner.editNamedIndex', { name: index.name })}
        onClick={() => setEditing(index.name)}><Pencil size={14} /></button>
      <button className="btn btn-sm p-0 text-secondary" aria-label={t('planner.removeIndex', { name: index.name })}
        onClick={() => { onChange({ ...value, indexes: value.indexes.filter(i => i !== index) }); setEditing(null); }}><X size={14} /></button>
    </div>)}
    {editing === null ? <button className="btn btn-sm btn-outline-secondary mt-2" onClick={() => setEditing('')}>
      <Plus size={14} /> {t('planner.newIndex')}</button> : <Draft key={editing} {...props} original={value.indexes.find(i => i.name === editing)} close={() => setEditing(null)} />}
  </div>;
}
