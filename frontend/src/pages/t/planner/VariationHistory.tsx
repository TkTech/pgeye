import { useState, type Ref } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, History } from 'lucide-react';
import { StatusBadge } from '@/components/common/StatusBadge';
import type { PlanResult } from './engine';
import type { Settings } from './settings';
import { BASELINE, costComparison, type Variation } from './variations';

export function VariationHistory({ ref, entries, active, baseline, settings, version, disabled, select }: {
  ref: Ref<HTMLDetailsElement>; entries: Variation[]; active: number; baseline: PlanResult | undefined; settings: Settings; version: number; disabled: boolean;
  select: (entry: Variation) => void;
}) {
  const { t } = useTranslation();
  const [initiallyOpen] = useState(() => !window.matchMedia('(max-width: 767px)').matches);
  return <details ref={ref} open={initiallyOpen} className="card pg-lab-panel pg-lab-panel-history">
    <summary className="card-header"><History size={16} aria-hidden="true" /><span>{t('lab.history')}</span>
      <StatusBadge>{entries.length}</StatusBadge></summary>
    {entries.length === 0 ? <p className="small text-secondary m-0 p-3">{t('lab.noPlansYet')}</p>
    : <ol className="pg-lab-timeline" aria-label={t('lab.history')}>
      {entries.map(entry => {
        const root = entry.document.Plan, selected = entry.id === active;
        const compare = baseline && costComparison(entry, baseline, settings, version, t);
        return <li key={entry.id}><button type="button" className="pg-lab-history-entry" disabled={disabled}
          aria-pressed={selected} onClick={() => select(entry)}>
          <span className="pg-lab-marker" aria-hidden="true">{selected && <Check size={11} strokeWidth={3} />}</span>
          <span className="d-flex flex-column align-items-start gap-1">
            {entry.id > BASELINE && <small className="text-secondary">{t('lab.variation', { number: entry.id })}
              {entry.parent !== undefined && entry.parent !== entry.id - 1 && ' · ' + (entry.parent === BASELINE
                ? t('lab.fromBaseline') : t('lab.fromVariation', { number: entry.parent }))}
            </small>}
            <strong>{entry.title}</strong>
            <small className="text-secondary">{t('planner.variantMetrics', {
              cost: root['Total Cost']?.toLocaleString() ?? '—', rows: root['Plan Rows']?.toLocaleString() ?? '—',
            })}</small>
            {compare && <StatusBadge tone={compare.tone}>{compare.text}</StatusBadge>}
          </span>
        </button></li>;
      })}
    </ol>}
  </details>;
}
