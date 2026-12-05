import { useTranslation } from 'react-i18next';

export function useEventLabels() {
  const { t } = useTranslation();
  const labels: Record<string, string> = {
    settings_changed: t('timeline.settingsChanged'),
    vacuum: t('timeline.vacuum'),
    stats_reset: t('timeline.reset'), query_gap: t('timeline.gap'),
    index_added: t('timeline.indexAdded'), index_removed: t('timeline.indexRemoved'),
    analyze: t('timeline.analyze'), autoanalyze: t('timeline.autoanalyze'),
  };
  return labels;
}
