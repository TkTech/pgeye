import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChartNoAxesCombined } from 'lucide-react';
import { DataTable } from '@/components/common/DataTable';
import type { SnapshotContext } from './engine';
import { settingValue, plannerSettings, type PlannerSetting, type Settings } from './settings';

export function SettingsEditor({ version, context, baseline, overrides, onChange, onExplore }: {
  version: number; context: SnapshotContext; baseline: Settings; overrides: Settings; onChange: (settings: Settings) => void; onExplore: (key: string, setting: PlannerSetting) => void;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const settings = plannerSettings(version);
  if (context.search_path) delete settings.search_path;
  const original = (key: string) => settingValue(version, key, baseline, settings[key]!.initial, context);
  function edit(key: string, value: string) {
    const next = { ...overrides, [key]: value };
    if (value === (original(key) ?? '')) delete next[key];
    onChange(next);
  }
  return <div className="pg-lab-settings">
    <DataTable caption={t('lab.settings')} rows={Object.entries(settings).filter(([key]) => key.toLowerCase().includes(search.trim().toLowerCase()))}
      rowKey={([key]) => key} search={search} onSearchChange={setSearch} searchPlaceholder={t('configuration.labels.searchSettings')}
      columns={[
        { id: 'setting', header: <span className="pg-lab-setting-heading">{t('lab.setting')}</span>, cell: ([key]) => <label htmlFor={'setting-' + key} className="font-mono small">{key}</label> },
        { id: 'baseline', header: t('lab.baselineValue'), cell: ([key]) => <span className="font-mono">{original(key) ?? t('lab.unknownSessionValue')}</span> },
        { id: 'value', header: t('lab.scenarioInput'), cell: ([key]) => <input className="form-control form-control-sm font-mono" id={'setting-' + key}
          value={overrides[key] ?? original(key) ?? ''} onChange={e => edit(key, e.target.value)} /> },
        { id: 'sensitivity', header: <span className="pg-lab-sensitivity-heading">{t('lab.sensitivityColumn')}</span>, cell: ([key, setting]) =>
          <button type="button" className="btn btn-sm btn-outline-secondary" title={t('lab.exploreSensitivity')} onClick={() => onExplore(key, setting)}>
            <ChartNoAxesCombined size={15} aria-hidden="true" /> <span className="pg-lab-explore-label">{t('lab.exploreSensitivity')}</span>
          </button> },
      ]} />
  </div>;
}
