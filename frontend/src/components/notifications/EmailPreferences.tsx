import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { RotateCcw } from 'lucide-react';

import {
  useListNotificationPreferences,
  useResetNotificationPreference,
  useUpdateNotificationPreference,
} from '@/lib/generated/notifications/notifications';
import { useListAdvisorRules } from '@/lib/generated/advisors/advisors';
import { useAuth } from '@/contexts/AuthContext';
import { errText } from '@/lib/errors';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';

const MODES = ['immediate', 'daily', 'weekly', 'off'] as const;
const LEVELS = ['alarm', 'suggestion', 'info'] as const;

export function EmailPreferences() {
  const { t } = useTranslation();
  const { organizations, activeOrg } = useAuth();
  const org = organizations.find((item) => item.slug === activeOrg);
  const prefs = useListNotificationPreferences();
  const rules = useListAdvisorRules();
  const update = useUpdateNotificationPreference();
  const reset = useResetNotificationPreference();

  const [msg, setMsg] = useState<Message | null>(null);
  const [showOverrides, setShowOverrides] = useState(false);

  const byRule = useMemo(
    () => Object.fromEntries((prefs.data ?? []).map((p) => [p.rule_key, p])),
    [prefs.data],
  );
  const fallback = byRule[''];

  if (!prefs.data || !rules.data) {
    if (prefs.isError || rules.isError) {
      const retry = () => {
        if (prefs.isError) void prefs.refetch();
        if (rules.isError) void rules.refetch();
      };
      return <RetryMessage text={t('emailPrefs.loadFailed')} onRetry={retry} />;
    }
    return <Spinner ariaLabel={t('common.loading')} />;
  }

  const save = async (ruleKey: string, mode: string, minLevel: string) => {
    setMsg(null);
    try {
      await update.mutateAsync({ data: { rule_key: ruleKey, mode, min_level: minLevel } });
      await prefs.refetch();
      setMsg({ kind: 'ok', text: t('emailPrefs.saved') });
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.failed')) });
    }
  };

  const clear = async (ruleKey: string) => {
    try {
      await reset.mutateAsync({ ruleKey });
      await prefs.refetch();
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.failed')) });
    }
  };

  const overridden = (prefs.data ?? []).filter((p) => p.rule_key !== '');

  return (
    <div>
      <h2 className="h6">{t('emailPrefs.title')}</h2>
      <p className="text-secondary small">
        {org?.limits?.notifications === false
          ? t('emailPrefs.planNotice')
          : t('emailPrefs.description')}
      </p>

      <FormMessage msg={msg} className="mb-3" />

      <div className="row g-2 align-items-end mb-3">
        <div className="col-sm-6">
          <label className="form-label" htmlFor="pref-mode">
            {t('emailPrefs.frequency')}
          </label>
          <select
            id="pref-mode"
            className="form-select"
            value={fallback?.mode ?? 'daily'}
            onChange={(e) => save('', e.target.value, fallback?.min_level ?? 'alarm')}
          >
            {MODES.map((mode) => (
              <option key={mode} value={mode}>
                {t(`emailPrefs.mode.${mode}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="col-sm-6">
          <label className="form-label" htmlFor="pref-level">
            {t('emailPrefs.minLevel')}
          </label>
          <select
            id="pref-level"
            className="form-select"
            value={fallback?.min_level ?? 'alarm'}
            disabled={fallback?.mode === 'off'}
            onChange={(e) => save('', fallback?.mode ?? 'daily', e.target.value)}
          >
            {LEVELS.map((level) => (
              <option key={level} value={level}>
                {t(`notifications.minLevel.${level}`)}
              </option>
            ))}
          </select>
        </div>
      </div>

      {overridden.length > 0 ? (
        <div className="mb-3">
          <div className="small fw-medium mb-2">{t('emailPrefs.overrides')}</div>
          <ul className="list-group list-group-flush">
            {overridden.map((pref) => {
              const rule = rules.data.find((r) => r.key === pref.rule_key);
              return (
                <li
                  key={pref.rule_key}
                  className="list-group-item d-flex align-items-center gap-2 px-0"
                >
                  <span className="flex-grow-1 small">{rule?.title ?? pref.rule_key}</span>
                  <select
                    className="form-select form-select-sm w-auto"
                    value={pref.mode}
                    aria-label={t('emailPrefs.frequencyFor', {
                      check: rule?.title ?? pref.rule_key,
                    })}
                    onChange={(e) => save(pref.rule_key, e.target.value, pref.min_level)}
                  >
                    {MODES.map((mode) => (
                      <option key={mode} value={mode}>
                        {t(`emailPrefs.mode.${mode}`)}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-sm btn-outline-secondary"
                    title={t('emailPrefs.useDefault')}
                    aria-label={t('emailPrefs.useDefaultFor', {
                      check: rule?.title ?? pref.rule_key,
                    })}
                    onClick={() => clear(pref.rule_key)}
                  >
                    <RotateCcw size={14} aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {showOverrides ? (
        <div className="border rounded p-3">
          <label className="d-block small fw-medium mb-2" htmlFor="pref-add-override">
            {t('emailPrefs.addOverride')}
          </label>
          <select
            id="pref-add-override"
            className="form-select form-select-sm"
            defaultValue=""
            onChange={(e) => {
              if (!e.target.value) return;
              save(e.target.value, fallback?.mode ?? 'daily', fallback?.min_level ?? 'alarm');
              setShowOverrides(false);
            }}
          >
            <option value="">{t('emailPrefs.pickCheck')}</option>
            {rules.data
              .filter((rule) => !byRule[rule.key])
              .map((rule) => (
                <option key={rule.key} value={rule.key}>
                  {rule.title}
                </option>
              ))}
          </select>
        </div>
      ) : (
        <button
          type="button"
          className="btn btn-outline-secondary btn-sm"
          onClick={() => setShowOverrides(true)}
        >
          {t('emailPrefs.addOverride')}
        </button>
      )}
    </div>
  );
}
