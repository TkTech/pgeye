import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

export interface SettingChange {
  name: string;
  value?: [string | null, string | null];
  reset?: [string, string];
  pending_restart?: boolean;
}

export function SettingsChanges({ changes, href }: { changes: SettingChange[]; href: string }) {
  const { t } = useTranslation();
  const value = (v: string) => <code>{v || '""'}</code>;
  function difference([before, after]: [string | null, string | null]) {
    if (before === null) return <>{t('timeline.settingAdded')} {value(after ?? '')}</>;
    if (after === null) return <>{t('timeline.settingRemoved')} {value(before)}</>;
    return <>{value(before)} → {value(after)}</>;
  }
  return <><ul className="list-unstyled mb-1">{changes.map(change => <li key={change.name} className="mt-1">
    <strong>{change.name}</strong>
    {change.value && <div>{difference(change.value)}</div>}
    {change.reset && <div>{t('timeline.resetValue')} · {difference(change.reset)}</div>}
    {change.pending_restart !== undefined && <div>{change.pending_restart
      ? t('timeline.restartPending') : t('timeline.restartCleared')}</div>}
  </li>)}</ul><Link to={href}>{t('timeline.currentConfiguration')}</Link></>;
}
