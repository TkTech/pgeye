import { useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { RotateCcw } from 'lucide-react';

import { PanelTabList, PanelTabPages } from '@/components/common/PanelTabs';
import { Modal } from '@/components/common/Modal';
import { useModal, type ModalHandle } from '@/contexts/ModalStackContext';
import { FormMessage } from '@/components/common/FormMessage';
import { HelpTip } from '@/components/common/HelpTip';
import type { CheckIndex } from './IndexDesigner';
import { RelationEditor } from './RelationEditor';
import { Sensitivity, type SensitivityAxis, type SensitivityProps } from './Sensitivity';
import { SettingsEditor } from './SettingsEditor';
import type { Settings } from './settings';

interface Props extends SensitivityProps {
  modal: ModalHandle;
  target: string; database: string; baselineSettings: Settings; overrides: Settings;
  busy: string; error: string; dirty: boolean; canReset: boolean; check: CheckIndex;
  onSettings: (settings: Settings) => void; onRelations: (relations: SensitivityProps['relations']) => void;
  onReset: () => void; onCancel: () => void; onRun: () => void;
}

export function VariationDialog({ modal, target, database, baselineSettings, overrides, busy, error, dirty, canReset, check,
  onSettings, onRelations, onReset, onCancel, onRun, ...sensitivity }: Props) {
  const { t } = useTranslation();
  const { version, relations } = sensitivity;
  const comparison = useModal();
  const tabId = useId();
  const body = useRef<HTMLDivElement>(null);
  const [axis, setAxis] = useState<SensitivityAxis>();
  const [resetKey, setResetKey] = useState(0);
  const [tabs, setTabs] = useState(() => {
    const active = relations.length ? 'table-0' : 'settings';
    return { active, visited: new Set<string>([active]) };
  });
  function selectTab(active: string) {
    if (active === tabs.active) return;
    body.current?.scrollTo({ top: 0 });
    setTabs(previous => ({ active, visited: new Set(previous.visited).add(active) }));
  }
  function explore(key: SensitivityAxis) {
    setAxis(key);
    comparison.open();
  }
  const sections = [
    ...relations.map((rel, i) => {
      const id = 'table-' + i;
      return { id, label: rel.schema + '.' + rel.name,
        content: tabs.visited.has(id) && <RelationEditor key={resetKey} value={rel} target={target} database={database} check={check} onExplore={(rows, scaleFrom) => explore({ kind: 'rows', table: rel, rows, scaleFrom })}
          onChange={next => onRelations(relations.map((r, j) => i === j ? next : r))} /> };
    }),
    { id: 'settings', label: t('lab.settings'), content: tabs.visited.has('settings') &&
      <SettingsEditor version={version} context={sensitivity.context} baseline={baselineSettings} overrides={overrides} onChange={onSettings} onExplore={(key, setting) => explore({ kind: 'setting', key, setting })} /> },
  ];
  return <>
    <Modal modal={modal} wide title={t('lab.addVariation')} onDismiss={onCancel} bodyRef={body}
      headerTabs={<PanelTabList id={tabId} tabs={sections} active={tabs.active} label={t('lab.addVariation')} onSelect={selectTab} />}
      footer={<>
        {error && <FormMessage className="mb-2" msg={{ kind: 'err', text: error }} />}
        <div className="d-flex flex-wrap align-items-center gap-2">
          <button type="button" className="btn btn-sm btn-outline-secondary" disabled={!canReset || !!busy}
            onClick={() => { onReset(); setResetKey(n => n + 1); }}><RotateCcw size={14} /> {t('planner.reset')}</button>
          <button type="button" className="btn btn-sm btn-outline-secondary ms-auto" onClick={onCancel}>{t('common.cancel')}</button>
          <button type="button" className="btn btn-sm btn-primary" disabled={!!busy || !dirty}
            onClick={onRun}>{busy || t('planner.runScenario')}</button>
        </div>
      </>}>
      <fieldset disabled={!!busy} className="border-0 p-0 m-0">
        <PanelTabPages id={tabId} tabs={sections} active={tabs.active} />
      </fieldset>
    </Modal>
    {axis && <Modal modal={comparison} title={t('lab.sensitivityTitle', {
      input: axis.kind === 'setting' ? axis.key : t('lab.rowsOf', { table: axis.table.schema + '.' + axis.table.name }),
    })} help={<HelpTip text={t('lab.curveHint')} />}
      footer={<div className="text-end"><button type="button" className="btn btn-sm btn-outline-secondary"
        onClick={comparison.close}>{t('common.close')}</button></div>}>
      <Sensitivity axis={axis} {...sensitivity} />
    </Modal>}
  </>;
}
